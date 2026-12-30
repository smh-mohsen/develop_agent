# context/memory.py — load the project's AGENTS.md. The rule that makes this
# powerful: walk from the current directory UP to the repo root, collecting
# every AGENTS.md on the way. A rule in a subdirectory is more specific, so it
# comes last (the model attends most to what's nearest the end).
import os

MAX_MEMORY_CHARS = 40_000  # a soft ceiling; warn past it, don't silently cut


def find_repo_root(start="."):
    d = os.path.abspath(start)
    while d != os.path.dirname(d):
        if os.path.isdir(os.path.join(d, ".git")):
            return d
        d = os.path.dirname(d)
    return os.path.abspath(start)


def load_project_memory(start="."):
    root, here = find_repo_root(start), os.path.abspath(start)
    # collect dirs from root down to cwd, so nearest files land last
    chain, d = [], here
    while True:
        chain.append(d)
        if d == root or d == os.path.dirname(d):
            break
        d = os.path.dirname(d)
    chain.reverse()
    blocks, total = [], 0
    for d in chain:
        path = os.path.join(d, "AGENTS.md")
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read().strip()
            total += len(text)
            rel = os.path.relpath(path, here).replace(os.sep, "/")
            blocks.append(f"# Project instructions ({rel})\n{text}")
    if not blocks:
        return ""
    header = ("The following are project instructions the user has committed to "
              "the repo. Follow them exactly; they override your defaults.")
    if total > MAX_MEMORY_CHARS:
        header += f"\n[warning: {total} chars of project memory - consider trimming]"
    return header + "\n\n" + "\n\n".join(blocks)
