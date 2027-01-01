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
      },
      "mcpServers": {
        "files": {"command": "npx",
                  "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
        "remote": {"url": "https://example.com/mcp",
                   "headers": {"Authorization": "Bearer ${REMOTE_TOKEN}"}}
      }
    }

Rule patterns are ``Tool(argument-pattern)`` (or a bare ``Tool`` for every
call of that tool).  Tool names may be the display name (``Bash``, ``Edit``,
``Write``, ``Read``, ``Glob``, ``Grep``, ``BackgroundList``,
``BackgroundOutput``, ``BackgroundStop``, ``WebFetch``, ``WebSearch``)
or the internal name (``run_bash``,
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

``mcpServers`` configures external MCP tool servers (see mcp.py): a stdio
server has ``command``/``args``/``env``, a streamable-HTTP server has
``url``/``headers``; both accept ``timeout_s`` (per call),
``startup_timeout_s`` and ``disabled``.  Their tools reach the model as
``mcp__<server>__<tool>`` and permission rules may name them directly or
with a glob (``mcp__files__*``), optionally with an argument glob in
parentheses matched against the JSON arguments.  MCP tools ask by
default; an ``allow`` rule is the explicit way to free one.
"""

import fnmatch
import json
import os
import re
import signal
import subprocess
import tempfile
from urllib.parse import urlparse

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
MAX_MCP_SERVERS = 20
MAX_MCP_ARGS = 50
MAX_MCP_ENV = 50
DEFAULT_MCP_TIMEOUT_S = 60
MAX_MCP_TIMEOUT_S = 600
DEFAULT_MCP_STARTUP_TIMEOUT_S = 10
MAX_MCP_STARTUP_TIMEOUT_S = 60
# Server names become part of mcp__<server>__<tool>; "__" inside the name
# would make that ambiguous, so it is not allowed.
MCP_SERVER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Display name (and lowercase aliases) -> internal tool name.
TOOL_ALIASES = {
    "bash": "run_bash", "run_bash": "run_bash",
    "edit": "edit_file", "edit_file": "edit_file",
    "write": "write_file", "write_file": "write_file",
    "read": "read_file", "read_file": "read_file",
    "glob": "glob_files", "glob_files": "glob_files",
    "grep": "grep_search", "grep_search": "grep_search",
    "backgroundlist": "background_list", "background_list": "background_list",
    "backgroundoutput": "background_output",
    "background_output": "background_output",
    "backgroundstop": "background_stop", "background_stop": "background_stop",
    "webfetch": "web_fetch", "web_fetch": "web_fetch",
    "websearch": "web_search", "web_search": "web_search",
    "task": "task",
    "remember": "remember",
    "skill": "skill",
}
DISPLAY_NAMES = {
    "run_bash": "Bash", "edit_file": "Edit", "write_file": "Write",
    "read_file": "Read", "glob_files": "Glob", "grep_search": "Grep",
    "background_list": "BackgroundList",
    "background_output": "BackgroundOutput",
    "background_stop": "BackgroundStop",
    "web_fetch": "WebFetch", "web_search": "WebSearch", "task": "Task",
    "remember": "Remember", "skill": "Skill",
}
FILE_TOOLS = {"read_file", "write_file", "edit_file"}

_SECRET_ENV_MARKERS = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD",
                       "CREDENTIAL", "PRIVATE", "AUTH", "SESSION_COOKIE")
_SECRET_ENV_PREFIXES = ("DEVAGENT_", "OPENAI_")


class ProjectSettingsError(ValueError):
    """The project settings file exists but cannot be used as-is."""


def empty_settings():
    return {"permissions": {"rules": []},
            "hooks": {"pre_tool": [], "post_tool": []},
            "mcpServers": {}}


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
    match = re.fullmatch(r"([A-Za-z0-9_*]+)(?:\((.*)\))?", text, re.DOTALL)
    if not match:
        raise ValueError(f"الگوی قانون معتبر نیست: {pattern}")
    raw_tool = match.group(1)
    if raw_tool.startswith("mcp__"):
        # MCP tool name or glob, e.g. mcp__files__read_file, mcp__files__*.
        if not re.fullmatch(r"mcp__[A-Za-z0-9_*][A-Za-z0-9_*-]*", raw_tool):
            raise ValueError(f"الگوی ابزار MCP معتبر نیست: {pattern}")
        tool = raw_tool
    else:
        tool = TOOL_ALIASES.get(raw_tool.lower())
        if tool is None:
            raise ValueError(
                f"ابزار ناشناخته در قانون: {raw_tool} "
                "(Bash, Edit, Write, Read, Glob, Grep, BackgroundList, "
                "BackgroundOutput, BackgroundStop, WebFetch, WebSearch, Task, Remember, Skill, "
                "mcp__<server>__<tool>)")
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
    args = args if isinstance(args, dict) else {}
    if rule_tool.startswith("mcp__"):
        if not fnmatch.fnmatchcase(str(tool), rule_tool):
            return False
        if inner is None:
            return True
        # Argument glob against the compact JSON arguments.
        return fnmatch.fnmatchcase(
            json.dumps(args, ensure_ascii=False, sort_keys=True), inner)
    if rule_tool != tool:
        return False
    if inner is None:
        return True
    if tool == "run_bash":
        return _command_pattern_matches(inner, args.get("command", ""))
    if tool in FILE_TOOLS:
        return _path_pattern_matches(inner, args.get("path", ""), project_dir)
    if tool == "web_fetch":
        # e.g. WebFetch(https://docs.example.com/*) -- glob on the URL.
        return fnmatch.fnmatchcase(str(args.get("url", "")), inner)
    if tool == "web_search":
        return fnmatch.fnmatchcase(str(args.get("query", "")), inner)
    if tool == "skill":
        # e.g. Skill(deploy) or Skill(dep*) -- glob on the skill name.
        return fnmatch.fnmatchcase(str(args.get("name", "")), inner)
    if tool == "remember":
        # e.g. Remember(secret*) -- glob on the note text.
        return fnmatch.fnmatchcase(str(args.get("note", "")), inner)
    if tool == "task":
        # e.g. Task(explore) or Task(general); glob on the type.
        return fnmatch.fnmatchcase(str(args.get("subagent_type", "")), inner)
    if tool in ("background_output", "background_stop"):
        # e.g. BackgroundStop(bg1) or BackgroundOutput(bg*)
        return fnmatch.fnmatchcase(str(args.get("process_id", "")), inner)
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


def _validate_str_map(raw, label, key_pattern=None):
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_MCP_ENV:
        raise ValueError(f"{label} باید یک شیء با حداکثر {MAX_MCP_ENV} "
                         "مقدار باشد.")
    out = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip() \
                or (key_pattern and not key_pattern.match(key)):
            raise ValueError(f"کلید نامعتبر در {label}: {key}")
        if not isinstance(value, str) or len(value) > 4000:
            raise ValueError(f"مقدار {key} در {label} باید متن باشد.")
        out[key] = value
    return out


def _validate_mcp_timeout(raw, key, default, maximum, name):
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or int(value) != value or not (1 <= int(value) <= maximum):
        raise ValueError(
            f"{key} سرور MCP «{name}» باید عددی بین ۱ تا {maximum} "
            "ثانیه باشد.")
    return int(value)


def _validate_mcp_server(name, raw):
    if not isinstance(name, str) or not MCP_SERVER_NAME.match(name) \
            or "__" in name:
        raise ValueError(
            f"نام سرور MCP معتبر نیست: {name} "
            "(حروف، رقم، - و _؛ بدون __)")
    if not isinstance(raw, dict):
        raise ValueError(f"تنظیمات سرور MCP «{name}» باید یک شیء باشد.")
    unknown = set(raw) - {"command", "args", "env", "url", "headers",
                          "timeout_s", "startup_timeout_s", "disabled"}
    if unknown:
        raise ValueError(f"سرور MCP «{name}» کلید ناشناخته دارد: "
                         + ", ".join(sorted(unknown)))
    command, url = raw.get("command"), raw.get("url")
    if bool(command) == bool(url):
        raise ValueError(
            f"سرور MCP «{name}» باید دقیقاً یکی از command (stdio) یا "
            "url (HTTP) را داشته باشد.")
    disabled = raw.get("disabled", False)
    if not isinstance(disabled, bool):
        raise ValueError(f"disabled سرور MCP «{name}» باید true یا "
                         "false باشد.")
    server = {
        "timeout_s": _validate_mcp_timeout(
            raw, "timeout_s", DEFAULT_MCP_TIMEOUT_S, MAX_MCP_TIMEOUT_S, name),
        "startup_timeout_s": _validate_mcp_timeout(
            raw, "startup_timeout_s", DEFAULT_MCP_STARTUP_TIMEOUT_S,
            MAX_MCP_STARTUP_TIMEOUT_S, name),
        "disabled": disabled,
    }
    if command:
        if not isinstance(command, str) or not command.strip() \
                or len(command) > 500:
            raise ValueError(f"command سرور MCP «{name}» معتبر نیست.")
        if raw.get("headers"):
            raise ValueError(f"سرور stdio «{name}» headers ندارد؛ "
                             "از env استفاده کنید.")
        args = raw.get("args") or []
        if not isinstance(args, list) or len(args) > MAX_MCP_ARGS \
                or any(not isinstance(a, str) or len(a) > 2000
                       for a in args):
            raise ValueError(f"args سرور MCP «{name}» باید فهرستی از "
                             f"حداکثر {MAX_MCP_ARGS} متن باشد.")
        server.update({
            "command": command.strip(),
            "args": list(args),
            "env": _validate_str_map(raw.get("env"),
                                     f"env سرور MCP «{name}»", _ENV_NAME),
        })
    else:
        if not isinstance(url, str) or len(url) > 2000:
            raise ValueError(f"url سرور MCP «{name}» معتبر نیست.")
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"url سرور MCP «{name}» باید http یا https "
                             "باشد.")
        if parsed.username or parsed.password:
            raise ValueError(
                f"url سرور MCP «{name}» نباید نام کاربری/رمز داشته "
                "باشد؛ از headers استفاده کنید.")
        if raw.get("args") or raw.get("env"):
            raise ValueError(f"سرور HTTP «{name}» args/env ندارد؛ "
                             "از headers استفاده کنید.")
        server.update({
            "url": url.strip(),
            "headers": _validate_str_map(raw.get("headers"),
                                         f"headers سرور MCP «{name}»"),
        })
    return server


def validate_mcp_servers(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_MCP_SERVERS:
        raise ValueError(f"mcpServers باید یک شیء با حداکثر "
                         f"{MAX_MCP_SERVERS} سرور باشد.")
    return {name: _validate_mcp_server(name, cfg)
            for name, cfg in raw.items()}


def validate_settings(data):
    """Normalise a settings dict or raise ValueError (Persian message).

    Accepts the canonical shape plus two shorthands on load (``rules`` at the
    top level); saving always writes the canonical shape.
    """
    if data is None:
        return empty_settings()
    if not isinstance(data, dict):
        raise ValueError("تنظیمات پروژه باید یک شیء JSON باشد.")
    unknown = set(data) - {"permissions", "hooks", "rules", "mcpServers"}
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
    return {"permissions": {"rules": rules}, "hooks": hooks,
            "mcpServers": validate_mcp_servers(data.get("mcpServers"))}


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


def mcp_servers_of(settings):
    if not isinstance(settings, dict):
        return {}
    servers = settings.get("mcpServers")
    return servers if isinstance(servers, dict) else {}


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
