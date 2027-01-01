"""Local Web UI for devagent.

A deliberately dependency-free server: Python's stdlib HTTP server serves the
single-page app and bridges the synchronous agent loop to the browser with
Server-Sent Events (SSE). Tool permission prompts block the agent thread on a
threading.Event until the browser answers y / a / n, just like the terminal UI.

Run it with:  python main.py --web
"""

import copy
import json
import os
import hmac
import inspect
import queue
import secrets
import subprocess
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import (__version__, images as images_mod, llm, project_settings,
               prompt_templates, skills as skills_mod, webstore)
from .checkpoints import CheckpointManager, CheckpointStore
from .mcp import McpManager
from .agent import (ALLOWLIST, AgentStopped, VisionNotSupported,
                    clear_allowlist, run_agent)
from .usage import add_usage, empty_usage, estimate_cost
from .context.budget import (COMPACT_AT, CONTEXT_WINDOW,
                             context_breakdown, exact_record,
                             restore_exact)
from .context.compact import compact
from .context.prefetch import project_snapshot
from .context.system import build_system_prompt
from .context import memory as memory_mod
from .tools.fs import READ_STATE
from .tools.background import MANAGER as BG_MANAGER

STATIC_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    # TinyASR speech engine builds served from web/ (see app.js).
    ".wasm": "application/wasm",
}
DEFAULT_CHAT_TITLE = "گفتگوی جدید"
MAX_TIMELINE_OUTPUT = 16000
MAX_ATTACHMENTS = 5
MAX_ATTACHMENT_CHARS = 200_000
MAX_ATTACHMENT_TOTAL = 400_000
PERMISSION_TIMEOUT_S = 300  # unanswered permission auto-denies
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}

AGENT_MODES = {
    "build": "سازنده",
    "plan": "برنامه‌ریز",
    "review": "بازبینی",
}

MODE_INSTRUCTIONS = {
    "plan": ("You are in Plan mode: inspect the project and propose a concrete "
             "plan. Do not edit files or run mutating commands unless the user "
             "explicitly asks you to."),
    "review": ("You are in Review mode: inspect the code and report findings, "
               "risks and suggested fixes. Do not modify files unless the user "
               "explicitly asks you to."),
}


def _git_branch(cwd):
    try:
        proc = subprocess.run(
            ["git", "-C", cwd, "branch", "--show-current"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=3,
        )
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def _normalise_attachments(attachments):
    """Validate browser attachments; return (text_files, images).

    Never trust the client: text files are size/NUL-checked here and
    images go through images.validate_images (magic bytes + caps).
    """
    if attachments is None:
        return [], []
    if not isinstance(attachments, list):
        raise ValueError("فهرست فایل‌های ضمیمه معتبر نیست.")
    if len(attachments) > MAX_ATTACHMENTS + images_mod.MAX_IMAGES:
        raise ValueError(
            f"حداکثر {MAX_ATTACHMENTS} فایل و "
            f"{images_mod.MAX_IMAGES} تصویر می‌توانید ضمیمه کنید.")
    raw_images = [a for a in attachments
                  if isinstance(a, dict)
                  and (a.get("kind") == "image" or "data_url" in a)]
    raw_texts = [a for a in attachments if a not in raw_images]
    if len(raw_texts) > MAX_ATTACHMENTS:
        raise ValueError(f"حداکثر {MAX_ATTACHMENTS} فایل می‌توانید ضمیمه کنید.")
    images = images_mod.validate_images(raw_images)
    result = []
    total = 0
    for raw in raw_texts:
        if not isinstance(raw, dict):
            raise ValueError("ساختار فایل ضمیمه معتبر نیست.")
        name = raw.get("name")
        content = raw.get("content")
        if not isinstance(name, str) or not isinstance(content, str):
            raise ValueError("نام و محتوای فایل ضمیمه الزامی است.")
        name = os.path.basename(name.replace("\\", "/")).strip()
        name = " ".join(name.split())
        if not name:
            raise ValueError("نام فایل ضمیمه نمی‌تواند خالی باشد.")
        if len(name) > 160:
            name = name[:155] + "…"
        if "\x00" in content:
            raise ValueError(f"فایل «{name}» متنی نیست و قابل ضمیمه‌کردن نیست.")
        if len(content) > MAX_ATTACHMENT_CHARS:
            raise ValueError(
                f"حجم فایل «{name}» بیش از حد مجاز است "
                f"(حداکثر {MAX_ATTACHMENT_CHARS:,} کاراکتر).")
        total += len(content)
        if total > MAX_ATTACHMENT_TOTAL:
            raise ValueError("حجم مجموع فایل‌های ضمیمه بیش از حد مجاز است.")
        result.append({"name": name, "content": content, "size": len(content)})
    return result, images


def _format_attachments(attachments):
    blocks = ["# Attached files (provided by the user as context)"]
    for att in attachments:
        blocks.append(
            f"## File: {att['name']} ({att['size']:,} chars)\n"
            f"<attached_file>\n{att['content']}\n</attached_file>")
    return "\n\n".join(blocks)


def _shorten_output(content, limit=MAX_TIMELINE_OUTPUT):
    """Keep SSE payloads and DOM tool cards small enough to stay responsive."""
    if len(content) <= limit:
        return content
    head = max(0, int(limit * 0.6))
    tail = max(0, limit - head - 128)
    omitted = len(content) - head - tail
    marker = f"\n… [{omitted:,} کاراکتر از خروجی برای نمایش حذف شد] …\n"
    return content[:head] + marker + (content[-tail:] if tail else "")


def _derive_title(text, limit=42):
    clean = " ".join(str(text or "").split())
    if not clean:
        return DEFAULT_CHAT_TITLE
    if len(clean) <= limit:
        return clean
    return clean[:limit - 1].rstrip() + "…"


def list_directories(raw_path, default_path):
    """List subdirectories of a path for the folder picker.

    Directories only, never file contents. Returns a payload dict, or
    raises ValueError with a user-facing message for a bad path.
    """
    candidate = (raw_path or "").strip() or default_path
    candidate = os.path.abspath(os.path.expanduser(candidate))
    if not os.path.isdir(candidate):
        raise ValueError("این مسیر یک پوشهٔ موجود نیست.")
    try:
        names = os.listdir(candidate)
    except OSError:
        raise ValueError("خواندن این پوشه ممکن نشد.") from None
    directories = []
    for name in sorted(names, key=str.lower):
        full = os.path.join(candidate, name)
        try:
            if os.path.isdir(full):
                directories.append({"name": name, "path": full})
        except OSError:
            continue
        if len(directories) >= 500:
            break
    parent = os.path.dirname(candidate)
    return {
        "path": candidate,
        "parent": parent if parent != candidate else "",
        "home": os.path.expanduser("~"),
        "directories": directories,
    }


class SessionBusy(RuntimeError):
    """Raised when a request arrives while the agent is running."""


class ChatNotFound(LookupError):
    """Raised when a chat id does not exist."""


class AgentSession:
    """Project workspace shared by every browser tab connected to this server.

    Multiple conversations are kept under one busy lock; the active chat's
    messages/timeline are exposed on ``self`` for the rest of the web layer.
    """

    def __init__(self, cwd, prefetch=True, prefetch_files=40, state_dir=None):
        self.cwd = os.path.abspath(cwd)
        self.branch = _git_branch(self.cwd)
        self.mode = "build"
        self.prefetch = prefetch
        self.prefetch_files = prefetch_files
        self.state_dir = os.path.abspath(state_dir) if state_dir else None
        self.lock = threading.RLock()
        self.subscribers = set()
        self.seq = 0
        self.timeline = []
        self.messages = []
        self.busy = False
        self.closed = False
        self.first_turn = True
        self.pending_permission = None
        self.stop_event = threading.Event()
        self.permission_timeout = PERMISSION_TIMEOUT_S
        self._pending = {}          # permission id -> {event, decision, item_id}
        self._tool_items = {}       # tool_call id -> timeline item id
        self._current_tool_item = None
        self.chats = {}
        self.active_chat_id = None
        # MCP servers connect at session start; failures are status, not
        # fatal, and the settings page shows them.
        self.mcp_manager = McpManager(self.cwd)
        with self.lock:
            self._load_chats_locked()
        self.mcp_manager.ensure_current()

    # ------------------------------------------------------------------
    # state helpers (always called with self.lock held unless noted)
    # ------------------------------------------------------------------

    def _new_id_locked(self):
        self.seq += 1
        return f"i{self.seq}"

    def _emit_locked(self, event):
        for q in list(self.subscribers):
            q.put(event)

    def _context_locked(self):
        b = context_breakdown(self.messages)
        chat = self.chats.get(self.active_chat_id) or {}
        totals = chat.get("usage") or empty_usage()
        return {
            **b,
            # Exact cumulative usage of THIS conversation, persisted
            # with the chat; a new chat starts from zero.
            "conversation_prompt_tokens": int(
                totals.get("prompt_tokens") or 0),
            "conversation_completion_tokens": int(
                totals.get("completion_tokens") or 0),
            "conversation_total_tokens": int(
                totals.get("prompt_tokens") or 0) + int(
                totals.get("completion_tokens") or 0),
            "window": CONTEXT_WINDOW,
            "compact_at": COMPACT_AT,
        }

    def _emit_context_locked(self):
        ctx = self._context_locked()
        self._emit_locked({"type": "context", "context": ctx})
        return ctx

    def _settings_payload_locked(self):
        saved = webstore.load_settings(self.state_dir) if self.state_dir \
            else {}
        providers = [{
            "id": p["id"],
            "name": p["name"],
            "base_url": p["base_url"],
            "model": p["model"],
            "has_api_key": bool(p["api_key"]),
            "api_key_hint": llm.mask_api_key(p["api_key"]),
        } for p in saved.get("providers") or []]
        return {
            "base_url": llm.BASE_URL,
            "model": llm.MODEL,
            "has_api_key": bool(llm.API_KEY),
            "api_key_hint": llm.mask_api_key(llm.API_KEY),
            "providers": providers,
            "active_provider_id": saved.get("active_provider_id"),
            "max_parallel_subagents": saved.get(
                "max_parallel_subagents",
                webstore.DEFAULT_MAX_PARALLEL_SUBAGENTS),
            "prompt_templates": saved.get("prompt_templates") or [],
        }

    def _apply_active_provider_locked(self, saved):
        """Point the shared llm client at the active provider and refresh
        system prompts (they name the model).  Caller holds the lock."""
        active = webstore.active_provider(saved)
        if active is not None:
            kwargs = {"api_key": active["api_key"] or None}
            if active["base_url"]:
                kwargs["base_url"] = active["base_url"]
            if active["model"]:
                kwargs["model"] = active["model"]
            llm.configure(**kwargs)
        prompt = build_system_prompt()
        for chat in self.chats.values():
            messages = chat.get("messages") or []
            if messages and messages[0].get("role") == "system":
                messages[0] = {**messages[0], "content": prompt}
            else:
                messages.insert(0, {"role": "system", "content": prompt})
            chat["messages"] = messages
            if chat["id"] == self.active_chat_id:
                self.messages = messages
        self._persist_locked()
        payload = {
            "type": "settings",
            "settings": self._settings_payload_locked(),
            "model": {"name": llm.MODEL, "base_url": llm.BASE_URL},
            "context": self._context_locked(),
        }
        self._emit_locked(payload)
        return {"settings": payload["settings"], "model": payload["model"],
                "context": payload["context"]}

    def _provider_guard_locked(self):
        if self.closed:
            raise SessionBusy("سرور در حال بسته‌شدن است.")
        if self.busy:
            raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
        if not self.state_dir:
            raise ValueError("ذخیرهٔ تنظیمات در این نشست فعال نیست.")

    def save_provider(self, data):
        if not isinstance(data, dict):
            raise ValueError("مشخصات ارائه‌دهنده معتبر نیست.")
        clear_flag = data.get("clear_api_key", False)
        if not isinstance(clear_flag, bool):
            raise ValueError("clear_api_key must be a boolean")
        with self.lock:
            self._provider_guard_locked()
            saved = webstore.upsert_provider(
                self.state_dir, data, clear_api_key=clear_flag)
            return self._apply_active_provider_locked(saved)

    def delete_provider(self, provider_id):
        if not isinstance(provider_id, str) or not provider_id:
            raise ValueError("شناسهٔ ارائه‌دهنده معتبر نیست.")
        with self.lock:
            self._provider_guard_locked()
            saved = webstore.delete_provider(self.state_dir, provider_id)
            return self._apply_active_provider_locked(saved)

    def set_active_provider(self, provider_id):
        if not isinstance(provider_id, str) or not provider_id:
            raise ValueError("شناسهٔ ارائه‌دهنده معتبر نیست.")
        with self.lock:
            self._provider_guard_locked()
            saved = webstore.set_active_provider(self.state_dir, provider_id)
            return self._apply_active_provider_locked(saved)

    def update_max_parallel_subagents(self, value):
        with self.lock:
            self._provider_guard_locked()
            saved = webstore.set_max_parallel_subagents(
                self.state_dir, value)
            return self._apply_active_provider_locked(saved)

    def update_general_settings(self, data):
        with self.lock:
            self._provider_guard_locked()
            saved = webstore.set_general_settings(
                self.state_dir,
                max_parallel_subagents=data.get(
                    "max_parallel_subagents"))
            return self._apply_active_provider_locked(saved)

    def _new_chat_locked(self, title=None):
        now = time.time()
        chat_id = "c" + uuid.uuid4().hex[:10]
        while chat_id in self.chats:
            chat_id = "c" + uuid.uuid4().hex[:10]
        clean_title = " ".join(str(title or "").split())[:80]
        return {
            "id": chat_id,
            "title": clean_title or DEFAULT_CHAT_TITLE,
            "created_at": now,
            "updated_at": now,
            "messages": [{"role": "system", "content": build_system_prompt()}],
            "timeline": [],
            "first_turn": True,
            "allowlist": [],
            "usage": empty_usage(),
            "exact_context": None,
        }

    def _normalise_chat_locked(self, raw, now):
        if not isinstance(raw, dict):
            return None
        chat_id = raw.get("id")
        if not isinstance(chat_id, str) or not chat_id or chat_id in self.chats:
            return None
        messages = raw.get("messages")
        messages = [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []
        system_prompt = build_system_prompt()
        if messages and messages[0].get("role") == "system":
            messages[0] = {**messages[0], "content": system_prompt}
        else:
            messages.insert(0, {"role": "system", "content": system_prompt})

        timeline = []
        raw_timeline = raw.get("timeline")
        if isinstance(raw_timeline, list):
            for item in raw_timeline:
                if not isinstance(item, dict) or not item.get("kind"):
                    continue
                if item.get("kind") == "tool" and item.get("status") in ("running", "waiting"):
                    item["status"] = "error"
                    item["permission_id"] = None
                    if not item.get("output"):
                        item["output"] = "این اجرا پیش از پایان متوقف شد."
                timeline.append(item)
        max_seq = self.seq
        for item in timeline:
            item_id = item.get("id")
            if isinstance(item_id, str) and item_id.startswith("i") and item_id[1:].isdigit():
                max_seq = max(max_seq, int(item_id[1:]))
        self.seq = max_seq
        for item in timeline:
            if not isinstance(item.get("id"), str) or not item.get("id"):
                item["id"] = self._new_id_locked()

        title = raw.get("title")
        title = " ".join(str(title or "").split())[:80] or DEFAULT_CHAT_TITLE
        allowlist = raw.get("allowlist")
        # Drop legacy first-word/tool-name entries: they are broader than
        # the scoped keys and must not silently survive.
        allowlist = [str(x) for x in allowlist
                     if isinstance(x, str) and (":project" in x
                     or x.startswith("run_bash:exact:")
                     or x.startswith("run_bash:prefix:"))] \
            if isinstance(allowlist, list) else []
        first_turn = raw.get("first_turn")
        if not isinstance(first_turn, bool):
            first_turn = not any(it.get("kind") == "user" for it in timeline)
        try:
            created_at = float(raw.get("created_at"))
        except (TypeError, ValueError):
            created_at = now
        try:
            updated_at = float(raw.get("updated_at"))
        except (TypeError, ValueError):
            updated_at = created_at
        return {
            "id": chat_id,
            "title": title,
            "created_at": created_at,
            "updated_at": updated_at,
            "messages": messages,
            "timeline": timeline,
            "first_turn": first_turn,
            "allowlist": allowlist,
            "usage": raw.get("usage") if isinstance(
                raw.get("usage"), dict) else empty_usage(),
            "exact_context": raw.get("exact_context") if isinstance(
                raw.get("exact_context"), dict) else None,
        }

    def _load_chats_locked(self):
        now = time.time()
        saved = webstore.load_chats(self.state_dir, self.cwd) if self.state_dir else {}
        raw_chats = saved.get("chats") if isinstance(saved, dict) else []
        if isinstance(raw_chats, list):
            for raw in raw_chats:
                chat = self._normalise_chat_locked(raw, now)
                if chat is not None:
                    self.chats[chat["id"]] = chat
        if not self.chats:
            chat = self._new_chat_locked()
            self.chats[chat["id"]] = chat
        active = saved.get("active_chat_id") if isinstance(saved, dict) else None
        if active not in self.chats:
            active = max(self.chats.values(), key=lambda c: c["updated_at"])["id"]
        self._bind_chat_locked(active)

    def _bind_chat_locked(self, chat_id):
        chat = self.chats[chat_id]
        self.active_chat_id = chat_id
        self.messages = chat["messages"]
        self.timeline = chat["timeline"]
        self.first_turn = bool(chat.get("first_turn", True))
        restore_exact(self.messages, chat.get("exact_context"))
        clear_allowlist()
        ALLOWLIST.update(chat.get("allowlist") or [])

    def _sync_active_locked(self):
        chat = self.chats.get(self.active_chat_id)
        if chat is None:
            return
        chat["messages"] = self.messages
        chat["timeline"] = self.timeline
        chat["first_turn"] = self.first_turn
        chat["allowlist"] = sorted(ALLOWLIST)
        chat["exact_context"] = exact_record(self.messages)

    def _persist_locked(self):
        if not self.state_dir:
            return
        self._sync_active_locked()
        chats = []
        for cid in sorted(self.chats,
                          key=lambda key: self.chats[key]["created_at"]):
            chat = self.chats[cid]
            # Oversized image payloads are not kept on disk (see
            # images.stored_messages); the live session keeps them.
            chats.append({**chat, "messages": images_mod.stored_messages(
                chat.get("messages") or [])})
        payload = {
            "version": 1,
            "active_chat_id": self.active_chat_id,
            "chats": chats,
        }
        try:
            webstore.save_chats(self.state_dir, self.cwd, payload)
        except OSError:
            pass

    def _chat_meta_locked(self, chat):
        timeline = chat.get("timeline") or []
        return {
            "id": chat["id"],
            "title": chat["title"],
            "created_at": chat["created_at"],
            "updated_at": chat["updated_at"],
            "message_count": sum(1 for it in timeline
                                 if it.get("kind") in ("user", "assistant")),
            "busy": bool(self.busy and chat["id"] == self.active_chat_id),
        }

    def _chats_list_locked(self):
        chats = sorted(self.chats.values(),
                       key=lambda c: (c["updated_at"], c["created_at"]),
                       reverse=True)
        return [self._chat_meta_locked(c) for c in chats]

    def _emit_chats_locked(self):
        self._emit_locked({"type": "chats", "chats": self._chats_list_locked()})

    def _clear_pending_locked(self):
        self.pending_permission = None
        self._pending.clear()
        self._tool_items.clear()
        self._current_tool_item = None

    def _project_payload_locked(self):
        return {
            "name": os.path.basename(self.cwd) or self.cwd,
            "cwd": self.cwd,
            "branch": self.branch,
            "memory_loaded": any(tag in (
                self.messages[0]["content"] if self.messages else "")
                for tag in ("<project_instructions", "<user_instructions",
                            "<memory_notes")),
            "prefetch": self.prefetch,
            "prefetch_files": self.prefetch_files,
        }

    def _snapshot_locked(self):
        return {
            "type": "snapshot",
            "version": __version__,
            "project": self._project_payload_locked(),
            "mode": self.mode,
            "model": {"name": llm.MODEL, "base_url": llm.BASE_URL},
            "settings": self._settings_payload_locked(),
            "chats": self._chats_list_locked(),
            "active_chat_id": self.active_chat_id,
            "allowlist": sorted(ALLOWLIST),
            "busy": self.busy,
            "timeline": copy.deepcopy(self.timeline),
            "pending_permission": copy.deepcopy(self.pending_permission),
            "context": self._context_locked(),
            "checkpoints": self._checkpoints_locked(),
        }

    def _find_item_locked(self, item_id):
        if item_id is None:
            return None
        for item in self.timeline:
            if item.get("id") == item_id:
                return item
        return None

    def _reset_locked(self):
        chat = self.chats.get(self.active_chat_id)
        if chat is None:
            chat = self._new_chat_locked()
            self.chats[chat["id"]] = chat
            self.active_chat_id = chat["id"]
        clear_allowlist()
        self.messages = [{"role": "system", "content": build_system_prompt()}]
        self.timeline = []
        self.first_turn = True
        self.pending_permission = None
        self._pending.clear()
        self._tool_items.clear()
        self._current_tool_item = None
        self.busy = False
        chat["title"] = DEFAULT_CHAT_TITLE
        chat["messages"] = self.messages
        chat["timeline"] = self.timeline
        chat["first_turn"] = True
        chat["allowlist"] = []
        chat["usage"] = empty_usage()
        chat["exact_context"] = None
        restore_exact(self.messages, None)
        chat["updated_at"] = time.time()

    def _add_note_locked(self, content, tone="info"):
        item = {"id": self._new_id_locked(), "kind": "note",
                "content": content, "tone": tone}
        self.timeline.append(item)
        self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
        return item

    def _touch_active_locked(self):
        chat = self.chats.get(self.active_chat_id)
        if chat is not None:
            chat["updated_at"] = time.time()

    # ------------------------------------------------------------------
    # public read API
    # ------------------------------------------------------------------

    def snapshot(self):
        with self.lock:
            return self._snapshot_locked()

    def context_info(self):
        with self.lock:
            return self._context_locked()

    def list_chats(self):
        with self.lock:
            return {"chats": self._chats_list_locked(),
                    "active_chat_id": self.active_chat_id}

    def settings_info(self):
        with self.lock:
            return {"settings": self._settings_payload_locked(),
                    "model": {"name": llm.MODEL, "base_url": llm.BASE_URL}}

    # ------------------------------------------------------------------
    # project settings (rules + hooks) and checkpoints
    # ------------------------------------------------------------------

    def _checkpoint_store_locked(self):
        if not self.state_dir:
            return None
        return CheckpointStore(self.state_dir, self.cwd,
                               self.active_chat_id or "default")

    def _checkpoints_locked(self):
        store = self._checkpoint_store_locked()
        return store.list() if store is not None else []

    def project_settings_info(self):
        with self.lock:
            path = project_settings.settings_path(self.cwd)
            payload = {"path": ".devagent/settings.json",
                       "exists": os.path.isfile(path), "error": None}
            try:
                payload["settings"] = project_settings.load_settings(self.cwd)
            except project_settings.ProjectSettingsError as e:
                # Show the error in the settings page; saving from there
                # replaces the broken file with a valid one.
                payload["settings"] = project_settings.empty_settings()
                payload["error"] = str(e)
            if not self.busy:
                # Reflect external edits to mcpServers in the status list.
                self.mcp_manager.ensure_current()
            payload["mcp"] = self.mcp_manager.status()
            return payload

    def update_project_settings(self, data):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            clean = project_settings.save_settings(self.cwd, data)
            # Reconnect MCP servers if their config changed, so the new
            # tools (or the connection error) are visible right away.
            self.mcp_manager.ensure_current()
            payload = {"type": "project_settings", "settings": clean,
                       "path": ".devagent/settings.json", "exists": True,
                       "error": None, "mcp": self.mcp_manager.status()}
            self._emit_locked(payload)
            return {k: payload[k] for k in ("settings", "path", "exists",
                                            "error", "mcp")}

    def memory_info(self):
        with self.lock:
            return memory_mod.memory_status(self.cwd)

    def update_memory_notes(self, notes):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            root = memory_mod.find_repo_root(self.cwd)
            memory_mod.write_notes(root, notes)
            return memory_mod.memory_status(self.cwd)

    def skills_info(self):
        with self.lock:
            return skills_mod.skills_status(self.cwd)

    def update_skill(self, data):
        """Create/edit/delete one skill from the settings page."""
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            if not isinstance(data, dict):
                raise ValueError("درخواست مهارت معتبر نیست.")
            action = data.get("action")
            if action == "save":
                skills_mod.save_skill(
                    data.get("scope"), data.get("name"),
                    data.get("description"), data.get("body"), self.cwd,
                    original_name=data.get("original_name"),
                    original_scope=data.get("original_scope"))
            elif action == "delete":
                skills_mod.delete_skill(data.get("scope"),
                                        data.get("name"), self.cwd)
            else:
                raise ValueError("action must be 'save' or 'delete'")
            return skills_mod.skills_status(self.cwd)

    def prompt_templates_info(self):
        with self.lock:
            saved = webstore.load_settings(self.state_dir) \
                if self.state_dir else {}
            return {"builtin": prompt_templates.builtin_templates(),
                    "custom": saved.get("prompt_templates") or []}

    def update_prompt_templates(self, templates):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if not self.state_dir:
                raise ValueError("ذخیرهٔ تنظیمات در این نشست فعال نیست.")
            webstore.save_prompt_templates(self.state_dir, templates)
            return self.prompt_templates_info()

    def list_checkpoints(self):
        with self.lock:
            return {"checkpoints": self._checkpoints_locked()}

    def checkpoint_changes(self, selector=None):
        with self.lock:
            store = self._checkpoint_store_locked()
            if store is None:
                raise ValueError(
                    "ثبت فایل‌های تغییرکرده در این نشست فعال نیست.")
            result = store.changes(selector)
            if result is None:
                raise ChatNotFound(str(selector))
            return {"changes": result}

    def rollback_checkpoint(self, selector=None):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            store = self._checkpoint_store_locked()
            if store is None:
                raise ValueError("ثبت فایل‌های تغییرکرده در این نشست فعال نیست.")
            report = store.rollback(selector)
            if report is None:
                raise ChatNotFound(str(selector))
            # Filename sits between Persian words on every line, never at
            # a line edge, so bidi ordering cannot flip the line.
            parts = []
            for path in report["restored"]:
                parts.append(f"فایل {path} بازیابی شد.")
            for path in report["deleted"]:
                parts.append(f"فایل {path} حذف شد، چون در آن نوبت ساخته شده بود.")
            for path in report["unchanged"]:
                parts.append(f"فایل {path} بدون تغییر ماند.")
            for item in report["skipped"]:
                parts.append(f"فایل {item['path']} رد شد: {item['reason']}")
            for item in report["errors"]:
                parts.append(f"در فایل {item['path']} خطا رخ داد: {item['error']}")
            note = ("بازگردانی فایل‌های تغییرکردهٔ نوبت " + report["checkpoint_id"] + " انجام شد."
                    + ("\n" + "\n".join(parts) if parts else "")
                    + "\nتغییرات شل (run_bash) در فایل‌های تغییرکرده ثبت نمی‌شوند.")
            self._add_note_locked(note, tone="warn" if report["errors"]
                                  else "good")
            self._touch_active_locked()
            self._persist_locked()
            checkpoints = self._checkpoints_locked()
            self._emit_locked({"type": "checkpoints",
                               "checkpoints": checkpoints})
            return {"report": report, "checkpoints": checkpoints}

    # ------------------------------------------------------------------
    # conversations + runtime settings
    # ------------------------------------------------------------------

    def create_chat(self, title=None):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            self._sync_active_locked()
            chat = self._new_chat_locked(title)
            self.chats[chat["id"]] = chat
            self._bind_chat_locked(chat["id"])
            self._clear_pending_locked()
            self._persist_locked()
            self._emit_locked(self._snapshot_locked())
            return chat["id"]

    def select_chat(self, chat_id):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            if chat_id not in self.chats:
                raise ChatNotFound(chat_id)
            if chat_id == self.active_chat_id:
                return chat_id
            self._sync_active_locked()
            self._bind_chat_locked(chat_id)
            self._clear_pending_locked()
            self._persist_locked()
            self._emit_locked(self._snapshot_locked())
            return chat_id

    def delete_chat(self, chat_id):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            if chat_id not in self.chats:
                raise ChatNotFound(chat_id)
            self._sync_active_locked()
            was_active = chat_id == self.active_chat_id
            del self.chats[chat_id]
            active_changed = False
            if not self.chats:
                chat = self._new_chat_locked()
                self.chats[chat["id"]] = chat
                self._bind_chat_locked(chat["id"])
                self._clear_pending_locked()
                active_changed = True
            elif was_active:
                next_chat = max(self.chats.values(),
                                key=lambda c: (c["updated_at"], c["created_at"]))
                self._bind_chat_locked(next_chat["id"])
                self._clear_pending_locked()
                active_changed = True
            self._persist_locked()
            if active_changed:
                self._emit_locked(self._snapshot_locked())
            else:
                self._emit_chats_locked()
            return active_changed

    def change_cwd(self, cwd):
        if not isinstance(cwd, str):
            raise ValueError("مسیر پوشه باید متن باشد.")
        raw = cwd.strip().strip('"').strip("'")
        if not raw:
            raise ValueError("مسیر پوشه را وارد کنید.")
        candidate = os.path.expanduser(raw)
        if not os.path.isabs(candidate):
            candidate = os.path.join(self.cwd, candidate)
        path = os.path.abspath(candidate)
        if not os.path.isdir(path):
            raise ValueError("پوشه پیدا نشد یا مسیر معتبر نیست.")
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            if os.path.realpath(path) == os.path.realpath(self.cwd):
                self.branch = _git_branch(self.cwd)
                return self._project_payload_locked()
            self._sync_active_locked()
            self._persist_locked()
            try:
                os.chdir(path)
            except OSError as e:
                raise ValueError(f"تغییر پوشه ممکن نشد: {e}")
            self.cwd = os.path.abspath(os.getcwd())
            self.branch = _git_branch(self.cwd)
            # MCP servers belong to the project: shut the old project's
            # down and connect the new project's.
            self.mcp_manager.close()
            BG_MANAGER.stop_all()  # belonged to the old project
            self.mcp_manager = McpManager(self.cwd)
            self.mcp_manager.ensure_current()
            # Relative paths are now in a different project; drop any armed
            # read-before-edit state so the gate cannot be bypassed by name.
            READ_STATE.clear()
            self.chats = {}
            self.active_chat_id = None
            self.messages = []
            self.timeline = []
            self.first_turn = True
            self._clear_pending_locked()
            self._load_chats_locked()
            self._emit_locked(self._snapshot_locked())
            return self._project_payload_locked()

    def set_mode(self, mode):
        if not isinstance(mode, str) or mode not in AGENT_MODES:
            raise ValueError("حالت انتخاب‌شده معتبر نیست.")
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            self.mode = mode
            self._emit_locked({"type": "mode", "mode": mode})
            return mode

    def update_settings(self, base_url=None, model=None, api_key=None,
                        clear_api_key=False):
        if not isinstance(clear_api_key, bool):
            raise ValueError("clear_api_key must be a boolean")
        if base_url is not None:
            if not isinstance(base_url, str):
                raise ValueError("base_url must be a string")
            base_url = base_url.strip().rstrip("/")
            parsed = urlparse(base_url)
            if (parsed.scheme not in ("http", "https") or not parsed.netloc
                    or any(ch.isspace() for ch in base_url)):
                raise ValueError("base_url باید یک آدرس معتبر http(s) باشد.")
            if len(base_url) > 500:
                raise ValueError("base_url خیلی طولانی است.")
        if model is not None:
            if not isinstance(model, str):
                raise ValueError("model must be a string")
            model = model.strip()
            if not model:
                raise ValueError("نام مدل نمی‌تواند خالی باشد.")
            if len(model) > 200 or any(ch.isspace() for ch in model):
                raise ValueError("نام مدل معتبر نیست.")
        if api_key is not None:
            if not isinstance(api_key, str):
                raise ValueError("api_key must be a string")
            api_key = api_key.strip()
            if any(ord(ch) < 32 for ch in api_key):
                raise ValueError("کلید API شامل کاراکتر غیرمجاز است.")
            if len(api_key) > 500:
                raise ValueError("کلید API خیلی طولانی است.")
            # A blank input means "keep the current key"; clearing is explicit.
            if not api_key:
                api_key = None
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            new_base_url = base_url if base_url is not None else llm.BASE_URL
            new_model = model if model is not None else llm.MODEL
            if clear_api_key:
                new_api_key = None
            elif api_key is not None:
                new_api_key = api_key
            else:
                new_api_key = llm.API_KEY
            try:
                llm.configure(api_key=new_api_key, base_url=new_base_url,
                              model=new_model)
            except Exception as e:
                raise ValueError(f"اعتبارسنجی تنظیمات ناموفق بود: {e}")
            if self.state_dir:
                try:
                    webstore.save_settings(self.state_dir, {
                        "api_key": new_api_key or "",
                        "base_url": new_base_url,
                        "model": new_model,
                    })
                except OSError:
                    pass
            saved = webstore.load_settings(self.state_dir) \
                if self.state_dir else {}
            return self._apply_active_provider_locked(saved)

    # ------------------------------------------------------------------
    # SSE subscribers
    # ------------------------------------------------------------------

    def subscribe(self):
        q = queue.Queue()
        with self.lock:
            if self.closed:
                q.put(None)
            else:
                self.subscribers.add(q)
                # Snapshot and subscription happen under one lock, so the
                # first event handed to the client is the snapshot and nothing
                # can slip in between.
                q.put(self._snapshot_locked())
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.subscribers.discard(q)

    # ------------------------------------------------------------------
    # agent turn
    # ------------------------------------------------------------------

    def start_turn(self, text, attachments=None):
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise ValueError("متن پیام باید رشته باشد.")
        text = text.strip()
        normalised_attachments, images = _normalise_attachments(attachments)
        if not text and not normalised_attachments and not images:
            raise ValueError("empty message")
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            self.busy = True
            self.stop_event.clear()
            chat = self.chats[self.active_chat_id]
            if chat.get("title") == DEFAULT_CHAT_TITLE:
                title_source = text or (
                    normalised_attachments[0]["name"]
                    if normalised_attachments else images[0]["name"])
                chat["title"] = _derive_title(title_source)
            chat["updated_at"] = time.time()
            parts = []
            prefetched = False
            if self.first_turn and self.prefetch:
                parts.append(project_snapshot(
                    self.cwd, max_files=max(self.prefetch_files, 0)))
                prefetched = True
            if normalised_attachments:
                parts.append(_format_attachments(normalised_attachments))
            instruction = MODE_INSTRUCTIONS.get(self.mode)
            if instruction:
                parts.append(f"# Agent mode: {self.mode}\n{instruction}")
            if parts:
                content = ("\n\n".join(parts) + "\n\n# User request\n"
                           + (text or "(see attached files)"))
            else:
                content = text
            self.first_turn = False
            if images:
                content = images_mod.content_parts(content, images)
            self.messages.append({"role": "user", "content": content})
            item = {"id": self._new_id_locked(), "kind": "user",
                    "content": text, "prefetched": prefetched}
            if normalised_attachments or images:
                item["attachments"] = [
                    {"name": att["name"], "size": att["size"]}
                    for att in normalised_attachments] + [
                    {"name": img["name"], "size": img["size"],
                     "kind": "image",
                     **({"thumbnail": thumb} if (thumb :=
                         images_mod.thumbnail_of(img)) else {})}
                    for img in images]
            self.timeline.append(item)
            self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
            self._emit_locked({"type": "turn_start",
                               "user_item_id": item["id"],
                               "title": chat["title"]})
            self._persist_locked()
            turn_chat_id = self.active_chat_id
            turn_label = text or (
                normalised_attachments[0]["name"] if normalised_attachments
                else images[0]["name"] if images else "")
        worker = threading.Thread(
            target=self._run_turn, args=(turn_chat_id, turn_label),
            name="devagent-turn", daemon=True)
        worker.start()

    def _run_turn(self, chat_id=None, label=""):
        answer = None
        error = None
        turn_usage = empty_usage()
        try:
            kwargs = {"on_event": self._on_agent_event}
            params = inspect.signature(run_agent).parameters
            if "mode" in params:
                kwargs["mode"] = self.mode
            if "stop_event" in params:
                kwargs["stop_event"] = self.stop_event
            if "stream" in params:
                kwargs["stream"] = True
            if "usage_out" in params:
                kwargs["usage_out"] = turn_usage
            if "checkpoint_manager" in params and self.state_dir:
                kwargs["checkpoint_manager"] = CheckpointManager(
                    CheckpointStore(self.state_dir, self.cwd,
                                    chat_id or self.active_chat_id
                                    or "default"),
                    label=label)
            if "mcp_manager" in params:
                kwargs["mcp_manager"] = self.mcp_manager
            if "max_parallel_subagents" in params:
                # Fresh shared settings for every turn.
                saved = webstore.load_settings(self.state_dir) \
                    if self.state_dir else {}
                kwargs["max_parallel_subagents"] = saved.get(
                    "max_parallel_subagents",
                    webstore.DEFAULT_MAX_PARALLEL_SUBAGENTS)
            answer = run_agent(self.messages, self.ask_user, **kwargs)
        except AgentStopped:
            answer = "[stopped: قطع شد]"
        except VisionNotSupported as e:
            error = ("مدل فعلی ورودی تصویر را پشتیبانی نمی‌کند. "
                     "پیام شما نگه داشته شد؛ برای پرسش دربارهٔ تصویر "
                     f"مدل بینایی انتخاب کنید. ({e})")
        except Exception as e:  # API/network failure is shown, not fatal
            error = f"{type(e).__name__}: {e}"
        with self.lock:
            if error is not None:
                item = {"id": self._new_id_locked(), "kind": "assistant",
                        "content": f"خطا در ارتباط با مدل:\n{error}",
                        "tone": "error"}
            else:
                text = answer if isinstance(answer, str) else ""
                if not text:
                    text = "پاسخی از مدل دریافت نشد."
                stopped = text.startswith("[stopped:") or \
                    text.startswith("[error:")
                item = {"id": self._new_id_locked(), "kind": "assistant",
                        "content": text,
                        "tone": "warn" if stopped else "normal"}
                if turn_usage.get("total_tokens"):
                    item["usage"] = dict(turn_usage)
                    cost = estimate_cost(
                        turn_usage,
                        webstore.load_settings(self.state_dir) if self.state_dir else {})
                    if cost is not None:
                        item["usage"]["cost"] = cost
            self.timeline.append(item)
            chat = self.chats.get(self.active_chat_id)
            if chat is not None:
                chat["updated_at"] = time.time()
                totals = chat.setdefault("usage", empty_usage())
                add_usage(totals, turn_usage)
            self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
            self.busy = False
            self._current_tool_item = None
            self._persist_locked()
            ctx = self._emit_context_locked()
            event_type = "turn_error" if error is not None else "turn_done"
            payload = {"type": event_type, "context": ctx,
                       "allowlist": sorted(ALLOWLIST),
                       "checkpoints": self._checkpoints_locked(),
                       "usage": dict(turn_usage),
                       "session_usage": dict(
                           (self.chats.get(self.active_chat_id) or {})
                           .get("usage") or empty_usage())}
            if error is not None:
                payload["message"] = error
            self._emit_locked(payload)

    def _on_agent_event(self, kind, data):
        with self.lock:
            if kind == "text_delta":
                self._emit_locked({"type": "text_delta",
                                   "text": data.get("text", "")})
                return
            if kind == "step":
                self._emit_locked({"type": "step",
                                   "step": data.get("step", 1)})
                return
            if kind == "usage":
                return  # aggregated into the turn item/payload
            if kind == "tool_call":
                call_id = data.get("call_id")
                decision = data.get("decision") or ""
                item = {
                    "id": self._new_id_locked(),
                    "kind": "tool",
                    "call_id": call_id,
                    "name": data.get("name") or "tool",
                    "args": data.get("args"),
                    "reason": data.get("reason") or "",
                    "decision": decision,
                    "status": "error" if decision == "error" else "running",
                    "output": None,
                    "permission_id": None,
                    "subagent_type": data.get("subagent_type"),
                    "parent_call_id": data.get("parent_call_id"),
                }
                self.timeline.append(item)
                self._tool_items[call_id] = item["id"]
                self._current_tool_item = item["id"]
                self._touch_active_locked()
                self._persist_locked()
                self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
            elif kind == "tool_result":
                call_id = data.get("call_id")
                item = self._find_item_locked(self._tool_items.get(call_id))
                if item is None:
                    return
                content = data.get("content")
                if not isinstance(content, str):
                    content = str(content)
                # The model still receives the full tool result via messages;
                # the browser only needs a bounded preview to stay responsive.
                display = _shorten_output(content)
                item["output"] = display
                if item["status"] in ("running", "waiting"):
                    if content.startswith("<tool_error>the user denied"):
                        item["status"] = "denied"
                    elif content.startswith("<tool_error>"):
                        item["status"] = "error"
                    else:
                        item["status"] = "done"
                self._tool_items.pop(call_id, None)
                self._touch_active_locked()
                self._persist_locked()
                self._emit_locked({
                    "type": "item_update",
                    "id": item["id"],
                    "patch": {"status": item["status"], "output": display,
                              "permission_id": None},
                })
                self._emit_locked({"type": "allowlist",
                                   "allowlist": sorted(ALLOWLIST)})
            elif kind == "subagent":
                item = self._find_item_locked(
                    self._tool_items.get(data.get("call_id")))
                if item is None:
                    return
                item["subagent_type"] = data.get("subagent_type")
                item["subagent_task"] = data.get("task")
                item["subagent_status"] = data.get("status")
                item["subagent_detail"] = data.get("detail") or ""
                self._touch_active_locked()
                self._persist_locked()
                self._emit_locked({
                    "type": "item_update", "id": item["id"],
                    "patch": {"subagent_type": item["subagent_type"],
                              "subagent_task": item["subagent_task"],
                              "subagent_status": item["subagent_status"],
                              "subagent_detail": item["subagent_detail"]},
                })
            elif kind == "checkpoint":
                self._emit_locked({"type": "checkpoints",
                                   "checkpoints": self._checkpoints_locked()})
                cp = data.get("checkpoint") or {}
                self._add_note_locked(
                    "فایل‌های این نوبت در بخش «فایل‌های تغییرکرده» "
                    "ثبت شد؛ از آنجا می‌توانید تغییرات را ببینید و "
                    "برگردانید. تغییرات شل ثبت نمی‌شوند.", tone="info")
            elif kind == "hook":
                # Hook output is already in the tool card/result; no extra
                # timeline noise needed.
                return
            elif kind == "compacted":
                self._touch_active_locked()
                self._persist_locked()
                self._add_note_locked(
                    "تاریخچه به‌طور خودکار فشرده شد؛ اندازهٔ دقیق بعد از "
                    "فراخوانی بعدی مدل معلوم می‌شود.",
                    tone="info")

    # ------------------------------------------------------------------
    # permissions (blocking, answered by POST /api/permission)
    # ------------------------------------------------------------------

    def ask_user(self, tool, args, why, meta=None):
        perm_id = "p" + uuid.uuid4().hex[:10]
        event = threading.Event()
        with self.lock:
            if self.closed:
                return "no"
            meta = meta or {}
            # Parallel subagents: attach to the exact tool card that
            # asked, not whichever card was created most recently.
            item_id = self._tool_items.get(meta.get("call_id")) \
                or self._current_tool_item
            permission = {"id": perm_id, "tool": tool, "args": args,
                          "why": why, "item_id": item_id,
                          "sensitive": bool(meta.get("sensitive")),
                          "outside_project": bool(meta.get("outside_project")),
                          "always_allowed": bool(meta.get("always_allowed", True))}
            self.pending_permission = permission
            entry = {"event": event, "decision": "no", "resolved": False,
                     "item_id": item_id}
            self._pending[perm_id] = entry
            item = self._find_item_locked(item_id)
            if item is not None:
                item["status"] = "waiting"
                item["permission_id"] = perm_id
                self._emit_locked({
                    "type": "item_update",
                    "id": item_id,
                    "patch": {"status": "waiting", "permission_id": perm_id},
                })
            self._emit_locked({"type": "permission_request",
                               "permission": copy.deepcopy(permission)})
        if not event.wait(timeout=self.permission_timeout):
            self.resolve_permission(perm_id, "no")  # auto-deny
        with self.lock:
            self._pending.pop(perm_id, None)
            return entry["decision"]

    def resolve_permission(self, perm_id, decision):
        if decision not in ("yes", "always", "no"):
            return False
        with self.lock:
            entry = self._pending.get(perm_id)
            if entry is None or entry.get("resolved") or self.closed:
                return False
            entry["resolved"] = True
            if decision == "always" and self.pending_permission and \
                    not self.pending_permission.get("always_allowed", True):
                decision = "yes"  # run once, never remember
            entry["decision"] = decision
            item = self._find_item_locked(entry.get("item_id"))
            patch = {"permission_id": None}
            if item is not None:
                item["status"] = "denied" if decision == "no" else "running"
                item["permission_id"] = None
                patch["status"] = item["status"]
            if (self.pending_permission or {}).get("id") == perm_id:
                self.pending_permission = None
            self._emit_locked({
                "type": "permission_resolved",
                "id": perm_id,
                "decision": decision,
                "item_id": entry.get("item_id"),
                "patch": patch,
            })
            entry["event"].set()
        return True

    # ------------------------------------------------------------------
    # manual commands
    # ------------------------------------------------------------------

    def stop_turn(self):
        """Stop button: interrupt the running turn and deny any pending
        permission so the worker thread can unwind immediately."""
        with self.lock:
            self.stop_event.set()
            for perm_id, entry in list(self._pending.items()):
                if not entry.get("resolved"):
                    entry["resolved"] = True
                    entry["decision"] = "no"
                    entry["event"].set()
            self.pending_permission = None
            self._emit_locked({"type": "stop_requested"})
            return True

    def revoke_allowlist(self, entry):
        with self.lock:
            ALLOWLIST.discard(entry)
            self._sync_active_locked()
            self._persist_locked()
            self._emit_locked({"type": "allowlist",
                               "allowlist": sorted(ALLOWLIST)})
            return sorted(ALLOWLIST)

    def compact_now(self):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            self.busy = True
            self.stop_event.clear()
            self._emit_locked({"type": "turn_start"})
        error = None
        new_messages = None
        try:
            new_messages = compact(self.messages)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
        with self.lock:
            compacted = False
            self.busy = False
            if error is not None:
                message = f"فشرده‌سازی ناموفق بود: {error}"
                self._emit_locked({"type": "turn_error", "message": message,
                                   "context": self._context_locked()})
            else:
                if new_messages is self.messages:
                    self._add_note_locked(
                        "تاریخچه برای فشرده‌سازی کوتاه است؛ برای خلاصه‌سازی "
                        "باید بیش از ۶ پیام اخیر وجود داشته باشد.", tone="info")
                else:
                    self.messages[:] = new_messages
                    self._add_note_locked(
                        "تاریخچه فشرده شد "
                        "(سیستم‌پرامپت + خلاصه + پیام‌های اخیر حفظ شد)؛ "
                        "اندازهٔ دقیق بعد از فراخوانی بعدی مدل معلوم می‌شود.",
                        tone="good")
                    compacted = True
                self._touch_active_locked()
                self._persist_locked()
                ctx = self._emit_context_locked()
                self._emit_locked({"type": "turn_done", "context": ctx,
                                   "compacted": compacted})
                result = {"compacted": compacted, "context": ctx}
        if error is not None:
            raise RuntimeError(message)
        return result

    def reset(self):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            self._reset_locked()
            self._persist_locked()
            self._emit_locked(self._snapshot_locked())

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.mcp_manager.close()
            BG_MANAGER.stop_all()
            for entry in self._pending.values():
                if not entry.get("resolved"):
                    entry["decision"] = "no"
                entry["event"].set()
            self._pending.clear()
            self.pending_permission = None
            for q in list(self.subscribers):
                q.put(None)


# ----------------------------------------------------------------------
# HTTP layer
# ----------------------------------------------------------------------

def _safe_file(root, relative):
    root_real = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(root_real, relative))
    try:
        if os.path.commonpath([root_real, candidate]) != root_real:
            return None
    except ValueError:
        return None
    return candidate if os.path.isfile(candidate) else None


class WebHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Keep the terminal banner clean; the browser shows real errors.
        pass

    def _common_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _send_json(self, code, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._common_headers()
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_file(self, path, set_token_cookie=False):
        ext = os.path.splitext(path)[1].lower()
        ctype = STATIC_TYPES.get(ext, "application/octet-stream")
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            self._send_json(404, {"error": "not_found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ext == ".woff2":
            self.send_header("Cache-Control", "public, max-age=86400")
        else:
            self.send_header("Cache-Control", "no-cache")
        self._common_headers()
        if ext == ".html":
            # CSP stays same-origin except for on-device voice input:
            # - connect-src: the TinyASR model files are fetched by the
            #   browser directly from Hugging Face (resolve URL on
            #   huggingface.co, redirected to its LFS/Xet CDN hosts);
            #   nothing else external is contacted and no audio is sent.
            # - worker-src 'self' blob:: the recognition worker is a
            #   same-origin static file; blob: covers the AudioWorklet
            #   processor module built from a Blob in app.js.
            # - script-src 'wasm-unsafe-eval' blob:: compiling the
            #   bundled TinyASR WebAssembly, and the same Blob worklet
            #   module (worklets fall back to script-src in some
            #   browsers). No 'unsafe-eval' for plain JS.
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; "
                "script-src 'self' 'wasm-unsafe-eval' blob:; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "font-src 'self'; "
                "connect-src 'self' https://huggingface.co "
                "https://cdn-lfs.huggingface.co https://*.hf.co; "
                "worker-src 'self' blob:; "
                "frame-ancestors 'none'; base-uri 'none'; "
                "form-action 'self'")
        if set_token_cookie and getattr(self.server, "token", None):
            self.send_header(
                "Set-Cookie",
                f"devagent_token={self.server.token}; Path=/; HttpOnly; "
                "SameSite=Strict")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_error_json(self, code, error, message):
        self._send_json(code, {"error": error, "message": message})

    def _read_json(self, max_bytes=1_000_000):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length < 0 or length > max_bytes:
            raise ValueError("request body too large")
        # Read the body before rejecting the content type so clients get a
        # clean error response instead of a connection reset on Windows.
        raw = self.rfile.read(length) if length else b"{}"
        if ctype != "application/json":
            raise ValueError("Content-Type must be application/json")
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid JSON body")
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = (self.headers.get("Host") or "").lower()
        parsed = urlparse(origin)
        return parsed.scheme in ("http", "https") and parsed.netloc.lower() == host

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return hostname in LOOPBACK_HOSTS

    def _token_ok(self):
        token = getattr(self.server, "token", None)
        if not token:
            return True
        supplied = self.headers.get("X-Devagent-Token") or ""
        if not supplied:
            qs = parse_qs(urlparse(self.path).query)
            supplied = (qs.get("token") or [""])[0]
        if not supplied:
            for part in (self.headers.get("Cookie") or "").split(";"):
                part = part.strip()
                if part.startswith("devagent_token="):
                    supplied = part[len("devagent_token="):]
        return bool(supplied) and hmac.compare_digest(supplied, token)

    def _auth_ok(self):
        if not self._host_ok():
            self._send_error_json(403, "bad_host", "Host is not allowed")
            return False
        if not self._token_ok():
            self._send_error_json(401, "bad_token",
                                  "توکن دسترسی معتبر نیست؛ لینک چاپ‌شده در ترمینال را باز کنید.")
            return False
        return True

    def _discard_body(self):
        """Drain a small request body before closing, avoiding TCP resets."""
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return
        if 0 < length <= 1_000_000:
            try:
                self.rfile.read(length)
            except OSError:
                pass

    # -- GET -----------------------------------------------------------

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        session = self.server.session
        if not self._auth_ok():
            return

        if path in ("/", "/index.html"):
            asset = _safe_file(STATIC_ROOT, "index.html")
            if asset is None:
                self._send_error_json(500, "missing_ui", "index.html is missing")
            else:
                self._send_file(asset, set_token_cookie=True)
            return
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            asset = _safe_file(STATIC_ROOT, rel)
            if asset is None:
                self._send_json(404, {"error": "not_found"})
            else:
                self._send_file(asset)
            return
        if path.startswith("/fonts/"):
            rel = path[len("/fonts/"):]
            asset = _safe_file(os.path.join(STATIC_ROOT, "fonts"), rel)
            if asset is None:
                self._send_json(404, {"error": "not_found"})
            else:
                self._send_file(asset)
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/state":
            self._send_json(200, session.snapshot())
            return
        if path == "/api/context":
            self._send_json(200, {"context": session.context_info()})
            return
        if path == "/api/chats":
            self._send_json(200, session.list_chats())
            return
        if path == "/api/settings":
            self._send_json(200, session.settings_info())
            return
        if path == "/api/project-settings":
            self._send_json(200, session.project_settings_info())
            return
        if path == "/api/memory":
            self._send_json(200, session.memory_info())
            return
        if path == "/api/prompt-templates":
            self._send_json(200, session.prompt_templates_info())
            return
        if path == "/api/skills":
            self._send_json(200, session.skills_info())
            return
        if path == "/api/checkpoints":
            self._send_json(200, session.list_checkpoints())
            return
        if path == "/api/checkpoints/changes":
            qs = parse_qs(urlparse(self.path).query)
            try:
                payload = session.checkpoint_changes(
                    (qs.get("id") or [None])[0])
            except ChatNotFound:
                self._send_error_json(404, "checkpoint_not_found",
                                      "این نوبت تغییر فایل پیدا نشد.")
            except ValueError as e:
                self._send_error_json(400, "bad_checkpoint", str(e))
            else:
                self._send_json(200, payload)
            return
        if path == "/api/background":
            self._send_json(200, {"processes": BG_MANAGER.entries()})
            return
        if path == "/api/background/output":
            qs = parse_qs(urlparse(self.path).query)
            payload = BG_MANAGER.output_snapshot((qs.get("id") or [""])[0])
            if payload is None:
                self._send_error_json(404, "background_not_found",
                                      "این فرایند پس‌زمینه پیدا نشد.")
            else:
                self._send_json(200, payload)
            return
        if path == "/api/directories":
            qs = parse_qs(urlparse(self.path).query)
            try:
                payload = list_directories((qs.get("path") or [""])[0],
                                           session.cwd)
            except ValueError as e:
                self._send_error_json(400, "bad_path", str(e))
            else:
                self._send_json(200, payload)
            return
        if path == "/api/events":
            self._handle_sse(session)
            return
        self._send_json(404, {"error": "not_found"})

    def _handle_sse(self, session):
        q = session.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self._common_headers()
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                try:
                    event = q.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if event is None:
                    break
                payload = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError,
                ConnectionError, OSError):
            pass
        finally:
            session.unsubscribe(q)

    # -- POST ----------------------------------------------------------

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        session = self.server.session
        if not self._auth_ok():
            self._discard_body()
            self.close_connection = True
            return
        if not self._origin_ok():
            self._discard_body()
            self.close_connection = True
            self._send_error_json(403, "bad_origin", "Origin is not allowed")
            return
        try:
            # Chat may carry up to ~10 MB of images (base64-inflated);
            # every other endpoint keeps the small cap.
            data = self._read_json(
                max_bytes=16_000_000 if path == "/api/chat" else 1_000_000)
        except ValueError as e:
            self.close_connection = True
            self._send_error_json(400, "bad_request", str(e))
            return

        if path == "/api/chat":
            text = data.get("text", "")
            if text is None:
                text = ""
            if not isinstance(text, str):
                self._send_error_json(400, "empty_message",
                                      "متن پیام باید رشته باشد.")
                return
            try:
                session.start_turn(text, attachments=data.get("attachments"))
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                message = str(e)
                code = "empty_message" if message == "empty message" else "bad_attachments"
                if code == "empty_message":
                    message = "متن پیام خالی است."
                self._send_error_json(400, code, message)
            else:
                self._send_json(202, {"ok": True})
            return

        if path == "/api/permission":
            perm_id = data.get("id")
            decision = data.get("decision")
            if not isinstance(perm_id, str) or decision not in ("yes", "always", "no"):
                self._send_error_json(400, "bad_request",
                                      "id and decision (yes/always/no) are required")
                return
            if session.resolve_permission(perm_id, decision):
                self._send_json(200, {"ok": True})
            else:
                self._send_error_json(409, "no_such_permission",
                                      "این درخواست مجوز دیگر فعال نیست.")
            return

        if path == "/api/stop":
            session.stop_turn()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/allowlist/revoke":
            entry = data.get("entry")
            if not isinstance(entry, str) or not entry:
                self._send_error_json(400, "bad_request", "entry is required")
                return
            self._send_json(200, {"ok": True,
                                  "allowlist": session.revoke_allowlist(entry)})
            return

        if path == "/api/compact":
            try:
                result = session.compact_now()
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except Exception as e:
                message = str(e)
                if not message.startswith("فشرده‌سازی ناموفق بود:"):
                    message = f"فشرده‌سازی ناموفق بود: {type(e).__name__}: {message}"
                self._send_error_json(502, "compact_failed", message)
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path == "/api/reset":
            try:
                session.reset()
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            else:
                self._send_json(200, {"ok": True})
            return

        if path == "/api/chats/new":
            title = data.get("title")
            if title is not None and not isinstance(title, str):
                self._send_error_json(400, "bad_request",
                                      "title must be a string")
                return
            try:
                chat_id = session.create_chat(title)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            else:
                self._send_json(200, {"ok": True, "active_chat_id": chat_id})
            return

        if path == "/api/chats/select":
            chat_id = data.get("id")
            if not isinstance(chat_id, str) or not chat_id:
                self._send_error_json(400, "bad_request", "id is required")
                return
            try:
                active = session.select_chat(chat_id)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ChatNotFound:
                self._send_error_json(404, "chat_not_found",
                                      "این گفتگو پیدا نشد.")
            else:
                self._send_json(200, {"ok": True, "active_chat_id": active})
            return

        if path == "/api/chats/delete":
            chat_id = data.get("id")
            if not isinstance(chat_id, str) or not chat_id:
                self._send_error_json(400, "bad_request", "id is required")
                return
            try:
                active_changed = session.delete_chat(chat_id)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ChatNotFound:
                self._send_error_json(404, "chat_not_found",
                                      "این گفتگو پیدا نشد.")
            else:
                self._send_json(200, {"ok": True,
                                      "active_changed": active_changed})
            return

        if path == "/api/project":
            try:
                project = session.change_cwd(data.get("cwd"))
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_project", str(e))
            else:
                self._send_json(200, {"ok": True, "project": project})
            return

        if path == "/api/mode":
            try:
                mode = session.set_mode(data.get("mode"))
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_mode", str(e))
            else:
                self._send_json(200, {"ok": True, "mode": mode})
            return

        if path == "/api/settings":
            clear_flag = data.get("clear_api_key", False)
            if not isinstance(clear_flag, bool):
                self._send_error_json(400, "bad_request",
                                      "clear_api_key must be a boolean")
                return
            try:
                result = session.update_settings(
                    base_url=data.get("base_url"),
                    model=data.get("model"),
                    api_key=data.get("api_key"),
                    clear_api_key=clear_flag,
                )
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_settings", str(e))
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path == "/api/settings/general":
            try:
                result = session.update_general_settings(data)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_settings", str(e))
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path == "/api/project-settings":
            # Accept {"settings": {...}} or the settings object itself.
            payload = data.get("settings", data)
            try:
                result = session.update_project_settings(payload)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_project_settings", str(e))
            except OSError as e:
                self._send_error_json(
                    500, "save_failed",
                    f"ذخیرهٔ تنظیمات پروژه ممکن نشد: {e}")
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path == "/api/memory":
            try:
                result = session.update_memory_notes(data.get("notes"))
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_memory", str(e))
            except OSError as e:
                self._send_error_json(
                    500, "save_failed", f"ذخیرهٔ حافظه ممکن نشد: {e}")
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path == "/api/prompt-templates":
            try:
                result = session.update_prompt_templates(
                    data.get("templates"))
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_prompt_templates", str(e))
            except OSError as e:
                self._send_error_json(
                    500, "save_failed", f"ذخیرهٔ قالب‌ها ممکن نشد: {e}")
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path == "/api/skills":
            try:
                result = session.update_skill(data)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_skill", str(e))
            except OSError as e:
                self._send_error_json(
                    500, "save_failed", f"ذخیرهٔ مهارت ممکن نشد: {e}")
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path in ("/api/providers", "/api/providers/delete",
                    "/api/providers/active"):
            try:
                if path == "/api/providers":
                    result = session.save_provider(data)
                elif path == "/api/providers/delete":
                    result = session.delete_provider(data.get("id"))
                else:
                    result = session.set_active_provider(data.get("id"))
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "bad_provider", str(e))
            except OSError as e:
                self._send_error_json(
                    500, "save_failed",
                    f"ذخیرهٔ ارائه‌دهنده ممکن نشد: {e}")
            else:
                self._send_json(200, {"ok": True, **result})
            return

        if path == "/api/background/stop":
            process_id = data.get("id")
            if not isinstance(process_id, str) or not process_id:
                self._send_error_json(400, "bad_request",
                                      "id must be a string")
                return
            if BG_MANAGER.output_snapshot(process_id) is None:
                self._send_error_json(404, "background_not_found",
                                      "این فرایند پس‌زمینه پیدا نشد.")
                return
            BG_MANAGER.stop(process_id)
            self._send_json(200, {"ok": True,
                                  "processes": BG_MANAGER.entries()})
            return
        if path == "/api/checkpoints/rollback":
            selector = data.get("id", data.get("selector"))
            if selector is not None and not isinstance(selector, (str, int)):
                self._send_error_json(400, "bad_request",
                                      "id must be a string")
                return
            try:
                result = session.rollback_checkpoint(selector)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ChatNotFound:
                self._send_error_json(404, "checkpoint_not_found",
                                      "این نوبت تغییر فایل پیدا نشد.")
            except ValueError as e:
                self._send_error_json(400, "bad_checkpoint", str(e))
            else:
                self._send_json(200, {"ok": True, **result})
            return

        self._send_json(404, {"error": "not_found"})


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port, which
    # would make a port conflict fail silently (and split browser traffic
    # between two servers). Only enable address reuse on POSIX.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, session, token=None):
        self.session = session
        self.token = token or secrets.token_urlsafe(24)
        super().__init__(address, WebHandler)


def _apply_saved_settings(state_dir):
    try:
        webstore.apply_saved_settings(state_dir)
    except Exception:
        pass

def create_server(cwd, host="127.0.0.1", port=8765, prefetch=True,
                  prefetch_files=40, state_dir=None, token=None):
    """Create (but do not start) a WebServer + AgentSession for `cwd`."""
    os.chdir(cwd)
    state_dir = (os.path.abspath(state_dir) if state_dir
                 else webstore.default_state_dir())
    _apply_saved_settings(state_dir)
    session = AgentSession(os.getcwd(), prefetch=prefetch,
                           prefetch_files=prefetch_files,
                           state_dir=state_dir)
    try:
        server = WebServer((host, port), session, token=token)
    except Exception:
        session.close()
        raise
    return server, session


def _browser_url(host, port):
    if host in ("0.0.0.0", "::", ""):
        return f"http://127.0.0.1:{port}/"
    if ":" in host and not host.startswith("["):
        return f"http://[{host}]:{port}/"
    return f"http://{host}:{port}/"


def run_web(cwd, host="127.0.0.1", port=8765, prefetch=True,
            prefetch_files=40, open_browser=True, state_dir=None):
    """Start the local Web UI and block until Ctrl+C."""
    server, session = create_server(cwd, host=host, port=port, prefetch=prefetch,
                                    prefetch_files=prefetch_files,
                                    state_dir=state_dir)
    actual_port = server.server_address[1]
    url = _browser_url(host, actual_port) + f"?token={server.token}"
    print(f"devagent web UI {__version__}")
    print(f"  local:     {url}")
    print(f"  project:   {os.getcwd()}")
    print(f"  model:     {llm.MODEL} via {llm.BASE_URL}")
    print(f"  API key:   {'configured' if llm.API_KEY else 'not set - add it in the Web UI settings'}")
    print(f"  AGENTS.md: {'loaded' if session.snapshot()['project']['memory_loaded'] else 'not found'}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("  warning:   binding a non-loopback host exposes file-editing tools "
              "to your network; use --host 127.0.0.1 unless you mean it.")
    print("Press Ctrl+C to stop.", flush=True)

    if open_browser:
        def _open():
            try:
                webbrowser.open(url)
            except Exception:
                pass
        timer = threading.Timer(0.6, _open)
        timer.daemon = True
        timer.start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\ndevagent: web UI stopped.")
    finally:
        session.close()
        server.server_close()
    return 0
