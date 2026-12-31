"""Project-level permission rules and hooks: ``.devagent/settings.json``.

One human-readable JSON file in the project root, shared by the CLI and the
Web UI (which edits it from its settings page, so hand-editing is optional):

.. code-block:: json

    {
      "permissions": {
        "rules": [
          {"effect": "allow", "pattern": "Bash(npm test:*)"},
          {"effect": "ask",   "pattern": "Edit(src/**)"},
          {"effect": "deny",  "pattern": "Read(.env)"}
        ]
      },
      "hooks": {
        "pre_tool": [
          {"matcher": "run_bash", "command": "python check.py",
           "timeout_s": 10}
        ],
        "post_tool": []
      }
    }

Rule patterns are ``Tool(argument-pattern)`` (or a bare ``Tool`` for every
call of that tool).  Tool names may be the display name (``Bash``, ``Edit``,
``Write``, ``Read``, ``Glob``, ``Grep``) or the internal name (``run_bash``,
``edit_file``, ...).  For ``Bash`` the argument pattern matches the command:
exact text, a ``prefix:*`` prefix, or a ``*`` glob.  For file tools it is a
path glob (``**`` crosses folders, ``*`` does not; a pattern without ``/``
matches the file name in any folder).  Precedence and the hard protections
that rules can never override live in ``tools/permissions.py``.

Hooks run a shell command in the project directory before/after a tool
call.  The hook receives a JSON context on stdin and an environment scrubbed
of API keys and other secrets.  A ``pre_tool`` hook that exits nonzero
blocks the tool; ``post_tool`` output is appended to the tool result the
model sees.
"""

import fnmatch
import json
import os
import re
import signal
import subprocess
import tempfile

SETTINGS_DIR = ".devagent"
SETTINGS_FILE = "settings.json"
EFFECTS = ("allow", "ask", "deny")
HOOK_EVENTS = ("pre_tool", "post_tool")
MAX_RULES = 200
MAX_HOOKS_PER_EVENT = 50
MAX_PATTERN_CHARS = 300
MAX_COMMAND_CHARS = 2000
MAX_MATCHER_CHARS = 200
DEFAULT_HOOK_TIMEOUT_S = 10
MAX_HOOK_TIMEOUT_S = 120
MAX_HOOK_OUTPUT_CHARS = 4000

# Display name (and lowercase aliases) -> internal tool name.
TOOL_ALIASES = {
    "bash": "run_bash", "run_bash": "run_bash",
    "edit": "edit_file", "edit_file": "edit_file",
    "write": "write_file", "write_file": "write_file",
    "read": "read_file", "read_file": "read_file",
    "glob": "glob_files", "glob_files": "glob_files",
    "grep": "grep_search", "grep_search": "grep_search",
}
DISPLAY_NAMES = {
    "run_bash": "Bash", "edit_file": "Edit", "write_file": "Write",
    "read_file": "Read", "glob_files": "Glob", "grep_search": "Grep",
}
FILE_TOOLS = {"read_file", "write_file", "edit_file"}

_SECRET_ENV_MARKERS = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD",
                       "CREDENTIAL", "PRIVATE", "AUTH", "SESSION_COOKIE")
_SECRET_ENV_PREFIXES = ("DEVAGENT_", "OPENAI_")


class ProjectSettingsError(ValueError):
    """The project settings file exists but cannot be used as-is."""


def empty_settings():
    return {"permissions": {"rules": []},
            "hooks": {"pre_tool": [], "post_tool": []}}


def settings_path(project_dir):
    return os.path.join(project_dir, SETTINGS_DIR, SETTINGS_FILE)


# ----------------------------------------------------------------------
# Rule patterns
# ----------------------------------------------------------------------

def parse_rule_pattern(pattern):
    """``Bash(npm test:*)`` -> ``("run_bash", "npm test:*")``.

    A bare ``Bash`` gives ``("run_bash", None)`` (matches every call).
    Raises ValueError for an unknown tool or malformed pattern.
    """
    if not isinstance(pattern, str):
        raise ValueError("الگوی قانون باید متن باشد.")
    text = pattern.strip()
    if not text:
        raise ValueError("الگوی قانون نمی‌تواند خالی باشد.")
    if len(text) > MAX_PATTERN_CHARS:
        raise ValueError("الگوی قانون خیلی طولانی است.")
    match = re.fullmatch(r"([A-Za-z_]+)(?:\((.*)\))?", text, re.DOTALL)
    if not match:
        raise ValueError(f"الگوی قانون معتبر نیست: {pattern}")
    tool = TOOL_ALIASES.get(match.group(1).lower())
    if tool is None:
        raise ValueError(
            f"ابزار ناشناخته در قانون: {match.group(1)} "
            "(Bash, Edit, Write, Read, Glob, Grep)")
    inner = match.group(2)
    if inner is not None:
        inner = inner.strip()
        if not inner:
            raise ValueError(f"الگوی داخل پرانتز خالی است: {pattern}")
    return tool, inner


def _glob_regex(pattern):
    """Path glob -> regex. ``**`` crosses folders, ``*``/``?`` do not."""
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _path_candidates(path, project_dir):
    """Spellings of a file-tool path a rule may match against: as given,
    project-relative (when inside), and the bare file name."""
    given = str(path or "").replace("\\", "/")
    candidates = []
    if given:
        candidates.append(given[2:] if given.startswith("./") else given)
    try:
        from .tools.paths import is_inside, resolve
        resolved = resolve(path) if path else ""
        if resolved and is_inside(resolved, os.path.realpath(project_dir)):
            rel = os.path.relpath(resolved, os.path.realpath(project_dir))
            candidates.append(rel.replace(os.sep, "/"))
    except Exception:
        pass
    name = given.rstrip("/").rsplit("/", 1)[-1]
    if name:
        candidates.append(name)
    return candidates


def _path_pattern_matches(pattern, path, project_dir):
    pat = pattern.replace("\\", "/")
    if pat.startswith("./"):
        pat = pat[2:]
    regex = _glob_regex(pat)
    candidates = _path_candidates(path, project_dir)
    if "/" not in pat:
        # A bare name (e.g. Read(.env)) matches that file name anywhere.
        return any(regex.match(c.rsplit("/", 1)[-1]) for c in candidates)
    return any(regex.match(c) for c in candidates)


def _command_pattern_matches(pattern, command):
    cmd = " ".join(str(command or "").split())
    pat = " ".join(str(pattern or "").split())
    if pat.endswith(":*"):
        prefix = pat[:-2].rstrip()
        return cmd == prefix or cmd.startswith(prefix + " ")
    if "*" in pat or "?" in pat:
        return fnmatch.fnmatchcase(cmd, pat)
    return cmd == pat


def rule_matches(rule, tool, args, project_dir="."):
    """True when one rule (dict with effect/pattern) matches a tool call."""
    try:
        rule_tool, inner = parse_rule_pattern(rule.get("pattern", ""))
    except (ValueError, AttributeError):
        return False
    if rule_tool != tool:
        return False
    if inner is None:
        return True
    args = args if isinstance(args, dict) else {}
    if tool == "run_bash":
        return _command_pattern_matches(inner, args.get("command", ""))
    if tool in FILE_TOOLS:
        return _path_pattern_matches(inner, args.get("path", ""), project_dir)
    # glob_files / grep_search: match against the search pattern argument.
    return fnmatch.fnmatchcase(str(args.get("pattern", "")), inner)


def matching_rules(rules, tool, args, project_dir="."):
    return [r for r in (rules or [])
            if isinstance(r, dict) and rule_matches(r, tool, args, project_dir)]


# ----------------------------------------------------------------------
# Validation / load / save
# ----------------------------------------------------------------------

def _validate_rule(raw, index):
    if not isinstance(raw, dict):
        raise ValueError(f"قانون شمارهٔ {index + 1} باید یک شیء باشد.")
    unknown = set(raw) - {"effect", "pattern"}
    if unknown:
        raise ValueError(
            f"قانون شمارهٔ {index + 1} کلید ناشناخته دارد: "
            + ", ".join(sorted(unknown)))
    effect = raw.get("effect")
    if effect not in EFFECTS:
        raise ValueError(
            f"اثر قانون شمارهٔ {index + 1} باید allow یا ask یا deny باشد.")
    pattern = raw.get("pattern")
    parse_rule_pattern(pattern)  # raises ValueError with a Persian message
    return {"effect": effect, "pattern": pattern.strip()}


def _validate_hook(raw, event, index):
    if not isinstance(raw, dict):
        raise ValueError(f"قلاب {event} شمارهٔ {index + 1} باید یک شیء باشد.")
    unknown = set(raw) - {"matcher", "command", "timeout_s"}
    if unknown:
        raise ValueError(
            f"قلاب {event} شمارهٔ {index + 1} کلید ناشناخته دارد: "
            + ", ".join(sorted(unknown)))
    matcher = raw.get("matcher", "")
    if matcher is None:
        matcher = ""
    if not isinstance(matcher, str) or len(matcher) > MAX_MATCHER_CHARS:
        raise ValueError(f"تطبیق‌دهندهٔ قلاب {event} شمارهٔ {index + 1} معتبر نیست.")
    matcher = matcher.strip()
    for part in matcher.split("|"):
        if matcher and not part.strip():
            raise ValueError(
                f"تطبیق‌دهندهٔ قلاب {event} شمارهٔ {index + 1} معتبر نیست.")
    command = raw.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ValueError(f"دستور قلاب {event} شمارهٔ {index + 1} نمی‌تواند خالی باشد.")
    if len(command) > MAX_COMMAND_CHARS:
        raise ValueError(f"دستور قلاب {event} شمارهٔ {index + 1} خیلی طولانی است.")
    timeout = raw.get("timeout_s", DEFAULT_HOOK_TIMEOUT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
            or int(timeout) != timeout \
            or not (1 <= int(timeout) <= MAX_HOOK_TIMEOUT_S):
        raise ValueError(
            f"مهلت قلاب {event} شمارهٔ {index + 1} باید عددی بین ۱ تا "
            f"{MAX_HOOK_TIMEOUT_S} ثانیه باشد.")
    return {"matcher": matcher, "command": command.strip(),
            "timeout_s": int(timeout)}


def validate_settings(data):
    """Normalise a settings dict or raise ValueError (Persian message).

    Accepts the canonical shape plus two shorthands on load (``rules`` at the
    top level); saving always writes the canonical shape.
    """
    if data is None:
        return empty_settings()
    if not isinstance(data, dict):
        raise ValueError("تنظیمات پروژه باید یک شیء JSON باشد.")
    unknown = set(data) - {"permissions", "hooks", "rules"}
    if unknown:
        raise ValueError("کلید ناشناخته در تنظیمات پروژه: "
                         + ", ".join(sorted(unknown)))
    permissions = data.get("permissions") or {}
    if not isinstance(permissions, dict):
        raise ValueError("بخش permissions باید یک شیء باشد.")
    unknown = set(permissions) - {"rules"}
    if unknown:
        raise ValueError("کلید ناشناخته در permissions: "
                         + ", ".join(sorted(unknown)))
    raw_rules = permissions.get("rules", data.get("rules", []))
    if raw_rules is None:
        raw_rules = []
    if not isinstance(raw_rules, list) or len(raw_rules) > MAX_RULES:
        raise ValueError(f"فهرست قوانین باید حداکثر {MAX_RULES} قانون داشته باشد.")
    rules = [_validate_rule(r, i) for i, r in enumerate(raw_rules)]

    hooks_in = data.get("hooks") or {}
    if not isinstance(hooks_in, dict):
        raise ValueError("بخش hooks باید یک شیء باشد.")
    unknown = set(hooks_in) - set(HOOK_EVENTS)
    if unknown:
        raise ValueError("کلید ناشناخته در hooks: " + ", ".join(sorted(unknown)))
    hooks = {}
    for event in HOOK_EVENTS:
        raw_hooks = hooks_in.get(event) or []
        if not isinstance(raw_hooks, list) \
                or len(raw_hooks) > MAX_HOOKS_PER_EVENT:
            raise ValueError(
                f"فهرست قلاب‌های {event} باید حداکثر "
                f"{MAX_HOOKS_PER_EVENT} قلاب داشته باشد.")
        hooks[event] = [_validate_hook(h, event, i)
                        for i, h in enumerate(raw_hooks)]
    return {"permissions": {"rules": rules}, "hooks": hooks}


def load_settings(project_dir):
    """Read ``.devagent/settings.json``; missing file -> empty settings.

    Raises ProjectSettingsError when the file exists but is invalid, so the
    caller can fail safe (ask) instead of silently ignoring a deny rule.
    """
    path = settings_path(project_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return empty_settings()
    except OSError as e:
        raise ProjectSettingsError(f"خواندن {path} ممکن نشد: {e}")
    if not text.strip():
        return empty_settings()
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ProjectSettingsError(f"فایل تنظیمات پروژه JSON معتبر نیست: {e}")
    try:
        return validate_settings(data)
    except ValueError as e:
        raise ProjectSettingsError(str(e))


def save_settings(project_dir, data):
    """Validate and atomically write the settings file. Returns the clean
    settings dict that was written."""
    clean = validate_settings(data)
    directory = os.path.join(project_dir, SETTINGS_DIR)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, SETTINGS_FILE)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return clean


def rules_of(settings):
    if not isinstance(settings, dict):
        return []
    return (settings.get("permissions") or {}).get("rules") or []


def hooks_of(settings, event):
    if not isinstance(settings, dict):
        return []
    return (settings.get("hooks") or {}).get(event) or []


# ----------------------------------------------------------------------
# Hook execution
# ----------------------------------------------------------------------

def scrubbed_env(extra=None):
    """os.environ minus API keys / secrets, for hook subprocesses."""
    env = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper.startswith(_SECRET_ENV_PREFIXES):
            continue
        if any(marker in upper for marker in _SECRET_ENV_MARKERS):
            continue
        env[key] = value
    if extra:
        env.update(extra)
    return env


def hook_matches(matcher, tool):
    """Matcher is a tool-name glob (``run_bash``, ``Bash``, ``write_*``,
    ``*``), optionally ``|``-separated alternatives. Empty matches all."""
    matcher = (matcher or "").strip()
    if not matcher:
        return True
    names = {tool.lower(), DISPLAY_NAMES.get(tool, tool).lower()}
    for part in matcher.split("|"):
        part = part.strip().lower()
        if part and any(fnmatch.fnmatchcase(name, part) for name in names):
            return True
    return False


def _run_one_hook(hook, event, tool, args, project_dir, result=None):
    """-> (returncode or None on timeout/error, combined output)."""
    context = {
        "event": event,
        "tool": tool,
        "tool_name": DISPLAY_NAMES.get(tool, tool),
        "args": args if isinstance(args, dict) else {},
        "cwd": os.path.abspath(project_dir),
        "project_dir": os.path.abspath(project_dir),
    }
    if result is not None:
        context["result"] = result
    env = scrubbed_env({
        "DEVAGENT_HOOK_EVENT": event,
        "DEVAGENT_TOOL_NAME": tool,
    })
    kwargs = dict(shell=True, cwd=project_dir, stdin=subprocess.PIPE,
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                  encoding="utf-8", errors="replace", env=env)
    if os.name != "nt":
        kwargs["start_new_session"] = True  # own group, killable as a tree
    try:
        proc = subprocess.Popen(hook["command"], **kwargs)
    except OSError as e:
        return None, f"{type(e).__name__}: {e}"
    try:
        stdout, stderr = proc.communicate(
            input=json.dumps(context, ensure_ascii=False),
            timeout=hook.get("timeout_s", DEFAULT_HOOK_TIMEOUT_S))
    except subprocess.TimeoutExpired:
        # Kill the whole tree so a hook child cannot linger past its timeout.
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True)
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
        try:
            stdout, stderr = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
        return None, ((stdout or "") + (stderr or "")).strip()[
            :MAX_HOOK_OUTPUT_CHARS]
    out = ((stdout or "") + (stderr or "")).strip()
    return proc.returncode, out[:MAX_HOOK_OUTPUT_CHARS]


def run_pre_hooks(settings, tool, args, project_dir):
    """Run matching pre_tool hooks. Returns a block reason string when a
    hook exits nonzero (or times out), else None."""
    for hook in hooks_of(settings, "pre_tool"):
        if not hook_matches(hook.get("matcher", ""), tool):
            continue
        code, out = _run_one_hook(hook, "pre_tool", tool, args, project_dir)
        if code is None:
            return (f"pre_tool hook timed out or failed to run "
                    f"({hook['command']}): {out or 'no output'}")
        if code != 0:
            return out or (f"pre_tool hook blocked this tool "
                           f"(exit code {code}): {hook['command']}")
    return None


def run_post_hooks(settings, tool, args, project_dir, result):
    """Run matching post_tool hooks; returns text to append to the tool
    result for the model (possibly empty). A failing post hook is reported
    in that text; it cannot undo the tool."""
    notes = []
    for hook in hooks_of(settings, "post_tool"):
        if not hook_matches(hook.get("matcher", ""), tool):
            continue
        code, out = _run_one_hook(hook, "post_tool", tool, args, project_dir,
                                  result=result)
        if code is None:
            notes.append(f"[post_tool hook timed out or failed to run: "
                         f"{hook['command']}]" + (f"\n{out}" if out else ""))
        elif code != 0:
            notes.append(f"[post_tool hook exited with code {code}: "
                         f"{hook['command']}]" + (f"\n{out}" if out else ""))
        elif out:
            notes.append(f"[post_tool hook]\n{out}")
    return "\n".join(notes)
