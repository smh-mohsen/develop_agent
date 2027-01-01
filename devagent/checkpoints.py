"""Per-turn file checkpoints and rollback.

Before the first mutating ``write_file``/``edit_file`` of a turn touches a
file, its current content (or the fact that it does not exist yet) is
snapshotted; later files in the same turn are added before their first
mutation.  One checkpoint per turn, stored as JSON under the state
directory, keyed by project and session/chat::

    <state_dir>/projects/<project>/checkpoints/<session>/<id>.json

At turn end the after-content of each file is snapshotted too (same
caps), so the change view diffs before -> after of that same turn only
and later turns never leak into an earlier entry.  Entries recorded
before after-snapshots existed have no after side; their diff falls
back to before -> current and is flagged ``legacy``.

Rollback restores modified files to the snapshotted bytes and deletes
files the turn created.  Changes made through the shell (``run_bash``) are
NOT snapshotted -- only the file tools are.  At most ``MAX_CHECKPOINTS``
checkpoints are kept per session; a file larger than ``MAX_FILE_BYTES`` is
noted as skipped instead of copied.  Binary files are stored as-is
(base64), so they roll back byte for byte.
"""

import base64
import difflib
import hashlib
import json
import os
import re
import threading
import time
import uuid

from . import webstore
from .tools.paths import is_inside, resolve

MAX_CHECKPOINTS = 20
MAX_FILE_BYTES = 1_000_000  # 1 MB per snapshotted file


def _safe_session_id(session_id):
    text = str(session_id or "default")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", text):
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return f"session-{digest}"


class CheckpointStore:
    """All checkpoints of one session in one project."""

    def __init__(self, state_dir, project_dir, session_id):
        self.state_dir = state_dir
        self.project_dir = os.path.realpath(project_dir)
        self.session_id = _safe_session_id(session_id)
        self.directory = os.path.join(
            state_dir, "projects", webstore.project_key(self.project_dir),
            "checkpoints", self.session_id)

    # -- storage -------------------------------------------------------

    def _path(self, checkpoint_id):
        return os.path.join(self.directory, f"{checkpoint_id}.json")

    def _write(self, checkpoint):
        os.makedirs(self.directory, exist_ok=True)
        if os.name != "nt":
            # Snapshots may copy sensitive files; keep the store private.
            for path in (os.path.dirname(os.path.dirname(self.directory)),
                         os.path.dirname(self.directory), self.directory):
                try:
                    os.chmod(path, 0o700)
                except OSError:
                    pass
        webstore._write_json(self._path(checkpoint["id"]), checkpoint)

    def _read_all(self):
        try:
            names = os.listdir(self.directory)
        except OSError:
            return []
        checkpoints = []
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(self.directory, name),
                          encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError, UnicodeDecodeError):
                continue
            if isinstance(data, dict) and data.get("id"):
                checkpoints.append(data)
        checkpoints.sort(key=lambda c: (c.get("created_at", 0), c["id"]),
                         reverse=True)  # newest first
        return checkpoints

    def prune(self, keep=MAX_CHECKPOINTS):
        """Drop all but the newest ``keep`` checkpoints of this session."""
        for old in self._read_all()[keep:]:
            try:
                os.unlink(self._path(old["id"]))
            except OSError:
                pass

    # -- reading -------------------------------------------------------

    def _display_path(self, absolute):
        if is_inside(absolute, self.project_dir):
            rel = os.path.relpath(absolute, self.project_dir)
            return rel.replace(os.sep, "/")
        return absolute

    def summary(self, checkpoint):
        files = []
        for entry in checkpoint.get("files") or []:
            files.append({
                "path": self._display_path(entry.get("path", "")),
                "existed": bool(entry.get("existed")),
                "skipped": entry.get("skipped"),
                "size": entry.get("size"),
                "binary": bool(entry.get("binary")),
            })
        return {
            "id": checkpoint["id"],
            "created_at": checkpoint.get("created_at", 0),
            "label": checkpoint.get("label", ""),
            "files": files,
            "file_count": len(files),
            "skipped_count": sum(1 for f in files if f["skipped"]),
            "rolled_back_at": checkpoint.get("rolled_back_at"),
            "rollback_count": int(checkpoint.get("rollback_count") or 0),
        }

    def list(self):
        """Checkpoint summaries, newest first (no file contents)."""
        return [self.summary(c) for c in self._read_all()]

    def get(self, selector=None):
        """Resolve a selector: None/''/1 -> newest, integer n -> n-th newest
        (1-based, as listed), otherwise an id or unique id prefix."""
        checkpoints = self._read_all()
        if not checkpoints:
            return None
        if selector is None or selector == "":
            return checkpoints[0]
        if isinstance(selector, bool):
            return None
        if isinstance(selector, int) or str(selector).isdigit():
            index = int(selector)
            if 1 <= index <= len(checkpoints):
                return checkpoints[index - 1]
            return None
        text = str(selector)
        exact = [c for c in checkpoints if c["id"] == text]
        if exact:
            return exact[0]
        prefixed = [c for c in checkpoints if c["id"].startswith(text)]
        return prefixed[0] if len(prefixed) == 1 else None

    def changes(self, selector=None):
        """Full change list for one checkpoint: per-file status and a
        diff of the before content vs. the after content of that same
        turn. Legacy entries (no after snapshot) diff before -> current
        and are flagged so the UI can warn later changes may be mixed
        in. Diff header lines (---/+++/@@) are stripped; only colored
        +/-/context lines are returned."""
        checkpoint = self.get(selector)
        if checkpoint is None:
            return None
        legacy = any("after_existed" not in e
                     for e in checkpoint.get("files") or []
                     if not e.get("skipped"))
        files = []
        for entry in checkpoint.get("files") or []:
            absolute = entry.get("path", "")
            display = self._display_path(absolute)
            item = {"path": display, "existed": bool(entry.get("existed")),
                    "skipped": entry.get("skipped"),
                    "binary": bool(entry.get("binary")),
                    "status": None, "diff": None, "diff_truncated": False,
                    "diff_note": None}
            if entry.get("skipped"):
                item["status"] = "skipped"
                files.append(item)
                continue
            before = (base64.b64decode(entry.get("content_b64") or "")
                      if entry.get("existed") else None)
            if "after_existed" in entry:
                after = (base64.b64decode(entry.get("after_content_b64") or "")
                         if entry.get("after_existed") else None)
                if entry.get("after_skipped"):
                    item["diff_note"] = entry["after_skipped"]
                    after = None
                    item["status"] = "modified"
                    files.append(item)
                    continue
                gone_status = "deleted"
            else:  # legacy: no after snapshot, fall back to current
                after = None
                if os.path.isfile(absolute):
                    try:
                        with open(absolute, "rb") as f:
                            after = f.read(2_000_000)
                    except OSError:
                        after = None
                gone_status = "deleted_now"
            if before is None:
                item["status"] = "created" if after is not None else "unchanged"
            elif after is None:
                item["status"] = gone_status
            elif after == before:
                item["status"] = "unchanged"
            else:
                item["status"] = "modified"
            binary = (item["binary"] or bool(entry.get("after_binary"))
                      or (after is not None and b"\x00" in after))
            item["binary"] = bool(binary)
            if not binary and item["status"] in (
                    "created", "modified", "deleted", "deleted_now"):
                before_lines = (before or b"").decode(
                    "utf-8", "replace").splitlines(keepends=True)
                after_lines = (after or b"").decode(
                    "utf-8", "replace").splitlines(keepends=True)
                raw = difflib.unified_diff(before_lines, after_lines,
                                           fromfile="before", tofile="after")
                lines = [ln for ln in raw
                         if not ln.startswith(("--- ", "+++ ", "@@ "))]
                diff = "".join(lines)
                if len(diff) > 20000:
                    diff = diff[:20000]
                    item["diff_truncated"] = True
                item["diff"] = diff
            files.append(item)
        return {"id": checkpoint["id"],
                "created_at": checkpoint.get("created_at", 0),
                "label": checkpoint.get("label", ""),
                "legacy": legacy, "files": files}

    # -- rollback --------------------------------------------------------

    def rollback(self, selector=None):
        """Restore one checkpoint. Returns a report dict, or None when the
        selector matches no checkpoint."""
        checkpoint = self.get(selector)
        if checkpoint is None:
            return None
        report = {"checkpoint_id": checkpoint["id"],
                  "label": checkpoint.get("label", ""),
                  "restored": [], "deleted": [], "unchanged": [],
                  "skipped": [], "errors": []}
        try:
            from .tools.fs import READ_STATE
        except Exception:  # pragma: no cover - fs is always importable
            READ_STATE = {}
        for entry in checkpoint.get("files") or []:
            absolute = entry.get("path", "")
            display = self._display_path(absolute)
            if entry.get("skipped"):
                report["skipped"].append(
                    {"path": display, "reason": entry["skipped"]})
                continue
            try:
                if entry.get("existed"):
                    content = base64.b64decode(entry.get("content_b64") or "")
                    current = None
                    if os.path.isfile(absolute):
                        with open(absolute, "rb") as f:
                            current = f.read()
                    if current == content:
                        report["unchanged"].append(display)
                    else:
                        parent = os.path.dirname(absolute)
                        if parent:
                            os.makedirs(parent, exist_ok=True)
                        with open(absolute, "wb") as f:
                            f.write(content)
                        report["restored"].append(display)
                else:
                    if os.path.isfile(absolute) or os.path.islink(absolute):
                        os.unlink(absolute)
                        report["deleted"].append(display)
                    elif os.path.exists(absolute):
                        report["errors"].append(
                            {"path": display,
                             "error": "مسیر حالا یک پوشه است و حذف نشد."})
                    else:
                        report["unchanged"].append(display)
            except OSError as e:
                report["errors"].append({"path": display, "error": str(e)})
            # Force a fresh read before the next edit of a rolled-back file.
            READ_STATE.pop(absolute, None)
            READ_STATE.pop(display, None)
        if not report["errors"]:
            # Persist the rolled-back state on the record itself so the
            # panel still shows it after reload. Rolling back again is
            # allowed and just updates the time and count.
            checkpoint["rolled_back_at"] = time.time()
            checkpoint["rollback_count"] = int(
                checkpoint.get("rollback_count") or 0) + 1
            try:
                self._write(checkpoint)
            except OSError:
                pass
            report["rolled_back_at"] = checkpoint["rolled_back_at"]
            report["rollback_count"] = checkpoint["rollback_count"]
        return report


class CheckpointManager:
    """Collects one turn's snapshot; created fresh for every turn."""

    def __init__(self, store, label=""):
        self.store = store
        self.label = str(label or "").strip()[:8000]
        self.checkpoint = None  # created lazily on the first mutation
        self._seen = set()
        self._lock = threading.Lock()  # parallel subagents share this

    @property
    def checkpoint_id(self):
        return self.checkpoint["id"] if self.checkpoint else None

    def snapshot_before(self, path):
        """Snapshot ``path`` before its first mutation this turn.

        Returns True only when this call created the checkpoint (so the
        caller can announce it once).  Snapshot failures are recorded as
        skipped entries; they never block the edit itself.
        """
        if not path:
            return False
        with self._lock:
            return self._snapshot_before_locked(path)

    def _snapshot_before_locked(self, path):
        absolute = resolve(path)
        if absolute in self._seen:
            return False
        self._seen.add(absolute)
        created = False
        if self.checkpoint is None:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            self.checkpoint = {
                "id": f"{stamp}-{uuid.uuid4().hex[:8]}",
                "created_at": time.time(),
                "session_id": self.store.session_id,
                "project_dir": self.store.project_dir,
                "label": self.label,
                "files": [],
            }
            created = True
        entry = {"path": absolute, "existed": os.path.isfile(absolute),
                 "skipped": None, "size": None, "binary": False,
                 "content_b64": None}
        if os.path.isdir(absolute):
            entry["existed"] = True
            entry["skipped"] = "پوشه است و نسخهٔ پشتیبان گرفته نشد."
        elif entry["existed"]:
            try:
                size = os.path.getsize(absolute)
                entry["size"] = size
                if size > MAX_FILE_BYTES:
                    entry["skipped"] = (
                        f"حجم فایل ({size:,} بایت) بیش از سقف "
                        f"{MAX_FILE_BYTES:,} بایت است و نسخهٔ پشتیبان "
                        "گرفته نشد.")
                else:
                    with open(absolute, "rb") as f:
                        content = f.read()
                    entry["binary"] = b"\x00" in content
                    entry["content_b64"] = base64.b64encode(
                        content).decode("ascii")
            except OSError as e:
                entry["skipped"] = f"خواندن فایل برای پشتیبان ممکن نشد: {e}"
        self.checkpoint["files"].append(entry)
        try:
            self.store._write(self.checkpoint)
            if created:
                self.store.prune()
        except OSError:
            pass  # a failed snapshot must not break the turn
        return created

    def summary(self):
        if self.checkpoint is None:
            return None
        return self.store.summary(self.checkpoint)

    def finalize(self):
        """Snapshot each file's after-content at turn end (same caps),
        so the change view shows this turn's diff only. Idempotent;
        failures are recorded per file and never raise."""
        if self.checkpoint is None:
            return
        for entry in self.checkpoint.get("files") or []:
            if entry.get("skipped") or "after_existed" in entry:
                continue
            absolute = entry.get("path", "")
            entry["after_existed"] = os.path.isfile(absolute)
            entry["after_size"] = None
            entry["after_binary"] = False
            entry["after_content_b64"] = None
            entry["after_skipped"] = None
            if os.path.isdir(absolute):
                entry["after_existed"] = True
                entry["after_skipped"] = "مسیر در پایان نوبت پوشه است."
            elif entry["after_existed"]:
                try:
                    size = os.path.getsize(absolute)
                    entry["after_size"] = size
                    if size > MAX_FILE_BYTES:
                        entry["after_skipped"] = (
                            f"حجم فایل در پایان نوبت ({size:,} بایت) بیش "
                            f"از سقف {MAX_FILE_BYTES:,} بایت است و "
                            "پیش‌نمایش تغییرات ندارد.")
                    else:
                        with open(absolute, "rb") as f:
                            content = f.read()
                        entry["after_binary"] = b"\x00" in content
                        entry["after_content_b64"] = base64.b64encode(
                            content).decode("ascii")
                except OSError as e:
                    entry["after_skipped"] = (
                        f"خواندن فایل در پایان نوبت ممکن نشد: {e}")
        try:
            self.store._write(self.checkpoint)
        except OSError:
            pass
