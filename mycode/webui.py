"""Local Web UI for mycode.

A deliberately dependency-free server: Python's stdlib HTTP server serves the
single-page app and bridges the synchronous agent loop to the browser with
Server-Sent Events (SSE). Tool permission prompts block the agent thread on a
threading.Event until the browser answers y / a / n, just like the terminal UI.

Run it with:  python main.py --web
"""

import copy
import json
import os
import queue
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import __version__, llm
from .agent import ALLOWLIST, clear_allowlist, run_agent
from .context.budget import COMPACT_AT, CONTEXT_WINDOW, context_breakdown
from .context.compact import compact
from .context.prefetch import project_snapshot
from .context.system import build_system_prompt

STATIC_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".html": "text/html; charset=utf-8",
}


class SessionBusy(RuntimeError):
    """Raised when a request arrives while the agent is running."""


class AgentSession:
    """One conversation shared by every browser tab connected to this server."""

    def __init__(self, cwd, prefetch=True, prefetch_files=40):
        self.cwd = os.path.abspath(cwd)
        self.prefetch = prefetch
        self.prefetch_files = prefetch_files
        self.lock = threading.RLock()
        self.subscribers = set()
        self.seq = 0
        self.timeline = []
        self.messages = []
        self.busy = False
        self.closed = False
        self.first_turn = True
        self.pending_permission = None
        self._pending = {}          # permission id -> {event, decision, item_id}
        self._tool_items = {}       # tool_call id -> timeline item id
        self._current_tool_item = None
        with self.lock:
            self._reset_locked()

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
        return {
            **b,
            "window": CONTEXT_WINDOW,
            "compact_at": COMPACT_AT,
        }

    def _emit_context_locked(self):
        ctx = self._context_locked()
        self._emit_locked({"type": "context", "context": ctx})
        return ctx

    def _snapshot_locked(self):
        return {
            "type": "snapshot",
            "version": __version__,
            "project": {
                "name": os.path.basename(self.cwd) or self.cwd,
                "cwd": self.cwd,
                "memory_loaded": "# Project instructions" in (
                    self.messages[0]["content"] if self.messages else ""),
                "prefetch": self.prefetch,
                "prefetch_files": self.prefetch_files,
            },
            "model": {"name": llm.MODEL, "base_url": llm.BASE_URL},
            "allowlist": sorted(ALLOWLIST),
            "busy": self.busy,
            "timeline": copy.deepcopy(self.timeline),
            "pending_permission": copy.deepcopy(self.pending_permission),
            "context": self._context_locked(),
        }

    def _find_item_locked(self, item_id):
        if item_id is None:
            return None
        for item in self.timeline:
            if item.get("id") == item_id:
                return item
        return None

    def _reset_locked(self):
        clear_allowlist()
        self.messages = [{"role": "system", "content": build_system_prompt()}]
        self.timeline = []
        self.first_turn = True
        self.pending_permission = None
        self._pending.clear()
        self._tool_items.clear()
        self._current_tool_item = None
        self.busy = False

    def _add_note_locked(self, content, tone="info"):
        item = {"id": self._new_id_locked(), "kind": "note",
                "content": content, "tone": tone}
        self.timeline.append(item)
        self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
        return item

    # ------------------------------------------------------------------
    # public read API
    # ------------------------------------------------------------------

    def snapshot(self):
        with self.lock:
            return self._snapshot_locked()

    def context_info(self):
        with self.lock:
            return self._context_locked()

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

    def start_turn(self, text):
        text = text.strip()
        if not text:
            raise ValueError("empty message")
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            self.busy = True
            content = text
            prefetched = False
            if self.first_turn and self.prefetch:
                content = (project_snapshot(self.cwd,
                                            max_files=max(self.prefetch_files, 0))
                           + "\n\n# User request\n" + text)
                prefetched = True
            self.first_turn = False
            self.messages.append({"role": "user", "content": content})
            item = {"id": self._new_id_locked(), "kind": "user",
                    "content": text, "prefetched": prefetched}
            self.timeline.append(item)
            self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
            self._emit_locked({"type": "turn_start",
                               "user_item_id": item["id"]})
        worker = threading.Thread(target=self._run_turn, name="mycode-turn",
                                  daemon=True)
        worker.start()

    def _run_turn(self):
        answer = None
        error = None
        try:
            answer = run_agent(self.messages, self.ask_user,
                               on_event=self._on_agent_event)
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
                stopped = text == "[stopped: hit the step limit]"
                item = {"id": self._new_id_locked(), "kind": "assistant",
                        "content": text,
                        "tone": "warn" if stopped else "normal"}
            self.timeline.append(item)
            self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
            self.busy = False
            self._current_tool_item = None
            ctx = self._emit_context_locked()
            event_type = "turn_error" if error is not None else "turn_done"
            payload = {"type": event_type, "context": ctx,
                       "allowlist": sorted(ALLOWLIST)}
            if error is not None:
                payload["message"] = error
            self._emit_locked(payload)

    def _on_agent_event(self, kind, data):
        with self.lock:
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
                }
                self.timeline.append(item)
                self._tool_items[call_id] = item["id"]
                self._current_tool_item = item["id"]
                self._emit_locked({"type": "item", "item": copy.deepcopy(item)})
            elif kind == "tool_result":
                call_id = data.get("call_id")
                item = self._find_item_locked(self._tool_items.get(call_id))
                if item is None:
                    return
                content = data.get("content")
                if not isinstance(content, str):
                    content = str(content)
                item["output"] = content
                if item["status"] in ("running", "waiting"):
                    if content.startswith("<tool_error>the user denied"):
                        item["status"] = "denied"
                    elif content.startswith("<tool_error>"):
                        item["status"] = "error"
                    else:
                        item["status"] = "done"
                self._tool_items.pop(call_id, None)
                self._emit_locked({
                    "type": "item_update",
                    "id": item["id"],
                    "patch": {"status": item["status"], "output": content,
                              "permission_id": None},
                })
                self._emit_locked({"type": "allowlist",
                                   "allowlist": sorted(ALLOWLIST)})
            elif kind == "compacted":
                before = data.get("before", 0)
                after = data.get("after", 0)
                self._add_note_locked(
                    f"تاریخچه به‌طور خودکار فشرده شد: {before:,} → {after:,} توکن",
                    tone="info")

    # ------------------------------------------------------------------
    # permissions (blocking, answered by POST /api/permission)
    # ------------------------------------------------------------------

    def ask_user(self, tool, args, why):
        perm_id = "p" + uuid.uuid4().hex[:10]
        event = threading.Event()
        with self.lock:
            if self.closed:
                return "no"
            item_id = self._current_tool_item
            permission = {"id": perm_id, "tool": tool, "args": args,
                          "why": why, "item_id": item_id}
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
        event.wait()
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

    def compact_now(self):
        with self.lock:
            if self.closed:
                raise SessionBusy("سرور در حال بسته‌شدن است.")
            if self.busy:
                raise SessionBusy("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.")
            self.busy = True
            before = context_breakdown(self.messages)["total"]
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
                    after = context_breakdown(self.messages)["total"]
                    self._add_note_locked(
                        f"تاریخچه فشرده شد: {before:,} → {after:,} توکن "
                        "(سیستم‌پرامپت + خلاصه + پیام‌های اخیر حفظ شد).",
                        tone="good")
                    compacted = True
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
            self._emit_locked(self._snapshot_locked())

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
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

    def _send_file(self, path):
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
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' "
                "'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                "form-action 'self'")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_error_json(self, code, error, message):
        self._send_json(code, {"error": error, "message": message})

    def _read_json(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ValueError("Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length < 0 or length > 1_000_000:
            raise ValueError("request body too large")
        raw = self.rfile.read(length) if length else b"{}"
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

    # -- GET -----------------------------------------------------------

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        session = self.server.session

        if path in ("/", "/index.html"):
            asset = _safe_file(STATIC_ROOT, "index.html")
            if asset is None:
                self._send_error_json(500, "missing_ui", "index.html is missing")
            else:
                self._send_file(asset)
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
        if not self._origin_ok():
            self.close_connection = True
            self._send_error_json(403, "bad_origin", "Origin is not allowed")
            return
        try:
            data = self._read_json()
        except ValueError as e:
            self.close_connection = True
            self._send_error_json(400, "bad_request", str(e))
            return

        if path == "/api/chat":
            text = data.get("text")
            if not isinstance(text, str) or not text.strip():
                self._send_error_json(400, "empty_message",
                                      "متن پیام خالی است.")
                return
            try:
                session.start_turn(text)
            except SessionBusy as e:
                self._send_error_json(409, "busy", str(e))
            except ValueError as e:
                self._send_error_json(400, "empty_message", str(e))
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

        self._send_json(404, {"error": "not_found"})


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port, which
    # would make a port conflict fail silently (and split browser traffic
    # between two servers). Only enable address reuse on POSIX.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, session):
        self.session = session
        super().__init__(address, WebHandler)


def create_server(cwd, host="127.0.0.1", port=8765, prefetch=True,
                  prefetch_files=40):
    """Create (but do not start) a WebServer + AgentSession for `cwd`."""
    os.chdir(cwd)
    session = AgentSession(os.getcwd(), prefetch=prefetch,
                           prefetch_files=prefetch_files)
    try:
        server = WebServer((host, port), session)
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
            prefetch_files=40, open_browser=True):
    """Start the local Web UI and block until Ctrl+C."""
    server, session = create_server(cwd, host=host, port=port, prefetch=prefetch,
                                    prefetch_files=prefetch_files)
    actual_port = server.server_address[1]
    url = _browser_url(host, actual_port)
    print(f"mycode web UI {__version__}")
    print(f"  local:     {url}")
    print(f"  project:   {os.getcwd()}")
    print(f"  model:     {llm.MODEL} via {llm.BASE_URL}")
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
        print("\nmycode: web UI stopped.")
    finally:
        session.close()
        server.server_close()
    return 0
