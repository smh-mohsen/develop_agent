# The permission prompt. This is where trust is built or destroyed: show the
# user EXACTLY what will happen, in their terminal, before it happens.
YELLOW = "\x1b[33m"
RED = "\x1b[31m"
GREEN = "\x1b[32m"
DIM = "\x1b[2m"
RESET = "\x1b[0m"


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
        print(f"{YELLOW}│{RESET} {args.get('path', '')}")
        print(f"{YELLOW}│{RESET} {RED}- {str(args.get('old_string', ''))[:60]}{RESET}")
        print(f"{YELLOW}│{RESET} {GREEN}+ {str(args.get('new_string', ''))[:60]}{RESET}")
    elif tool == "write_file":
        print(f"{YELLOW}│{RESET} {args.get('path', '')} "
              f"({len(str(args.get('content', '')))} chars)")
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
