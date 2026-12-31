# tools/search.py — glob_files and grep_search, from scratch. Newest-first
# ordering and hard caps are not niceties: they are context-budget policy.
import fnmatch
import os
import re

from .paths import is_sensitive, project_root

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}


def _walk(root=None):
    root = root or project_root()
    for dirpath, dirnames, filenames in os.walk(root):
        # Never descend into symlinked dirs (they can escape the project)
        # or secret dirs; sensitive files never appear in search results.
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS
                       and not os.path.islink(os.path.join(dirpath, d))]
        for f in filenames:
            if is_sensitive(os.path.join(dirpath, f)):
                continue
            # Forward-slash relative paths on every OS, so patterns like
            # '**/*.py' and output like 'src/app.py' behave the same everywhere.
            rel = os.path.relpath(os.path.join(dirpath, f), root)
            yield rel.replace(os.sep, "/")


def glob_files(pattern):
    hits = [p for p in _walk() if fnmatch.fnmatch(p, pattern)]
    hits.sort(key=lambda p: os.path.getmtime(os.path.join(project_root(), p)), reverse=True)  # newest first: the file
    shown = hits[:100]  # you touched last matters
    note = f"\n… {len(hits) - 100} more (narrow the pattern)" \
        if len(hits) > 100 else ""
    return "\n".join(shown) + note if shown else "(no matches)"


def grep_search(pattern, glob="*"):
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"<tool_error>invalid regex: {e}</tool_error>"
    out = []
    for p in _walk():
        if not fnmatch.fnmatch(os.path.basename(p), glob):
            continue
        try:
            with open(os.path.join(project_root(), p), encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f, 1):
                    if rx.search(line):
                        out.append(f"{p}:{i}: {line.rstrip()[:200]}")
                        if len(out) >= 250:  # head limit — enough to
                            out.append("… [250-hit limit] narrow your pattern")
                            return "\n".join(out)  # see, small enough to pay
        except OSError:
            continue
    return "\n".join(out) if out else "(no matches)"
