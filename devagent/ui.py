# The permission prompt. This is where trust is built or destroyed: show the
# user EXACTLY what will happen, in their terminal, before it happens.
import difflib

YELLOW = "\x1b[33m"
RED = "\x1b[31m"
GREEN = "\x1b[32m"
DIM = "\x1b[2m"
RESET = "\x1b[0m"

# A preview must show the whole change, but one huge edit must not flood the
# terminal (or push the yes/no question off screen). Cap both dimensions and
# say exactly how much was left out.
MAX_PREVIEW_LINES = 200
MAX_PREVIEW_CHARS = 8000


def _cap_preview(lines):
    """Cap preview lines at MAX_PREVIEW_LINES / MAX_PREVIEW_CHARS.

    Returns the lines to show, with an explicit truncation note appended
    whenever anything was omitted. The note states how many chars and lines
    were omitted and how much of the total is being shown.
    """
    lines = list(lines)
    total_lines = len(lines)
    total_chars = sum(len(line) for line in lines)
    shown = []
    shown_chars = 0
    fully_shown = 0
    for line in lines:
        if len(shown) >= MAX_PREVIEW_LINES:
            break
        if shown_chars + len(line) <= MAX_PREVIEW_CHARS:
            shown.append(line)
            shown_chars += len(line)
            fully_shown += 1
            continue
        room = MAX_PREVIEW_CHARS - shown_chars
        if room > 0:
            shown.append(line[:room])  # partial line, rest counted as omitted
            shown_chars += room
        break
    omitted_chars = total_chars - shown_chars
    omitted_lines = total_lines - fully_shown
    if omitted_chars > 0 or omitted_lines > 0:
        shown.append(
            f"… truncated: omitted {omitted_chars} chars from "
            f"{omitted_lines} line(s) (showing {shown_chars} of "
            f"{total_chars} chars, {len(shown)} of {total_lines} lines)")
    return shown


def _edit_diff_lines(path, old_string, new_string):
    """Unified diff of an edit, old -> new, as a list of lines."""
    diff = list(difflib.unified_diff(
        old_string.splitlines(), new_string.splitlines(),
        fromfile=f"a/{path}", tofile=f"b/{path}", lineterm=""))
    return diff or ["(no changes)"]


def _print_preview(lines, colorize=False):
    for line in _cap_preview(lines):
        color = ""
        if colorize:
            if line.startswith("+") and not line.startswith("+++"):
                color = GREEN
            elif line.startswith("-") and not line.startswith("---"):
                color = RED
            elif line.startswith("@@"):
                color = DIM
        if color:
            print(f"{YELLOW}│{RESET} {color}{line}{RESET}")
        else:
            print(f"{YELLOW}│{RESET} {line}")


def ask_user(tool, args, why, meta=None):
    meta = meta or {}
    always_allowed = meta.get("always_allowed", True)
    print(f"\n{YELLOW}┌─ permission needed{RESET}")
    print(f"{YELLOW}│{RESET} {tool} {DIM}({why}){RESET}")
    if meta.get("sensitive"):
        print(f"{YELLOW}│{RESET} {RED}⚠ sensitive file — its content will "
              f"be sent to the model{RESET}")
    if meta.get("outside_project"):
        print(f"{YELLOW}│{RESET} {RED}⚠ outside the project directory{RESET}")
    if tool == "run_bash":
        print(f"{YELLOW}│{RESET} $ {args.get('command', '')}")
    elif tool == "edit_file":
        path = str(args.get('path', ''))
        print(f"{YELLOW}│{RESET} {path}")
        _print_preview(
            _edit_diff_lines(path,
                             str(args.get('old_string') or ''),
                             str(args.get('new_string') or '')),
            colorize=True)
    elif tool == "write_file":
        content = str(args.get('content') or '')
        print(f"{YELLOW}│{RESET} {args.get('path', '')} "
              f"({len(content)} chars)")
        lines = [f"+ {line}" for line in content.splitlines()]
        _print_preview(lines or ["(empty content)"], colorize=True)
    elif tool == "read_file":
        print(f"{YELLOW}│{RESET} {args.get('path', '')}")
    options = "[y]es · [a]lways · [N]o" if always_allowed else "[y]es · [N]o"
    print(f"{YELLOW}└─{RESET} {options} ", end="", flush=True)
    try:
        ans = input().strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return "no"
    if ans == "a" and not always_allowed:
        return "no"
    return {"y": "yes", "a": "always"}.get(ans, "no")
