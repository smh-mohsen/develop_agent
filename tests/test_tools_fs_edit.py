import os

from devagent.tools import fs
from devagent.tools.edit import edit_file
from devagent.tools.fs import READ_STATE, read_file, write_file
from devagent.tools.specs import TOOL_SPECS


def test_specs_are_strict_tool_contracts():
    names = [s["function"]["name"] for s in TOOL_SPECS]
    assert names == ["read_file", "write_file", "edit_file", "run_bash",
                     "background_list", "background_output",
                     "background_stop", "glob_files", "web_fetch",
                     "web_search", "task", "remember", "skill", "grep_search"]
    for s in TOOL_SPECS:
        assert s["type"] == "function"
        fn = s["function"]
        assert fn["description"]
        params = fn["parameters"]
        assert params["type"] == "object"
        assert params["additionalProperties"] is False
        assert set(params["required"]) <= set(params["properties"])


def test_read_file_numbers_lines_and_windows(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")

    out = read_file("a.txt")
    assert "    1| one" in out and "    4| four" in out
    # reading armed the write/edit gate with the file's current mtime
    assert "a.txt" in READ_STATE
    assert READ_STATE["a.txt"] == os.path.getmtime("a.txt")

    sliced = read_file("a.txt", offset=2, limit=2)
    assert "    1|" not in sliced
    assert "    2| two" in sliced and "    3| three" in sliced
    assert "    4|" not in sliced
    assert sliced.endswith("… 1 more lines")


def test_read_missing_file_is_an_error_and_does_not_arm(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = read_file("nope.txt")
    assert out == "<tool_error>not found: nope.txt</tool_error>"
    assert "nope.txt" not in READ_STATE


def test_read_empty_file_returns_note_but_arms_the_gate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    assert read_file("empty.txt") == "<note>file exists but is empty</note>"
    assert "empty.txt" in READ_STATE
    # because it was read, overwriting it is now allowed
    assert write_file("empty.txt", "now full").startswith("overwrote")


def test_read_refuses_huge_files_with_actionable_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "big.txt").write_text("x" * (fs.MAX_BYTES + 1), encoding="utf-8")
    out = read_file("big.txt")
    assert out.startswith("<tool_error>big.txt is >256KB")
    assert "offset/limit" in out
    assert "big.txt" not in READ_STATE


def test_write_creates_dirs_and_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = write_file("deep/er/note.txt", "hello\nworld")
    assert out == "created deep/er/note.txt (11 chars)"
    assert (tmp_path / "deep/er/note.txt").read_text(encoding="utf-8") == "hello\nworld"
    assert "deep/er/note.txt" in READ_STATE


def test_write_refuses_to_overwrite_unread_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("original", encoding="utf-8")
    out = write_file("a.txt", "clobbered")
    assert "<tool_error>refusing to overwrite a file you have not read." in out
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "original"
    assert "a.txt" not in READ_STATE


def test_write_overwrites_after_read_and_preserves_unicode(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("old", encoding="utf-8")
    read_file("a.txt")
    out = write_file("a.txt", "سلام دنیا 🌍")
    assert out.startswith("overwrote a.txt")
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "سلام دنیا 🌍"


# --------------------------------------------------------------------------
# edit_file: all six guards, then success and consecutive edits
# --------------------------------------------------------------------------

def test_edit_guard1_identical_strings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = edit_file("missing.txt", "same", "same")
    assert out == "<tool_error>old_string and new_string are identical</tool_error>"


def test_edit_guard2_missing_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = edit_file("missing.txt", "old", "new")
    assert out == "<tool_error>not found: missing.txt</tool_error>"


def test_edit_guard3_read_before_edit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    out = edit_file("a.py", "x = 1", "x = 2")
    assert out.startswith("<tool_error>File has not been read yet.")
    assert "read_file it first" in out
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 1\n"
    # after reading it once, the edit is allowed
    read_file("a.py")
    assert edit_file("a.py", "x = 1", "x = 2") == "edited a.py"


def test_edit_guard4_stale_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = tmp_path / "a.py"
    p.write_text("x = 1\n", encoding="utf-8")
    read_file("a.py")
    # simulate another tool/user modifying the file after our read
    p.write_text("x = 1\ny = 2\n", encoding="utf-8")
    future = os.path.getmtime(p) + 5
    os.utime(p, (future, future))
    out = edit_file("a.py", "x = 1", "x = 3")
    assert out.startswith("<tool_error>file changed on disk since you read it.")
    assert "read_file it again" in out
    # re-reading refreshes READ_STATE and makes the edit legal
    read_file("a.py")
    assert edit_file("a.py", "x = 1", "x = 3") == "edited a.py"


def test_edit_guard5_no_match_and_whitespace_is_significant(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = tmp_path / "a.py"
    p.write_text("def f():\n    return 1\n", encoding="utf-8")
    read_file("a.py")
    out = edit_file("a.py", "\treturn 1", "    return 2")  # tab vs. 4 spaces
    assert out.startswith("<tool_error>old_string not found.")
    assert "including whitespace and indentation" in out
    assert edit_file("a.py", "    return 1", "    return 2") == "edited a.py"


def test_edit_guard6_multiple_matches_need_context(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = tmp_path / "a.py"
    p.write_text("x = 1\nx = 1\nx = 1\n", encoding="utf-8")
    read_file("a.py")
    out = edit_file("a.py", "x = 1", "x = 2")
    assert out == ("<tool_error>old_string appears 3 times. Add surrounding "
                   "lines to make it unique.</tool_error>")
    # context disambiguates: the second occurrence now matches once
    assert edit_file("a.py", "x = 1\nx = 1\n", "x = 1\nx = 2\n") == "edited a.py"
    assert p.read_text(encoding="utf-8") == "x = 1\nx = 2\nx = 1\n"


def test_consecutive_edits_stay_legal_then_stale_again(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = tmp_path / "a.py"
    p.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    read_file("a.py")
    assert edit_file("a.py", "a = 1", "a = 10") == "edited a.py"
    # READ_STATE was refreshed by the edit itself
    assert edit_file("a.py", "b = 2", "b = 20") == "edited a.py"
    assert p.read_text(encoding="utf-8") == "a = 10\nb = 20\nc = 3\n"
    # an external change after that is still caught
    p.write_text("a = 10\nb = 20\nc = 30\n", encoding="utf-8")
    future = os.path.getmtime(p) + 5
    os.utime(p, (future, future))
    assert "file changed on disk" in edit_file("a.py", "c = 30", "c = 40")
