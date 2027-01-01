import json
import threading
import time
from types import SimpleNamespace

import pytest

from devagent import agent, cli, webstore, webui


def _call(name, args, call_id):
    return SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _msg(content=None, tool_calls=None, usage=(10, 5)):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content=content, tool_calls=tool_calls),
            finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=usage[0],
                              completion_tokens=usage[1],
                              total_tokens=usage[0] + usage[1]))


class RoutingClient:
    """Fake model routed by markers in the conversation, thread-safe.

    handler(messages, tools) -> response namespace. Records every call.
    """

    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.lock = threading.Lock()
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        with self.lock:
            self.calls.append(kwargs)
        return self.handler(kwargs["messages"], kwargs.get("tools") or [])


def _text(messages):
    return "\n".join(str(m.get("content") or "") for m in messages)


def _is_sub(messages):
    return "Subagent assignment" in _text(messages)


def _tool_names(tools):
    return [t["function"]["name"] for t in tools]


def _run(handler, tmp_path, monkeypatch, mode="build", ask=None,
         usage_out=None, events=None, stop_event=None,
         max_parallel_subagents=4):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "client", RoutingClient(handler))
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "MAIN request"}]
    answer = agent.run_agent(
        messages, ask or (lambda *a: "yes"), mode=mode,
        usage_out=usage_out, stop_event=stop_event,
        max_parallel_subagents=max_parallel_subagents,
        on_event=(lambda k, d: events.append((k, d))) if events is not None
        else None)
    return answer, messages


def test_delegation_explore_report_and_usage(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("hello sub\n", encoding="utf-8")
    state = {"main": 0, "sub": 0}

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages) and "SUBTASK read a" in text:
            assert "task" not in _tool_names(tools)  # no nesting
            assert "write_file" not in _tool_names(tools)  # explore
            state["sub"] += 1
            if state["sub"] == 1:
                return _msg(tool_calls=[_call("read_file", {"path": "a.txt"}, "s1")],
                            usage=(100, 10))
            assert "hello sub" in text
            return _msg(content="a.txt says hello sub", usage=(120, 20))
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK read a", "subagent_type": "explore"}, "t1")],
                usage=(50, 5))
        assert "[subagent explore report]" in text
        assert "a.txt says hello sub" in text
        return _msg(content="done", usage=(60, 6))

    usage, events = {}, []
    answer, _ = _run(handler, tmp_path, monkeypatch, usage_out=usage,
                     events=events)
    assert answer == "done"
    # main (50+5, 60+6) + subagent (100+10, 120+20), exact provider usage
    assert usage == {"prompt_tokens": 330, "completion_tokens": 41,
                     "total_tokens": 371}
    kinds = [(k, d.get("status")) for k, d in events if k == "subagent"]
    assert ("subagent", "running") in kinds
    assert ("subagent", "done") in kinds


def test_parallel_task_calls_run_concurrently(tmp_path, monkeypatch):
    barrier = threading.Barrier(2)
    state = {"main": 0}

    def handler(messages, tools):
        text = _text(messages)
        for marker in ("SUBTASK-A", "SUBTASK-B"):
            if _is_sub(messages) and marker in text:
                # Both subagents must be inside the model call at once;
                # a serial implementation times out here.
                barrier.wait(timeout=10)
                return _msg(content=f"report {marker}")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[
                _call("task", {"task": "SUBTASK-A", "subagent_type": "explore"}, "t1"),
                _call("task", {"task": "SUBTASK-B", "subagent_type": "explore"}, "t2"),
            ])
        assert "report SUBTASK-A" in text and "report SUBTASK-B" in text
        return _msg(content="both done")

    answer, messages = _run(handler, tmp_path, monkeypatch)
    assert answer == "both done"
    results = [m["content"] for m in messages if m["role"] == "tool"]
    assert "SUBTASK-A" in results[0] and "SUBTASK-B" in results[1]


def test_explore_write_denied_and_plan_general_denied(tmp_path, monkeypatch):
    state = {"main": 0, "sub": 0}

    def handler(messages, tools):
        text = _text(messages)
        if _is_sub(messages) and "SUBTASK try write" in text:
            state["sub"] += 1
            if state["sub"] == 1:
                return _msg(tool_calls=[_call("write_file", {
                    "path": "x.txt", "content": "no"}, "s1")])
            assert "not available in plan mode" in text
            return _msg(content="could not write")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[
                _call("task", {"task": "SUBTASK try write",
                               "subagent_type": "explore"}, "t1"),
                _call("task", {"task": "SUBTASK general",
                               "subagent_type": "general"}, "t2"),
            ])
        assert "only explore subagents run in plan mode" in text
        return _msg(content="ok")

    answer, _ = _run(handler, tmp_path, monkeypatch, mode="plan")
    assert answer == "ok"
    assert not (tmp_path / "x.txt").exists()


def test_no_nested_dispatch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    call = _call("task", {"task": "x", "subagent_type": "explore"}, "t1")
    result = agent.dispatch(call, lambda *a: "yes", depth=1)
    assert "cannot delegate further" in result


def test_permission_prompts_serialized(tmp_path, monkeypatch):
    state = {"main": 0}
    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    def ask(tool, args, why, meta=None):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(0.05)
        with lock:
            active["now"] -= 1
        return "yes"

    def handler(messages, tools):
        text = _text(messages)
        for marker, fname in (("SUBTASK-W1", "w1.txt"), ("SUBTASK-W2", "w2.txt")):
            if _is_sub(messages) and marker in text:
                if fname in text and "wrote" in text:
                    return _msg(content=f"wrote {fname}")
                return _msg(tool_calls=[_call("write_file", {
                    "path": fname, "content": "x"}, "s1")])
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[
                _call("task", {"task": "SUBTASK-W1", "subagent_type": "general"}, "t1"),
                _call("task", {"task": "SUBTASK-W2", "subagent_type": "general"}, "t2"),
            ])
        return _msg(content="done")

    answer, _ = _run(handler, tmp_path, monkeypatch, ask=ask)
    assert answer == "done"
    assert active["max"] == 1
    assert (tmp_path / "w1.txt").exists() and (tmp_path / "w2.txt").exists()


def test_subagent_error_is_tool_error_not_fatal(tmp_path, monkeypatch):
    state = {"main": 0}

    def handler(messages, tools):
        if _is_sub(messages) and "SUBTASK boom" in _text(messages):
            raise RuntimeError("provider down")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[_call("task", {
                "task": "SUBTASK boom", "subagent_type": "explore"}, "t1")])
        assert "subagent (explore) failed" in _text(messages)
        return _msg(content="recovered")

    answer, _ = _run(handler, tmp_path, monkeypatch)
    assert answer == "recovered"


def test_stop_propagates_and_repairs_history(tmp_path, monkeypatch):
    stop = threading.Event()
    state = {"main": 0}

    def handler(messages, tools):
        if _is_sub(messages) and "SUBTASK stop" in _text(messages):
            stop.set()
            return _msg(tool_calls=[_call("read_file", {"path": "a.txt"}, "s1")])
        state["main"] += 1
        return _msg(tool_calls=[_call("task", {
            "task": "SUBTASK stop", "subagent_type": "explore"}, "t1")])

    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "client", RoutingClient(handler))
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "MAIN"}]
    with pytest.raises(agent.AgentStopped):
        agent.run_agent(messages, lambda *a: "yes", stop_event=stop)
    tool_results = [m for m in messages if m["role"] == "tool"]
    assert tool_results and "interrupted" in tool_results[-1]["content"]


def test_web_subagent_card_fields(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session = webui.AgentSession(str(tmp_path), prefetch=False)
    session._on_agent_event("tool_call", {
        "call_id": "t1", "name": "task",
        "args": {"task": "look", "subagent_type": "explore"},
        "decision": "allow", "reason": "delegate"})
    session._on_agent_event("subagent", {
        "call_id": "t1", "subagent_type": "explore", "task": "look",
        "status": "running", "detail": "grep_search"})
    item = session.timeline[-1]
    assert item["name"] == "task"
    assert item["subagent_type"] == "explore"
    assert item["subagent_status"] == "running"
    assert item["subagent_detail"] == "grep_search"
    from pathlib import Path
    app_js = (Path(webui.__file__).parent / "web" / "app.js").read_text(
        encoding="utf-8")
    assert "گزارش زیرایجنت" in app_js
    assert 'task: "زیرایجنت"' in app_js


def test_parallel_limit_is_honored(tmp_path, monkeypatch):
    state = {"main": 0, "now": 0, "max": 0}
    lock = threading.Lock()

    def handler(messages, tools):
        if _is_sub(messages):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(0.08)
            with lock:
                state["now"] -= 1
            return _msg(content="report")
        state["main"] += 1
        if state["main"] == 1:
            return _msg(tool_calls=[
                _call("task", {"task": f"SUBTASK-{i}",
                               "subagent_type": "explore"}, f"t{i}")
                for i in range(3)])
        return _msg(content="done")

    answer, _ = _run(handler, tmp_path, monkeypatch,
                     max_parallel_subagents=2)
    assert answer == "done"
    assert state["max"] == 2
    with pytest.raises(ValueError):
        _run(handler, tmp_path, monkeypatch, max_parallel_subagents=0)
    with pytest.raises(ValueError):
        _run(handler, tmp_path, monkeypatch, max_parallel_subagents=11)


def test_max_parallel_setting_validation_and_preservation(tmp_path):
    state = str(tmp_path / "state")
    assert webstore.load_settings(state)["max_parallel_subagents"] == 4
    saved = webstore.set_max_parallel_subagents(state, 7)
    assert saved["max_parallel_subagents"] == 7
    for bad in (0, 11, 2.5, "3", True, None):
        with pytest.raises(ValueError):
            webstore.set_max_parallel_subagents(state, bad)
    # Provider and legacy saves preserve the general setting.
    saved = webstore.upsert_provider(state, {
        "name": "Alpha", "base_url": "https://alpha.test/v1",
        "model": "m1", "api_key": "sk-alpha"})
    assert saved["max_parallel_subagents"] == 7
    saved = webstore.save_settings(state, {"model": "m2"})
    assert saved["max_parallel_subagents"] == 7
    # A hand-edited invalid value falls back to the default on load.
    raw = json.loads((tmp_path / "state" / "settings.json").read_text(
        encoding="utf-8"))
    raw["max_parallel_subagents"] = 99
    (tmp_path / "state" / "settings.json").write_text(
        json.dumps(raw), encoding="utf-8")
    assert webstore.load_settings(state)["max_parallel_subagents"] == 4


def test_settings_payload_and_save_max_parallel(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = str(tmp_path / "state")
    session = webui.AgentSession(str(tmp_path), prefetch=False,
                                 state_dir=state)
    try:
        assert session.settings_info()["settings"][
            "max_parallel_subagents"] == 4
        result = session.update_max_parallel_subagents(6)
        assert result["settings"]["max_parallel_subagents"] == 6
        assert webstore.load_settings(state)["max_parallel_subagents"] == 6
        with pytest.raises(ValueError):
            session.update_max_parallel_subagents(0)
        with pytest.raises(ValueError):
            session.update_max_parallel_subagents("6")
    finally:
        session.close()
    from pathlib import Path
    root = Path(webui.STATIC_ROOT)
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    assert "حداکثر زیرایجنت موازی" in html
    assert 'id="maxParallelSubagents"' in html
    assert 'min="1" max="10"' in html
    assert "/api/settings/general" in js
    assert "max_parallel_subagents" in js


def test_web_turn_reads_max_parallel_setting(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = str(tmp_path / "state")
    webstore.set_max_parallel_subagents(state, 6)
    captured = {}

    def fake_run_agent(messages, ask_user, max_parallel_subagents=None,
                       **kwargs):
        captured["max_parallel_subagents"] = max_parallel_subagents
        captured.update(kwargs)
        return "ok"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    session = webui.AgentSession(str(tmp_path), prefetch=False,
                                 state_dir=state)
    try:
        session._run_turn(session.active_chat_id, "hi")
    finally:
        session.close()
    assert captured["max_parallel_subagents"] == 6


def test_cli_turn_reads_max_parallel_setting(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(state))
    monkeypatch.setenv("DEVAGENT_API_KEY", "sk-test")
    monkeypatch.setattr(cli.llm, "API_KEY", "sk-test")
    webstore.set_max_parallel_subagents(str(state), 7)
    captured = {}

    def fake_run_agent(messages, ask_user, **kwargs):
        captured.update(kwargs)
        return "ok"

    monkeypatch.setattr(cli, "run_agent", fake_run_agent)
    assert cli.main(["--cwd", str(tmp_path), "--no-prefetch",
                     "-p", "hi"]) == 0
    assert captured["max_parallel_subagents"] == 7
