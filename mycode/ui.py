# The permission prompt. This is where trust is built or destroyed: show the
# user EXACTLY what will happen, in their terminal, before it happens.
YELLOW = "\x1b[33m"
RED = "\x1b[31m"
GREEN = "\x1b[32m"
DIM = "\x1b[2m"
RESET = "\x1b[0m"


def ask_user(tool, args, why):
    print(f"\n{YELLOW}┌─ permission needed{RESET}")
    print(f"{YELLOW}│{RESET} {tool} {DIM}({why}){RESET}")
    if tool == "run_bash":
        print(f"{YELLOW}│{RESET} $ {args.get('command', '')}")
    elif tool == "edit_file":
        print(f"{YELLOW}│{RESET} {args.get('path', '')}")
        print(f"{YELLOW}│{RESET} {RED}- {str(args.get('old_string', ''))[:60]}{RESET}")
        print(f"{YELLOW}│{RESET} {GREEN}+ {str(args.get('new_string', ''))[:60]}{RESET}")
    elif tool == "write_file":
        print(f"{YELLOW}│{RESET} {args.get('path', '')} "
              f"({len(str(args.get('content', '')))} chars)")
    print(f"{YELLOW}└─{RESET} [y]es · [a]lways · [N]o ", end="", flush=True)
    try:
        ans = input().strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return "no"
    return {"y": "yes", "a": "always"}.get(ans, "no")
