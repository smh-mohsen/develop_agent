# tools/fs.py — read_file and write_file. The invisible star is READ_STATE:
# a record of what we read and when, which edit_file uses as a safety gate.
import os

from .paths import resolve

READ_STATE = {}  # path -> mtime at the moment we read it
MAX_LINES, MAX_BYTES = 2000, 262_144


def read_file(path, offset=1, limit=MAX_LINES):
    given, path = path, resolve(path)
    if not os.path.isfile(path):
        return f"<tool_error>not found: {given}</tool_error>"
    if os.path.getsize(path) > MAX_BYTES:
        return (f"<tool_error>{given} is >256KB. Read a slice with "
                f"offset/limit instead.</tool_error>")  # error > truncation
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    READ_STATE[path] = READ_STATE[given] = os.path.getmtime(path)  # arm gate
    if not lines:
        return "<note>file exists but is empty</note>"
    window = lines[offset - 1 : offset - 1 + limit]
    body = "".join(f"{i:>5}| {l}" for i, l in enumerate(window, offset))
    more = f"\n… {len(lines) - offset + 1 - len(window)} more lines" \
        if offset - 1 + limit < len(lines) else ""
    return body + more


def write_file(path, content):
    given, path = path, resolve(path)
    exists = os.path.isfile(path)
    if exists and path not in READ_STATE and given not in READ_STATE:
        return ("<tool_error>refusing to overwrite a file you have not read. "
                "read_file it first.</tool_error>")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    READ_STATE[path] = READ_STATE[given] = os.path.getmtime(path)
    return f"{'overwrote' if exists else 'created'} {given} ({len(content)} chars)"
