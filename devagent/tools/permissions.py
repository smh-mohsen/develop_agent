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
import os
import re
import shlex

from .paths import classify_path

SAFE_TOOLS = {"read_file", "glob_files", "grep_search"}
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


def permission_meta(tool, args):
    """Extra facts for the permission card / CLI prompt."""
    meta = {"sensitive": False, "outside_project": False,
            "always_allowed": always_key(tool, args) is not None}
    if tool in FILE_TOOLS and isinstance(args, dict) and args.get("path"):
        _, inside, sensitive, _ = classify_path(args["path"])
        meta["sensitive"] = sensitive
        meta["outside_project"] = not inside
    return meta


def classify(tool, args, allowlist):
    args = args if isinstance(args, dict) else {}
    if tool in FILE_TOOLS:
        path = args.get("path", "")
        if not path:
            return Decision.ASK, f"{tool} {path}"
        _, inside, sensitive, denied = classify_path(path)
        if denied:
            return Decision.DENY, f"secret outside the project: {path}"
        if sensitive:
            return Decision.ASK, (
                f"⚠ sensitive file: {path} — its content will be sent "
                f"to the model")
        if not inside:
            return Decision.ASK, f"outside the project: {path}"
        if tool == "read_file":
            return Decision.ALLOW, "read-only"
        if _allowlisted(tool, args, allowlist):
            return Decision.ALLOW, "allowlisted (inside project)"
        return Decision.ASK, f"{tool} {path}"
    if tool in ("glob_files", "grep_search"):
        return Decision.ALLOW, "read-only"  # search stays in root, skips secrets
    if tool == "run_bash":
        cmd = args.get("command", "")
        if not isinstance(cmd, str):
            cmd = str(cmd)
        for pat in DANGEROUS:
            if re.search(pat, cmd):
                return Decision.DENY, f"matches dangerous pattern /{pat}/"
        if _allowlisted(tool, args, allowlist):
            return Decision.ALLOW, "allowlisted command"
        return Decision.ASK, f"run: {cmd}"
    return Decision.ASK, f"{tool} {args.get('path', '')}"
