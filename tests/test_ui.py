"""CLI permission prompt: full diff / content preview, capped with a note."""
import pytest

from devagent import ui


def _ask(monkeypatch, capsys, tool, args, answer="y", meta=None):
    monkeypatch.setattr("builtins.input", lambda: answer)
    result = ui.ask_user(tool, args, "because", meta)
    return result, capsys.readouterr().out


def test_edit_prompt_shows_complete_unified_diff(monkeypatch, capsys):
    long_line = "x = " + "1 + " * 40 + "1  # far beyond sixty chars"
    old = f"def f():\n    {long_line}\n    return x\n"
    new = "def f():\n    x = 42\n    return x\n"
    result, out = _ask(monkeypatch, capsys, "edit_file",
                       {"path": "mod.py", "old_string": old,
                        "new_string": new})
    assert result == "yes"
    assert "--- a/mod.py" in out
    assert "+++ b/mod.py" in out
    assert "@@" in out
    assert f"-    {long_line}" in out  # whole line, not cut at 60 chars
    assert "+    x = 42" in out
    assert "truncated" not in out


def test_write_prompt_shows_complete_content(monkeypatch, capsys):
    content = "first line\nsecond line\n" + "y" * 100 + "\n"
    result, out = _ask(monkeypatch, capsys, "write_file",
                       {"path": "new.txt", "content": content},
                       answer="a")
    assert result == "always"
    assert f"new.txt ({len(content)} chars)" in out
    assert "+ first line" in out
    assert "+ second line" in out
    assert "+ " + "y" * 100 in out
    assert "truncated" not in out


def test_write_preview_truncates_by_lines_with_note(monkeypatch, capsys):
    content = "\n".join(f"line {i:03d}" for i in range(250)) + "\n"
    _, out = _ask(monkeypatch, capsys, "write_file",
                  {"path": "big.txt", "content": content})
    assert "+ line 000" in out
    assert "+ line 199" in out
    assert "line 200" not in out
    assert "line 249" not in out
    # each preview line is "+ line NNN" = 10 chars; 50 lines / 500 chars cut
    assert ("… truncated: omitted 500 chars from 50 line(s) "
            "(showing 2000 of 2500 chars, 200 of 250 lines)") in out


def test_write_preview_truncates_by_chars_with_note(monkeypatch, capsys):
    content = "z" * 9000  # one line, over the char cap
    _, out = _ask(monkeypatch, capsys, "write_file",
                  {"path": "wide.txt", "content": content})
    assert out.count("z") == ui.MAX_PREVIEW_CHARS - 2  # "+ " prefix counts
    assert ("… truncated: omitted 1002 chars from 1 line(s) "
            "(showing 8000 of 9002 chars, 1 of 1 lines)") in out


def test_edit_diff_truncates_with_note(monkeypatch, capsys):
    old = "\n".join(f"old {i}" for i in range(300)) + "\n"
    new = "\n".join(f"new {i}" for i in range(300)) + "\n"
    _, out = _ask(monkeypatch, capsys, "edit_file",
                  {"path": "big.py", "old_string": old, "new_string": new})
    assert "-old 0" in out
    assert "new 299" not in out  # tail of the diff is omitted
    assert "… truncated: omitted" in out
    assert "of 603 lines)" in out  # ---, +++, @@, 300 removed, 300 added


def test_empty_write_and_noop_edit_still_render(monkeypatch, capsys):
    _, out = _ask(monkeypatch, capsys, "write_file",
                  {"path": "empty.txt", "content": ""})
    assert "(empty content)" in out
    _, out = _ask(monkeypatch, capsys, "edit_file",
                  {"path": "same.py", "old_string": "a\n",
                   "new_string": "a\n"})
    assert "(no changes)" in out


def test_warnings_and_conditional_always_preserved(monkeypatch, capsys):
    meta = {"sensitive": True, "outside_project": True,
            "always_allowed": False}
    result, out = _ask(monkeypatch, capsys, "read_file",
                       {"path": "/etc/secret"}, answer="a", meta=meta)
    assert result == "no"  # "always" is not on offer, so it cannot be taken
    assert "⚠ sensitive file" in out
    assert "⚠ outside the project directory" in out
    assert "[y]es · [N]o" in out
    assert "[a]lways" not in out


@pytest.mark.parametrize("exc", [EOFError, KeyboardInterrupt])
def test_prompt_eof_or_interrupt_means_no(monkeypatch, capsys, exc):
    def boom():
        raise exc
    monkeypatch.setattr("builtins.input", boom)
    assert ui.ask_user("run_bash", {"command": "ls"}, "because") == "no"
    assert "$ ls" in capsys.readouterr().out
