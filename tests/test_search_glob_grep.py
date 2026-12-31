"""Glob/grep semantics: standard '**' handling, .gitignore, path patterns,
sensitive-file exclusion, and regex timeout protection.

Every scenario runs twice where possible: once with ripgrep if it is on
PATH, and once with the internal implementation forced by mocking
shutil.which.  Both paths must mean the same thing.
"""
import os
import shutil
import time

import pytest

from devagent.tools import search
from devagent.tools.search import glob_files, grep_search

HAS_RG = shutil.which("rg") is not None


@pytest.fixture(params=["internal", "ripgrep"])
def mode(request, monkeypatch):
    if request.param == "ripgrep" and not HAS_RG:
        pytest.skip("ripgrep not on PATH")
    if request.param == "internal":
        monkeypatch.setattr(search.shutil, "which", lambda name: None)
    return request.param


def _write(root, rel, text="needle\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _lines(out):
    return [] if out == "(no matches)" else out.splitlines()


# --------------------------------------------------------------------------
# Glob semantics
# --------------------------------------------------------------------------

def test_double_star_includes_root_and_star_does_not_cross_slash(
        tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    for rel in ["root.py", "src/a.py", "src/nested/b.py", "src/c.txt"]:
        _write(tmp_path, rel)
    assert set(_lines(glob_files("**/*.py"))) == {
        "root.py", "src/a.py", "src/nested/b.py"}
    assert _lines(glob_files("*.py")) == ["root.py"]
    assert _lines(glob_files("src/*.py")) == ["src/a.py"]
    # '**' also matches zero directories in the middle
    assert set(_lines(glob_files("src/**/*.py"))) == {
        "src/a.py", "src/nested/b.py"}
    assert set(_lines(glob_files("**/b.py"))) == {"src/nested/b.py"}
    assert set(_lines(glob_files("src/**"))) == {
        "src/a.py", "src/nested/b.py", "src/c.txt"}


def test_glob_classes_braces_and_escaping_patterns(
        tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    for rel in ["a.py", "b.py", "c.txt", "src/d.py"]:
        _write(tmp_path, rel)
    assert set(_lines(glob_files("[ab].py"))) == {"a.py", "b.py"}
    assert _lines(glob_files("[!a].py")) == ["b.py"]
    assert set(_lines(glob_files("*.{py,txt}"))) == {"a.py", "b.py", "c.txt"}
    # Patterns escaping the project match nothing instead of leaking.
    assert glob_files("../*.py") == "(no matches)"
    assert glob_files("src/../../*.py") == "(no matches)"
    assert glob_files("/etc/*.py") == "(no matches)"


# --------------------------------------------------------------------------
# .gitignore
# --------------------------------------------------------------------------

def test_gitignore_exclusion_negation_anchored_and_dir_only(
        tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".gitignore",
           "*.log\n"
           "!keep.log\n"
           "/root_only.txt\n"
           "ignored_dir/\n"
           "data/*\n"
           "!data/keep.txt\n")
    for rel in ["a.log", "keep.log", "sub/b.log", "sub/keep.log",
                "root_only.txt", "sub/root_only.txt",
                "ignored_dir/x.txt", "sub/ignored_dir/y.txt",
                "data/drop.txt", "data/keep.txt", "ok.txt"]:
        _write(tmp_path, rel)
    # A file (not directory) named like a dir-only pattern stays visible.
    _write(tmp_path, "other/ignored_dir")
    found = set(_lines(glob_files("**")))
    assert "a.log" not in found and "sub/b.log" not in found
    assert "keep.log" in found and "sub/keep.log" in found  # negation
    assert "root_only.txt" not in found                     # anchored
    assert "sub/root_only.txt" in found
    assert "ignored_dir/x.txt" not in found                 # dir-only
    assert "sub/ignored_dir/y.txt" not in found
    assert "other/ignored_dir" in found
    assert "data/drop.txt" not in found
    assert "data/keep.txt" in found                         # re-included
    assert "ok.txt" in found
    # Grep respects the same rules.
    out = grep_search("needle")
    assert "keep.log" in out and "a.log" not in out
    assert "ignored_dir/x.txt" not in out


def test_nested_gitignore_applies_only_below_its_directory(
        tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "sub/.gitignore", "skip.txt\n/local.txt\n")
    for rel in ["skip.txt", "sub/skip.txt", "sub/local.txt",
                "sub/deep/local.txt", "sub/deep/skip.txt", "sub/keep.txt"]:
        _write(tmp_path, rel)
    found = set(_lines(glob_files("**/*.txt")))
    assert "skip.txt" in found
    assert "sub/skip.txt" not in found
    assert "sub/deep/skip.txt" not in found
    assert "sub/local.txt" not in found       # anchored to sub/
    assert "sub/deep/local.txt" in found
    assert "sub/keep.txt" in found


def test_gitignore_whitelist_idiom_and_excluded_parent(
        tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".gitignore", "*\n!*/\n!*.py\n")
    for rel in ["a.py", "b.txt", "sub/c.py", "sub/d.txt"]:
        _write(tmp_path, rel)
    assert set(_lines(glob_files("**"))) == {"a.py", "sub/c.py"}

    _write(tmp_path, ".gitignore", "ignored/\n!ignored/keep.txt\n")
    _write(tmp_path, "ignored/keep.txt")
    # Git cannot re-include a file under an excluded directory.
    assert "ignored/keep.txt" not in _lines(glob_files("**"))
    # A malformed character class matches nothing instead of crashing.
    assert glob_files("[z-a].py") == "(no matches)"


# --------------------------------------------------------------------------
# Grep file pattern applies to the full relative path
# --------------------------------------------------------------------------

def test_grep_pattern_matches_full_relative_path(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    for rel in ["util.py", "src/util.py", "src/nested/util.py",
                "sub/util.py", "src/other.py"]:
        _write(tmp_path, rel)
    out = grep_search("needle", glob="src/*.py")
    assert "src/util.py:1:" in out and "src/other.py:1:" in out
    assert "src/nested/util.py" not in out    # '*' does not cross '/'
    assert "sub/util.py" not in out
    assert "\nutil.py" not in "\n" + out
    out = grep_search("needle", glob="**/util.py")
    assert "util.py:1:" in out                # root file included
    assert "src/nested/util.py:1:" in out
    assert "src/other.py" not in out
    # A pattern without '/' still matches the basename at any depth.
    out = grep_search("needle", glob="*.py")
    assert "src/nested/util.py:1:" in out and "sub/util.py:1:" in out
    assert grep_search("needle", glob="../*.py") == "(no matches)"


# --------------------------------------------------------------------------
# Sensitive files and symlinks never leak
# --------------------------------------------------------------------------

def test_sensitive_files_excluded_from_glob_and_grep(
        tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    for rel in [".env", ".env.local", "key.pem", "cert.key",
                ".ssh/id_rsa", "config.py"]:
        _write(tmp_path, rel, "TOKEN=abc\n")
    found = _lines(glob_files("**"))
    assert found == ["config.py"]
    out = grep_search("TOKEN")
    assert "config.py:1:" in out
    for leaked in [".env", "key.pem", "cert.key", "id_rsa"]:
        assert leaked not in out


def test_symlinks_do_not_escape_project(tmp_path, monkeypatch, mode):
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    (outside / "secret.txt").write_text("needle outside\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    _write(project, "inside.txt")
    try:
        os.symlink(outside, project / "linkdir")
        os.symlink(outside / "secret.txt", project / "linkfile.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    monkeypatch.chdir(project)
    found = _lines(glob_files("**"))
    assert "inside.txt" in found
    assert not any("link" in rel or "secret" in rel for rel in found)
    out = grep_search("needle")
    assert "inside.txt:1:" in out
    assert "outside" not in out and "link" not in out


# --------------------------------------------------------------------------
# Regex timeout protection
# --------------------------------------------------------------------------

def test_pathological_regex_times_out_with_partial_results(
        tmp_path, monkeypatch):
    # Internal matcher: a single line that backtracks catastrophically
    # must be killed at the deadline, not hang the caller.
    monkeypatch.setattr(search.shutil, "which", lambda name: None)
    monkeypatch.setattr(search, "GREP_TIMEOUT_S", 0.5)
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "a_first.txt", "needle\n")
    _write(tmp_path, "b_slow.txt", "a" * 40 + "!\n")
    start = time.monotonic()
    out = grep_search(r"(a+)+$|needle")
    elapsed = time.monotonic() - start
    assert elapsed < 5, f"grep took {elapsed:.1f}s (regex was not bounded)"
    assert "a_first.txt:1: needle" in out     # partial results kept
    assert "timed out" in out


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not on PATH")
def test_pathological_regex_is_fast_with_ripgrep(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "a_first.txt", "needle\n")
    _write(tmp_path, "b_slow.txt", "a" * 40 + "!\n")
    start = time.monotonic()
    out = grep_search(r"(a+)+$|needle")
    assert time.monotonic() - start < 5
    assert "a_first.txt:1: needle" in out
    assert "timed out" not in out


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not on PATH")
def test_python_only_regex_falls_back_from_ripgrep(tmp_path, monkeypatch):
    # Look-ahead is valid Python regex but unsupported by ripgrep's
    # engine; the search must still work via the internal matcher.
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "a.txt", "needle\nneedlex\n")
    out = grep_search(r"needle(?=x)")
    assert "a.txt:2: needlex" in out
    assert "a.txt:1:" not in out
