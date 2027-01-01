# tools/shell.py — run_bash. Three rules: always a timeout, always cap the
# output, never let a failure crash the agent (stderr is DATA to the model).
import os
import signal
import subprocess

MAX_OUT = 30_000  # chars kept from combined output
STOP_EVENT = None  # set by the agent loop; stop button kills the tree


def _kill_tree(proc):
    """Kill the shell and its children so a timed-out command cannot leave a
    child holding the output pipes open (which would make us hang anyway)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True)
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()


def run_bash(command, reason="", timeout_s=120, background=False):
    if background:
        # Long-running server/watcher: start it, return its id at once.
        # Same permission gate as any run_bash call (see permissions.py).
        from .background import MANAGER
        return MANAGER.start(command, reason=reason)
    timeout_s = min(timeout_s or 120, 600)
    from .paths import project_root
    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                  stdin=subprocess.DEVNULL, cwd=project_root(),
                  text=True, encoding="utf-8", errors="replace")
    if os.name != "nt":
        kwargs["start_new_session"] = True  # own process group, so we can kill the tree
    proc = subprocess.Popen(command, shell=True, **kwargs)
    try:
        waited = 0.0
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                waited += 0.2
                if STOP_EVENT is not None and STOP_EVENT.is_set():
                    _kill_tree(proc)
                    proc.communicate()
                    return "<tool_error>قطع شد: command stopped by user</tool_error>"
                if waited >= timeout_s:
                    raise
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=2)  # reap the killed process, close pipes
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        return (f"<tool_error>timed out after {timeout_s}s. If this is a "
                f"server or watcher, rerun with background=true."
                f"</tool_error>")
    out = ((stdout or "") + (stderr or "")).strip()
    if len(out) > MAX_OUT:  # keep head AND tail: errors
        out = out[:MAX_OUT // 2] + "\n… [output trimmed] …\n" \
            + out[-MAX_OUT // 2:]  # usually live at the ends
    if not out:
        out = "(command completed with no output)"  # never send empty
    return f"exit code: {proc.returncode}\n{out}"
