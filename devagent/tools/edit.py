# tools/edit.py — the most dangerous tool gets the most guards. Every guard
# exists because the failure it prevents WILL otherwise happen.
import os
from .fs import READ_STATE
from .paths import resolve


def edit_file(path, old_string, new_string):
    given, path = path, resolve(path)
    if old_string == new_string:  # guard 1
        return "<tool_error>old_string and new_string are identical</tool_error>"
    if not os.path.isfile(path):  # guard 2
        return f"<tool_error>not found: {given}</tool_error>"
    if path not in READ_STATE and given not in READ_STATE:  # guard 3
        return ("<tool_error>File has not been read yet. read_file it first "
                "so your edit is based on what is actually there.</tool_error>")
    if os.path.getmtime(path) > READ_STATE.get(path, READ_STATE.get(given, 0)) + 1e-6:  # guard 4
        return ("<tool_error>file changed on disk since you read it. "
                "read_file it again.</tool_error>")
    text = open(path, encoding="utf-8", errors="replace").read()
    n = text.count(old_string)
    if n == 0:  # guard 5
        return ("<tool_error>old_string not found. It must match EXACTLY, "
                "including whitespace and indentation.</tool_error>")
    if n > 1:  # guard 6
        return (f"<tool_error>old_string appears {n} times. Add surrounding "
                f"lines to make it unique.</tool_error>")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(old_string, new_string, 1))
    READ_STATE[path] = READ_STATE[given] = os.path.getmtime(path)
    return f"edited {given}"  # terse: the diff is for the UI
