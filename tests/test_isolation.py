import json
import os
import subprocess
import threading
from types import SimpleNamespace

from devagent import agent, isolation
from devagent.checkpoints import CheckpointManager, CheckpointStore
from devagent.tools.paths import project_root


def _call(name, args, call_id):
    return SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _msg(content=None, tool_calls=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content=content, tool_calls=tool_calls),
            finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5,
                              total_tokens=15))


class RoutingClient:
    def __init__(self, handler):
        self.handler = handler
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        return self.handler(kwargs["messages"], kwargs.get("tools") or [])


def _text(messages):
    return "\n".join(str(m.get("content") or "") for m in messages)


def _is_sub(messages):
    return "Subagent assignment" in _text(messages)


def _run(handler, tmp_path, monkeypatch, events=None, checkpoint_manager=None):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "client", RoutingClient(handler))
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "MAIN request"}]
    answer = agent.run_agent(
        messages, lambda *a: "yes", checkpoint_manager=checkpoint_manager,
        on_event=(lambda k, d: events.append((k, d)))
        if events is not None else None)
    return answer, messages


def _writer_handler(assignments, barrier=None, main_assert=None):
    """assignments: marker -> (filename, content). Each general subagent
    writes its file, optionally waits at the barrier, then reports."""
    state = {"main": 0}
    counts = {}
    lock = threading.Lock()

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages):
            for marker, (fname, content) in assignments.items():
                if marker in text:
                    with lock:
                        counts[marker] = counts.get(marker, 0) + 1
                        n = counts[marker]
                    if n == 1:
                        return _msg(tool_calls=[_call("read_file", {
                            "path": fname}, "s0")])
                    if n == 2:
                        return _msg(tool_calls=[_call("write_file", {
                            "path": fname, "content": content}, "s1")])
                    if barrier is not None:
                        barrier.wait(timeout=10)
                    return _msg(content=f"wrote {fname}")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[
                _call("task", {"task": marker, "subagent_type": "general"},
                      f"t{i}")
                for i, marker in enumerate(assignments)])
        if main_assert is not None:
            main_assert(text)
        return _msg(content="done")

    return handler


def test_parallel_writers_different_files_merge(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("old a\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("old b\n", encoding="utf-8")
    events = []
    handler = _writer_handler(
        {"SUBTASK-A": ("a.txt", "new a\n"),
         "SUBTASK-B": ("b.txt", "new b\n")},
        barrier=threading.Barrier(2),
        main_assert=lambda text: (
            "merged into the main tree: a.txt" in text
            and "merged into the main tree: b.txt" in text))
    answer, _ = _run(handler, tmp_path, monkeypatch, events=events)
    assert answer == "done"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "new a\n"
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "new b\n"
    roots = [d["isolation_root"] for k, d in events
             if k == "subagent" and d.get("isolation_root")]
    assert len(roots) == 2 and len(set(roots)) == 2
    assert all(not os.path.exists(r) for r in roots)  # cleaned up


def test_parallel_writers_same_file_conflict_reported(tmp_path, monkeypatch):
    (tmp_path / "shared.txt").write_text("base\n", encoding="utf-8")
    seen = {}

    def check(text):
        seen["text"] = text

    handler = _writer_handler(
        {"SUBTASK-A": ("shared.txt", "from A\n"),
         "SUBTASK-B": ("shared.txt", "from B\n")},
        barrier=threading.Barrier(2), main_assert=check)
    answer, _ = _run(handler, tmp_path, monkeypatch)
    assert answer == "done"
    final = (tmp_path / "shared.txt").read_text(encoding="utf-8")
    assert final in ("from A\n", "from B\n")  # first merge wins
    assert "CONFLICTS not applied" in seen["text"]
    assert "shared.txt" in seen["text"]


def test_main_change_during_subagent_conflicts(tmp_path, monkeypatch):
    (tmp_path / "f.txt").write_text("base\n", encoding="utf-8")
    state = {"main": 0, "sub": 0}
    seen = {}

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages):
            state["sub"] += 1
            if state["sub"] == 1:
                return _msg(tool_calls=[_call("read_file", {
                    "path": "f.txt"}, "s0")])
            if state["sub"] == 2:
                return _msg(tool_calls=[_call("write_file", {
                    "path": "f.txt", "content": "subagent\n"}, "s1")])
            # The main tree moves on while the subagent works.
            (tmp_path / "f.txt").write_text("main meanwhile\n",
                                            encoding="utf-8")
            return _msg(content="wrote f.txt")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK f", "subagent_type": "general"}, "t1")])
        seen["text"] = text
        return _msg(content="done")

    answer, _ = _run(handler, tmp_path, monkeypatch)
    assert answer == "done"
    assert (tmp_path / "f.txt").read_text(
        encoding="utf-8") == "main meanwhile\n"  # never overwritten
    assert "CONFLICTS not applied" in seen["text"]


def test_non_git_copy_merge_delete_and_exclusions(tmp_path, monkeypatch):
    (tmp_path / "keep.txt").write_text("keep\n", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("gone\n", encoding="utf-8")
    events = []
    state = {"main": 0, "sub": 0}
    seen = {}

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages):
            state["sub"] += 1
            if state["sub"] == 1:
                return _msg(tool_calls=[
                    _call("write_file", {"path": "new.txt",
                                         "content": "new\n"}, "s1"),
                    _call("run_bash", {"command": "rm gone.txt && "
                                       "mkdir -p .venv && "
                                       "printf x > .venv/junk",
                                       "reason": "test deletion"}, "s2"),
                ])
            return _msg(content="created new, removed gone")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK copy", "subagent_type": "general"}, "t1")])
        seen["text"] = text
        return _msg(content="done")

    answer, _ = _run(handler, tmp_path, monkeypatch, events=events)
    assert answer == "done"
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert not (tmp_path / "gone.txt").exists()
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert not (tmp_path / ".venv").exists()  # excluded dir never merges
    kinds = [d.get("isolation") for k, d in events if k == "subagent"]
    assert "copy" in kinds
    assert "[isolation merge: copy]" in seen["text"]


def test_git_worktree_sees_dirty_tree_and_cleans_up(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    (tmp_path / "a.txt").write_text("committed\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "init")
    (tmp_path / "a.txt").write_text("dirty\n", encoding="utf-8")
    (tmp_path / "untracked.txt").write_text("u\n", encoding="utf-8")

    events = []
    state = {"main": 0, "sub": 0}

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages):
            state["sub"] += 1
            if state["sub"] == 1:
                return _msg(tool_calls=[
                    _call("read_file", {"path": "a.txt"}, "s1"),
                    _call("read_file", {"path": "untracked.txt"}, "s2"),
                ])
            assert "dirty" in text and "committed" not in text
            if state["sub"] == 2:
                return _msg(tool_calls=[_call("write_file", {
                    "path": "b.txt", "content": "from sub\n"}, "s3")])
            return _msg(content="wrote b")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK git", "subagent_type": "general"}, "t1")])
        return _msg(content="done")

    answer, _ = _run(handler, tmp_path, monkeypatch, events=events)
    assert answer == "done"
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "from sub\n"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "dirty\n"
    kinds = [d.get("isolation") for k, d in events if k == "subagent"]
    assert "git worktree" in kinds
    roots = [d["isolation_root"] for k, d in events
             if k == "subagent" and d.get("isolation_root")]
    assert roots and all(not os.path.exists(r) for r in roots)
    listed = subprocess.run(
        ["git", "-C", str(tmp_path), "worktree", "list"],
        capture_output=True, text=True).stdout.strip().splitlines()
    assert len(listed) == 1  # only the main worktree remains


def test_failed_subagent_leaves_main_untouched(tmp_path, monkeypatch):
    (tmp_path / "f.txt").write_text("base\n", encoding="utf-8")
    events = []
    state = {"main": 0, "sub": 0}
    seen = {}

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages):
            state["sub"] += 1
            if state["sub"] == 1:
                return _msg(tool_calls=[_call("read_file", {
                    "path": "f.txt"}, "s0")])
            if state["sub"] == 2:
                return _msg(tool_calls=[_call("write_file", {
                    "path": "f.txt", "content": "changed\n"}, "s1")])
            raise RuntimeError("provider down")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK fail", "subagent_type": "general"}, "t1")])
        seen["text"] = text
        return _msg(content="recovered")

    answer, _ = _run(handler, tmp_path, monkeypatch, events=events)
    assert answer == "recovered"
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "base\n"
    assert "isolated changes were discarded" in seen["text"]
    roots = [d["isolation_root"] for k, d in events
             if k == "subagent" and d.get("isolation_root")]
    assert roots and all(not os.path.exists(r) for r in roots)


def test_explore_stays_in_main_tree(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    events = []
    state = {"main": 0, "sub": 0}

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages):
            assert project_root() == str(tmp_path)  # no isolation
            state["sub"] += 1
            if state["sub"] == 1:
                return _msg(tool_calls=[_call("read_file",
                                              {"path": "a.txt"}, "s1")])
            return _msg(content="a says hello")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK read", "subagent_type": "explore"}, "t1")])
        return _msg(content="done")

    answer, _ = _run(handler, tmp_path, monkeypatch, events=events)
    assert answer == "done"
    assert all(not d.get("isolation_root")
               for k, d in events if k == "subagent")


def test_merged_files_are_checkpointed(tmp_path, monkeypatch):
    (tmp_path / "f.txt").write_text("base\n", encoding="utf-8")
    store = CheckpointStore(str(tmp_path / "state"), str(tmp_path), "s1")
    manager = CheckpointManager(store, label="turn")
    handler = _writer_handler({"SUBTASK-A": ("f.txt", "merged\n")})
    answer, _ = _run(handler, tmp_path, monkeypatch,
                     checkpoint_manager=manager)
    assert answer == "done"
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "merged\n"
    listed = store.list()
    assert listed and [f["path"] for f in listed[0]["files"]] == ["f.txt"]
    report = store.rollback()
    assert report["restored"] == ["f.txt"]
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "base\n"


def test_oversized_project_fails_cleanly(tmp_path, monkeypatch):
    (tmp_path / "big.bin").write_bytes(b"x" * 100)
    monkeypatch.setattr(isolation, "MAX_ISOLATION_BYTES", 10)
    state = {"main": 0}
    seen = {}

    def handler(messages, tools):
        if _is_sub(messages):
            raise AssertionError("subagent must not start")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK big", "subagent_type": "general"}, "t1")])
        seen["text"] = _text(messages)
        return _msg(content="done")

    answer, _ = _run(handler, tmp_path, monkeypatch)
    assert answer == "done"
    assert "too large for an isolated subagent copy" in seen["text"]
    assert (tmp_path / "big.bin").read_bytes() == b"x" * 100


def test_isolation_from_repo_subdir_merges_repo_wide(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.txt").write_text("a\n", encoding="utf-8")
    (tmp_path / "top.txt").write_text("top\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "init")
    iso = isolation.create_isolation(str(tmp_path / "pkg"))
    try:
        assert iso.kind == "git worktree"
        assert iso.work_root.endswith(os.path.join("tree", "pkg"))
        (tmp_path / "pkg" / "a.txt").exists()
        with open(os.path.join(iso.work_root, "a.txt"), "w",
                  encoding="utf-8") as f:
            f.write("a2\n")
        with open(os.path.join(os.path.dirname(iso.work_root),
                               "top.txt"), "w", encoding="utf-8") as f:
            f.write("top2\n")
        result = iso.merge()
    finally:
        assert iso.cleanup()
    assert sorted(result["merged"]) == ["pkg/a.txt", "top.txt"]
    assert (tmp_path / "pkg" / "a.txt").read_text(
        encoding="utf-8") == "a2\n"
    assert (tmp_path / "top.txt").read_text(encoding="utf-8") == "top2\n"


def test_symlink_change_merges(tmp_path):
    (tmp_path / "target.txt").write_text("t\n", encoding="utf-8")
    iso = isolation.create_isolation(str(tmp_path))
    try:
        os.symlink("target.txt", os.path.join(iso.work_root, "link.txt"))
        result = iso.merge()
    finally:
        assert iso.cleanup()
    assert result["merged"] == ["link.txt"]
    assert os.readlink(tmp_path / "link.txt") == "target.txt"


def test_background_process_in_isolation_stopped_on_cleanup(tmp_path):
    from devagent.tools.background import MANAGER
    from devagent.tools.paths import project_root_override

    iso = isolation.create_isolation(str(tmp_path))
    with project_root_override(iso.work_root):
        started = MANAGER.start(
            "python3 -c \"import time; time.sleep(30)\"",
            reason="isolation test")
    assert "running" in started
    assert iso.cleanup()
    entries = [e for e in MANAGER.entries()
               if e["cwd"] == iso.work_root]
    assert entries and not entries[0]["running"]
