# context/prefetch.py — if you KNOW the model will need something, don't make
# it spend a tool call asking. Fetch it up front and put it in context. Here:
# when a session starts in a repo, pre-load the file tree so the model doesn't
# waste its first three turns running glob to learn the layout.
import os

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


def project_snapshot(root=".", max_files=40):
    files = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for f in fns:
            rel = os.path.relpath(os.path.join(dp, f), root)
            files.append(rel.replace(os.sep, "/"))
        if len(files) > 400:
            break
    files.sort()
    shown = files[:max_files]
    more = f"\n… and {len(files) - max_files} more files" \
        if len(files) > max_files else ""
    return ("# Project files (pre-loaded so you don't need to glob first)\n"
            + "\n".join(shown) + more)


# At session start, seed the first user turn's context (the CLI combines this
# with the first user request):
#     messages.append({"role": "user", "content": project_snapshot()})
