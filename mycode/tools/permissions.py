# tools/permissions.py — the gate between the model and your machine. Every
# tool call is classified, then allowed / asked / denied. Handing an LLM a
# shell without this is how you get `rm -rf` in your home directory.
import re

# Read-only tools never need to ask. This list is the trust boundary.
SAFE_TOOLS = {"read_file", "glob_files", "grep_search"}

# Bash commands matching these are auto-denied, always. Not a blocklist you
# rely on for security - a backstop so an obvious disaster needs a human.
DANGEROUS = [
    r"\brm\s+-rf?\s+[/~]", r":\(\)\s*\{",  # rm -rf /, fork bomb
    r"\bgit\s+push\b.*--force", r"\bsudo\b",
    r">\s*/dev/sd", r"\bmkfs\b", r"\bdd\s+if=",
    r"curl[^|]*\|\s*(sudo\s+)?(ba)?sh",  # curl | sh
]


class Decision:
    ALLOW, ASK, DENY = "allow", "ask", "deny"


def classify(tool, args, allowlist):
    if tool in SAFE_TOOLS:
        return Decision.ALLOW, "read-only"
    if tool == "run_bash":
        cmd = args.get("command", "") if isinstance(args, dict) else ""
        if not isinstance(cmd, str):
            cmd = str(cmd)
        for pat in DANGEROUS:
            if re.search(pat, cmd):
                return Decision.DENY, f"matches dangerous pattern /{pat}/"
        prefix = cmd.strip().split()[0] if cmd.strip() else ""
        if f"run_bash:{prefix}" in allowlist:  # e.g. remembered "npm"
            return Decision.ALLOW, f"allowlisted: {prefix}"
        return Decision.ASK, f"run: {cmd}"
    if tool in allowlist:  # e.g. remembered edit_file
        return Decision.ALLOW, "allowlisted"
    return Decision.ASK, f"{tool} {args.get('path', '') if isinstance(args, dict) else ''}"
