# tools/background.py — long-running shell processes (dev servers, watchers).
#
# run_bash(background=true) starts a process and returns immediately with an
# id; background_list / background_output / background_stop inspect and stop
# it. Output is captured into a bounded in-memory tail (never unbounded),
# each process runs in its own process group so stopping kills the tree,
# and everything still running is killed when the app exits (atexit).
# Starting goes through the exact same permission gate as run_bash (the
# call IS a run_bash call); reading output is free; stopping asks by
# default because it can kill a server the user relies on.
import atexit
import codecs
import os
import re
import signal
import subprocess
import threading
import time

MAX_BUFFER_CHARS = 100_000   # tail kept per process, in memory
MAX_OUTPUT_CHARS = 30_000    # tail returned to the model / UI per read
MAX_RUNNING = 20
MAX_KEPT_EXITED = 20
START_SETTLE_S = 1.5         # wait for first output / instant crash, so a
                             # server that fails to bind (or is slow to
                             # start) is not reported as happily running
STOP_GRACE_S = 3.0           # SIGTERM, then SIGKILL the group


_SHELL_BUILTINS = {
    "cd", "export", "source", ".", "alias", "set", "umask", "exec",
    "eval", "test", "[", "[[", "true", "false", "echo", "printf", "pwd",
    "kill", "jobs", "fg", "bg", "wait", "trap", "readonly", "local",
    "declare", "typeset", "shift", "getopts", "read", "return", "exit",
    "break", "continue", "for", "while", "until", "if", "case", "function",
    "time", "command", "builtin", "let", "select", "coproc",
}
_SHELL_META = (";", "&&", "||", "|", "$(", "`", ">", "<", "\n", "&",
               "(", ")", "{", "}")


def _exec_wrapped(command):
    """POSIX: replace the shell with the command itself when it is a
    single simple command, so the tracked pid IS the server (accurate
    running/exit state, signals go straight to it) instead of a shell
    wrapper that can mask a dead or never-bound child. Compound
    commands, env assignments and builtins keep the shell."""
    if os.name == "nt" or any(m in command for m in _SHELL_META):
        return command
    first = command.split(None, 1)[0] if command.split() else ""
    if not first or first in _SHELL_BUILTINS:
        return command
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", first):
        return command  # VAR=value cmd: exec cannot take the assignment
    return "exec " + command


class _Entry:
    __slots__ = ("id", "command", "reason", "cwd", "proc", "started_at",
                 "ended_at", "buffer", "dropped_chars", "reader")

    def __init__(self, pid, command, reason, cwd, proc):
        self.id = pid
        self.command = command
        self.reason = reason
        self.cwd = cwd
        self.proc = proc
        self.started_at = time.time()
        self.ended_at = None
        self.buffer = ""
        self.dropped_chars = 0
        self.reader = None

    @property
    def running(self):
        return self.proc.poll() is None

    @property
    def exit_code(self):
        return self.proc.poll()


class BackgroundManager:
    """Registry of background processes for this app process.

    One shared instance (``MANAGER``) serves the CLI and the Web UI: a
    server started in a chat is the same server the panel shows, and ids
    stay stable across turns and chats.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}   # id -> _Entry, insertion ordered
        self._seq = 0

    # -- lifecycle ------------------------------------------------------
    def start(self, command, reason=""):
        command = str(command or "").strip()
        if not command:
            return "<tool_error>empty command</tool_error>"
        with self._lock:
            running = [e for e in self._entries.values() if e.running]
            if len(running) >= MAX_RUNNING:
                return (f"<tool_error>too many background processes "
                        f"({MAX_RUNNING} running); stop one first with "
                        f"background_stop</tool_error>")
            self._seq += 1
            pid = f"bg{self._seq}"
        # Unbuffered Python output: a dev server's "serving on ..." line
        # must reach the panel at once, not sit in a pipe buffer while
        # the user is told it is running. Explicit cwd + close_fds so
        # the child is fully detached from the turn that started it.
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        from .paths import project_root
        cwd = project_root()
        kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      stdin=subprocess.DEVNULL, cwd=cwd,
                      env=env, close_fds=True)
        if os.name != "nt":
            kwargs["start_new_session"] = True  # own group: kill the tree
        try:
            proc = subprocess.Popen(_exec_wrapped(command), shell=True,
                                    **kwargs)
        except Exception as e:
            return f"<tool_error>could not start: {e}</tool_error>"
        entry = _Entry(pid, command, str(reason or ""), cwd, proc)
        entry.reader = threading.Thread(target=self._drain, args=(entry,),
                                        daemon=True, name=f"bg-{pid}")
        with self._lock:
            self._entries[pid] = entry
            self._prune_locked()
        entry.reader.start()
        # Wait for the first output (a server's ready line proves it
        # bound its port) or an instant failure (bad command, port in
        # use), instead of declaring success after a fixed blink while
        # the child may not have bound anything yet.
        deadline = time.time() + START_SETTLE_S
        first_output_at = None
        while time.time() < deadline and entry.running:
            with self._lock:
                has_output = bool(entry.buffer)
            if has_output:
                if first_output_at is None:
                    first_output_at = time.time()
                elif time.time() - first_output_at >= 0.3:
                    # Output seen and still alive after a beat: it is
                    # really up (a crash right after printing would
                    # have exited inside this window).
                    break
            time.sleep(0.02)
        return self._describe(entry, with_output=True, started=True)

    def _drain(self, entry):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                chunk = entry.proc.stdout.read1(8192) \
                    if hasattr(entry.proc.stdout, "read1") \
                    else entry.proc.stdout.read(8192)
                if not chunk:
                    break
                self._append(entry, decoder.decode(chunk))
        except Exception:
            pass
        finally:
            self._append(entry, decoder.decode(b"", final=True))
            entry.proc.wait()
            if entry.ended_at is None:
                entry.ended_at = time.time()
            try:
                entry.proc.stdout.close()
            except Exception:
                pass

    def _append(self, entry, text):
        if not text:
            return
        with self._lock:
            entry.buffer += text
            overflow = len(entry.buffer) - MAX_BUFFER_CHARS
            if overflow > 0:
                entry.buffer = entry.buffer[overflow:]
                entry.dropped_chars += overflow

    def _prune_locked(self):
        exited = [e for e in self._entries.values() if not e.running]
        for entry in exited[:max(0, len(exited) - MAX_KEPT_EXITED)]:
            del self._entries[entry.id]

    # -- inspection -----------------------------------------------------
    def _get(self, process_id):
        with self._lock:
            return self._entries.get(str(process_id or "").strip())

    def entries(self):
        """Snapshot dicts for the Web UI / CLI (newest first)."""
        with self._lock:
            items = list(self._entries.values())
        return [self._snapshot(e) for e in reversed(items)]

    def _snapshot(self, entry):
        running = entry.running
        if not running and entry.ended_at is None:
            entry.ended_at = time.time()
        return {
            "id": entry.id,
            "command": entry.command,
            "reason": entry.reason,
            "cwd": entry.cwd,
            "running": running,
            "exit_code": entry.exit_code,
            "started_at": entry.started_at,
            "ended_at": entry.ended_at,
            "runtime_s": round((entry.ended_at or time.time())
                               - entry.started_at, 1),
        }

    def _tail(self, entry, max_lines=None):
        with self._lock:
            text = entry.buffer
            dropped = entry.dropped_chars
        if max_lines:
            lines = text.splitlines()
            if len(lines) > max_lines:
                text = "\n".join(lines[-max_lines:])
        if len(text) > MAX_OUTPUT_CHARS:
            text = text[-MAX_OUTPUT_CHARS:]
            dropped = dropped or 1
        return text.strip("\n"), dropped

    def _describe(self, entry, with_output=False, started=False,
                  max_lines=None):
        snap = self._snapshot(entry)
        if snap["running"]:
            status = f"running (pid {entry.proc.pid}, {snap['runtime_s']}s)"
        else:
            status = f"exited with code {snap['exit_code']}"
        head = (f"background process {entry.id}: {status}\n"
                f"command: {entry.command}")
        if started and snap["running"]:
            head += ("\nIt keeps running between turns. Check it with "
                     "background_output, list with background_list, stop "
                     "with background_stop.")
        if started and not snap["running"]:
            head += ("\nIt already exited — see the output below; fix the "
                     "command instead of polling.")
        if not with_output:
            return head
        tail, dropped = self._tail(entry, max_lines=max_lines)
        if dropped:
            head += "\n… [earlier output dropped; showing the tail] …"
        return head + "\n--- output ---\n" + (tail or "(no output yet)")

    def list_text(self):
        with self._lock:
            items = list(self._entries.values())
        if not items:
            return ("no background processes. Start one with "
                    "run_bash(background=true) for servers/watchers.")
        lines = []
        for entry in reversed(items):
            snap = self._snapshot(entry)
            state = ("running" if snap["running"]
                     else f"exited ({snap['exit_code']})")
            lines.append(f"{entry.id}  {state}  {snap['runtime_s']}s  "
                         f"{entry.command}")
        return "\n".join(lines)

    def output_text(self, process_id, tail_lines=None):
        entry = self._get(process_id)
        if entry is None:
            return (f"<tool_error>no background process "
                    f"'{process_id}' — see background_list</tool_error>")
        try:
            lines = int(tail_lines) if tail_lines else None
        except (TypeError, ValueError):
            lines = None
        if lines is not None:
            lines = max(1, min(lines, 2000))
        return self._describe(entry, with_output=True, max_lines=lines)

    def output_snapshot(self, process_id, tail_lines=200):
        """Dict for the Web UI, or None for an unknown id."""
        entry = self._get(process_id)
        if entry is None:
            return None
        tail, dropped = self._tail(entry, max_lines=tail_lines)
        return {**self._snapshot(entry), "output": tail,
                "output_truncated": bool(dropped)}

    # -- stopping -------------------------------------------------------
    def stop(self, process_id):
        entry = self._get(process_id)
        if entry is None:
            return (f"<tool_error>no background process "
                    f"'{process_id}' — see background_list</tool_error>")
        if not entry.running:
            return self._describe(entry, with_output=True) + \
                "\n(already exited; nothing to stop)"
        self._terminate(entry)
        return self._describe(entry, with_output=True) + "\n(stopped)"

    def _terminate(self, entry):
        proc = entry.proc
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True)
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
        try:
            proc.wait(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID",
                                str(proc.pid)], capture_output=True)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if entry.ended_at is None:
            entry.ended_at = time.time()
        if entry.reader is not None:
            entry.reader.join(timeout=1)

    def stop_in(self, root):
        """Stop processes started inside ``root`` (an isolated subagent
        tree about to be deleted); processes elsewhere keep running."""
        root = os.path.realpath(root)
        with self._lock:
            items = [e for e in self._entries.values() if e.running
                     and (os.path.realpath(e.cwd) == root
                          or os.path.realpath(e.cwd).startswith(
                              root + os.sep))]
        for entry in items:
            self._terminate(entry)
        return len(items)

    def stop_all(self):
        """Kill everything still running (app exit / session close)."""
        with self._lock:
            items = [e for e in self._entries.values() if e.running]
        for entry in items:
            self._terminate(entry)
        return len(items)


MANAGER = BackgroundManager()
atexit.register(MANAGER.stop_all)


# Tool entry points (names match the specs the model sees).
def background_list():
    return MANAGER.list_text()


def background_output(process_id, tail_lines=None):
    return MANAGER.output_text(process_id, tail_lines=tail_lines)


def background_stop(process_id):
    return MANAGER.stop(process_id)
