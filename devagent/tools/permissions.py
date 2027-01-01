# tools/permissions.py — the gate between the model and your machine. Every
# tool call is classified, then allowed / asked / denied. Handing an LLM a
# shell without this is how you get `rm -rf` in your home directory.
#
# Rules:
# - File tools are bounded by the project root (tools/paths.py). Outside
#   asks even for reads; outside secrets are hard-denied. Sensitive files
#   inside the project (.env) always ask, every time, never "always".
# - Shell "always" is an exact command or a two-token arg-prefix
#   (e.g. `git status`), never the first word alone. Shell metacharacters
#   always ask. Interpreters never get "always".
# - Write/edit "always" is scoped to inside-project paths only.
# - Project rules (.devagent/settings.json, see project_settings.py) layer
#   on top with this precedence: hard protections (dangerous shell,
#   outside secrets) deny first; then deny rules; then ask rules (they beat
#   the allowlist/"always" and allow rules); then sensitive/outside files
#   still ask -- an allow rule can never silently allow them; then allow
#   rules; then the built-in defaults below. An invalid settings file
#   fails safe: everything asks until it is fixed.
# - Background processes: starting is a run_bash call (same gate);
#   listing/reading output is read-only; stopping asks by default.
# - Web tools (web_fetch/web_search) are read-only locally but send a
#   URL/query off the machine, so they ask by default.  "always"
#   remembers one host for web_fetch and the tool for web_search; an
#   allow rule (WebFetch(https://docs.example.com/*), WebSearch) frees
#   them explicitly.  They stay available in plan/review mode.
# - Delegation (task) itself is allowed: the subagent's own tool calls
#   pass through this same gate, so prompting for the delegation too
#   would double-ask. A project rule (Task / Task(explore)) can still
#   ask or deny it.
# - Skills (skill) only read a local instruction file the user placed
#   (project .devagent/skills/ or ~/.devagent/skills/), so loading is
#   allowed without asking; a rule (Skill / Skill(<name>)) can ask or
#   deny it. The body then directs the agent like AGENTS.md, so a
#   cloned repo's skills deserve the same review as its AGENTS.md.
# - Memory (remember) writes .devagent/memory.md, so it asks like a
#   write; "always" remembers it for the session. A rule
#   (Remember / Remember(<glob>)) can allow/ask/deny it.
# - MCP tools (mcp__<server>__<tool>, see mcp.py) can do anything their
#   server can, so they ask by default. A project allow rule naming the
#   tool (or a glob like mcp__files__*) frees it explicitly, and "always"
#   remembers that one exact tool for the session.
import os
import re
import shlex

from .. import project_settings
from .paths import classify_path, project_root

SAFE_TOOLS = {"read_file", "glob_files", "grep_search",
              "background_list", "background_output", "skill"}
FILE_TOOLS = {"read_file", "write_file", "edit_file"}
INTERPRETERS = {"python", "python3", "py", "node", "deno", "bun", "ruby",
                "perl", "php", "bash", "sh", "zsh", "fish", "powershell",
                "pwsh", "cmd", "eval", "exec", "source", "."}
METACHARS = (";", "&&", "||", "|", "$(", "`", ">", "<", "\n", "&")

# Bash commands matching these are auto-denied, always. Not a blocklist you
# rely on for security - a backstop so an obvious disaster needs a human.
DANGEROUS = [
    r"\brm\s+-[a-z]*r[a-z]*f?\s+[/~.]", r":\(\)\s*\{",  # rm -rf /, fork bomb
    r"\bgit\s+push\b.*--force", r"\bgit\s+clean\s+-[a-z]*f",
    r"\bgit\s+reset\s+--hard", r"\bsudo\b",
    r">\s*/dev/sd", r"\bmkfs\b", r"\bdd\s+if=", r"\bfind\b.*-delete\b",
    r"(curl|wget)[^|]*\|\s*(sudo\s+)?(ba)?sh",  # curl | sh
]


class Decision:
    ALLOW, ASK, DENY = "allow", "ask", "deny"


def _tokens(cmd):
    try:
        return shlex.split(cmd, posix=os.name != "nt")
    except ValueError:
        return cmd.strip().split()


def has_metachars(cmd):
    return any(m in cmd for m in METACHARS)


def always_key(tool, args):
    """Allowlist key an 'always' answer would store, or None if this call
    must never be remembered (sensitive, outside project, metachars,
    interpreter)."""
    args = args if isinstance(args, dict) else {}
    if isinstance(tool, str) and tool.startswith("mcp__"):
        return f"mcp:{tool}"
    if tool == "web_fetch":
        from urllib.parse import urlparse
        host = urlparse(str(args.get("url", ""))).hostname
        return f"web_fetch:host:{host}" if host else None
    if tool == "web_search":
        return "web_search"
    if tool == "remember":
        return "remember:project"
    if tool in FILE_TOOLS:
        path = args.get("path", "")
        if not path or tool == "read_file":
            return None
        _, inside, sensitive, denied = classify_path(path)
        if denied or sensitive or not inside:
            return None
        return f"{tool}:project"
    if tool == "run_bash":
        cmd = " ".join(str(args.get("command", "")).split())
        if not cmd or has_metachars(cmd):
            return None
        toks = _tokens(cmd)
        if not toks:
            return None
        first = os.path.basename(toks[0]).lower()
        if first in INTERPRETERS or first.endswith(".py"):
            return None
        if len(toks) >= 2 and not toks[1].startswith("-"):
            return f"run_bash:prefix:{toks[0]} {toks[1]}"
        return f"run_bash:exact:{cmd}"
    return None


def _allowlisted(tool, args, allowlist):
    if always_key(tool, args) is None:
        return False
    if always_key(tool, args) in allowlist:
        return True
    if tool == "run_bash":
        toks = _tokens(" ".join(str(args.get("command", "")).split()))
        for entry in allowlist:
            if entry.startswith("run_bash:prefix:"):
                ptoks = _tokens(entry[len("run_bash:prefix:"):])
                if toks[:len(ptoks)] == ptoks:
                    return True
    return False


def permission_meta(tool, args, rules=None):
    """Extra facts for the permission card / CLI prompt."""
    meta = {"sensitive": False, "outside_project": False,
            "always_allowed": always_key(tool, args) is not None}
    if rules and any(r.get("effect") == Decision.ASK for r in
                     project_settings.matching_rules(rules, tool, args,
                                                     project_root())):
        # An ask rule beats the allowlist, so "always" would not stick.
        meta["always_allowed"] = False
    if tool in FILE_TOOLS and isinstance(args, dict) and args.get("path"):
        _, inside, sensitive, _ = classify_path(args["path"])
        meta["sensitive"] = sensitive
        meta["outside_project"] = not inside
    return meta


def _rule_reason(rule):
    return f"project rule: {rule.get('effect')} {rule.get('pattern')}"


def classify(tool, args, allowlist, rules=None, settings_error=None):
    """Classify one tool call -> (Decision, reason).

    ``rules`` is the project's permission-rule list; when omitted it is
    loaded from ``.devagent/settings.json`` in the project root, so the CLI
    and the Web UI share exactly the same rules.  ``settings_error`` carries
    a load failure from the caller (invalid file -> ask, fail safe).
    """
    args = args if isinstance(args, dict) else {}
    allowlist = allowlist or set()
    if rules is None and settings_error is None:
        try:
            settings = project_settings.load_settings(project_root())
            rules = project_settings.rules_of(settings)
        except project_settings.ProjectSettingsError as e:
            rules, settings_error = [], str(e)
    rules = rules or []

    # 1. Hard protections: no rule can override these.
    path = args.get("path", "") if tool in FILE_TOOLS else ""
    inside = sensitive = denied = False
    if tool in FILE_TOOLS and path:
        _, inside, sensitive, denied = classify_path(path)
        if denied:
            return Decision.DENY, f"secret outside the project: {path}"
    cmd = ""
    if tool == "run_bash":
        cmd = args.get("command", "")
        if not isinstance(cmd, str):
            cmd = str(cmd)
        for pat in DANGEROUS:
            if re.search(pat, cmd):
                return Decision.DENY, f"matches dangerous pattern /{pat}/"

    # 2. An invalid settings file fails safe instead of dropping its rules.
    if settings_error:
        return Decision.ASK, (
            f"project settings are invalid ({settings_error}); "
            "fix .devagent/settings.json")

    matched = project_settings.matching_rules(rules, tool, args,
                                              project_root())
    # 3. Deny rules beat allow rules and the allowlist.
    for rule in matched:
        if rule.get("effect") == Decision.DENY:
            return Decision.DENY, _rule_reason(rule)
    # 4. Ask rules beat allow rules and "always"/the allowlist.
    for rule in matched:
        if rule.get("effect") == Decision.ASK:
            return Decision.ASK, _rule_reason(rule)

    # 5. Sensitive / outside files always ask: an allow rule (or the
    #    allowlist) must never silently allow them.
    if tool in FILE_TOOLS:
        if not path:
            return Decision.ASK, f"{tool} {path}"
        if sensitive:
            return Decision.ASK, (
                f"⚠ sensitive file: {path} — its content will be sent "
                f"to the model")
        if not inside:
            return Decision.ASK, f"outside the project: {path}"

    # 6. Allow rules. A shell allow rule never covers a compound command:
    #    metacharacters could smuggle a second command past the pattern.
    for rule in matched:
        if rule.get("effect") == Decision.ALLOW:
            if tool == "run_bash" and has_metachars(cmd):
                break
            return Decision.ALLOW, _rule_reason(rule)

    # 7. Built-in defaults.
    if tool in FILE_TOOLS:
        if tool == "read_file":
            return Decision.ALLOW, "read-only"
        if _allowlisted(tool, args, allowlist):
            return Decision.ALLOW, "allowlisted (inside project)"
        return Decision.ASK, f"{tool} {path}"
    if tool in ("glob_files", "grep_search"):
        return Decision.ALLOW, "read-only"  # search stays in root, skips secrets
    if tool in ("background_list", "background_output"):
        return Decision.ALLOW, "read-only"  # only reads captured output
    if tool in ("web_fetch", "web_search"):
        if _allowlisted(tool, args, allowlist):
            return Decision.ALLOW, "allowlisted web tool (this session)"
        target = args.get("url", "") if tool == "web_fetch" \
            else args.get("query", "")
        return Decision.ASK, (f"{tool}: {target} "
                              "(network request leaves this machine)")
    if tool == "task":
        return Decision.ALLOW, "delegate to subagent (its tools still ask)"
    if tool == "skill":
        return Decision.ALLOW, "load local skill instructions (read-only)"
    if tool == "remember":
        if _allowlisted(tool, args, allowlist):
            return Decision.ALLOW, "allowlisted memory write (this session)"
        return Decision.ASK, f"remember in .devagent/memory.md: {args.get('note', '')}"
    if tool == "background_stop":
        # Killing can take down a server the user relies on, so it asks;
        # an allow rule (BackgroundStop) is the explicit way to free it.
        return Decision.ASK, f"stop background process {args.get('process_id', '')}"
    if tool == "run_bash":
        if _allowlisted(tool, args, allowlist):
            return Decision.ALLOW, "allowlisted command"
        return Decision.ASK, f"run: {cmd}"
    if isinstance(tool, str) and tool.startswith("mcp__"):
        if _allowlisted(tool, args, allowlist):
            return Decision.ALLOW, "allowlisted MCP tool (this session)"
        server = tool.split("__")[1] if "__" in tool[5:] else "?"
        return Decision.ASK, (f"MCP tool {tool} (server '{server}' can "
                              "act outside devagent's file/shell gates)")
    return Decision.ASK, f"{tool} {args.get('path', '')}"
