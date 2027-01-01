"""Security & durability regression tests."""
import json
import os
import threading
from types import SimpleNamespace

import pytest

from devagent import agent, webui
from devagent.context import budget, compact as compact_mod
from devagent.tools.permissions import Decision, always_key, classify
from devagent.tools.search import glob_files, grep_search


class FakeFunction:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class FakeCall:
    def __init__(self, name, arguments, call_id):
        self.id = call_id
        self.type = "function"
        self.function = FakeFunction(name, arguments)


class FakeMessage:
    def __init__(self, content=None, tool_calls=None):
        self.role = "assistant"
        self.content = content
        self.tool_calls = tool_calls

    def model_dump(self, exclude_none=False):
        d = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            d["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.function.name,
                              "arguments": c.function.arguments}}
                for c in self.tool_calls]
        if exclude_none:
            d = {k: v for k, v in d.items() if v is not None}
        return d


def _call(name, args, call_id="c1"):
    return FakeCall(name, json.dumps(args), call_id)


def _client(script, finish="stop", usage=None):
    completions = SimpleNamespace(calls=[])

    def create(**kwargs):
        completions.calls.append(kwargs)
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(
            choices=[SimpleNamespace(message=item, finish_reason=finish)],
            usage=usage)

    completions.create = create
    return SimpleNamespace(
        chat=SimpleNamespace(completions=completions))


@pytest.fixture(autouse=True)
def _clean():
    agent.clear_allowlist()
    budget.reset_calibration()
    compact_mod._failures = 0
    yield
    agent.clear_allowlist()
    budget.reset_calibration()
    compact_mod._failures = 0


# 1. Path boundary -------------------------------------------------------

def test_outside_read_asks_and_outside_secret_denied(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    outside = tmp_path.parent / "outside.txt"
    assert classify("read_file", {"path": str(outside)}, set())[0] == Decision.ASK
    ssh = os.path.expanduser("~/.ssh/id_rsa")
    assert classify("read_file", {"path": ssh}, set())[0] == Decision.DENY
    assert classify("read_file", {"path": "../x.txt"}, set())[0] == Decision.ASK


def test_symlink_escaping_project_asks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path.parent / "secret-target.txt"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert classify("read_file", {"path": "link.txt"}, set())[0] == Decision.ASK


def test_env_inside_project_asks_every_time_never_always(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    decision, why = classify("edit_file", {"path": ".env"}, {"edit_file:project"})
    assert decision == Decision.ASK
    assert "sensitive" in why
    assert always_key("edit_file", {"path": ".env"}) is None
    assert always_key("read_file", {"path": ".env"}) is None
    asked = []
    agent.dispatch(_call("read_file", {"path": ".env"}),
                   lambda *a: asked.append(a) or "always")
    assert asked  # asked despite answering always
    assert agent.ALLOWLIST == set()  # and nothing was remembered


def test_search_skips_sensitive_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("TOKEN=abc\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("TOKEN=abc\n", encoding="utf-8")
    assert ".env" not in glob_files("*")
    out = grep_search("TOKEN")
    assert "a.py" in out and ".env" not in out


# 2/3. Always-allow scoping ----------------------------------------------

def test_shell_always_prefix_metachars_interpreter():
    assert always_key("run_bash", {"command": "git status"}) == \
        "run_bash:prefix:git status"
    assert classify("run_bash", {"command": "git clean -fdx"},
                    {"run_bash:prefix:git status"})[0] == Decision.DENY
    assert always_key("run_bash", {"command": "npm test; rm -rf ."}) is None
    assert always_key("run_bash", {"command": "npm test && echo x"}) is None
    assert always_key("run_bash", {"command": "python3 script.py"}) is None
    assert always_key("run_bash", {"command": "node app.js"}) is None
    assert classify("run_bash", {"command": "npm test; echo hi"},
                    {"run_bash:prefix:npm test"})[0] == Decision.ASK


def test_write_always_scoped_to_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert always_key("write_file", {"path": "a.txt"}) == "write_file:project"
    assert always_key("write_file", {"path": "../a.txt"}) is None
    assert classify("write_file", {"path": "../a.txt"},
                    {"write_file:project"})[0] == Decision.ASK


# 5/7/8. Loop durability --------------------------------------------------

def test_interrupt_repairs_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    script = [FakeMessage(tool_calls=[
        _call("read_file", {"path": "a.txt"}, "c1"),
        _call("read_file", {"path": "b.txt"}, "c2")])]
    monkeypatch.setattr(agent, "client", _client(script))
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")

    def boom(path=None, **kw):
        raise KeyboardInterrupt

    monkeypatch.setitem(agent.TOOLS, "read_file", boom)
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "go"}]
    with pytest.raises(KeyboardInterrupt):
        agent.run_agent(messages, lambda *a: "yes")
    tool_results = [m for m in messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_results] == ["c1", "c2"]
    assert all("قطع شد" in m["content"] for m in tool_results)


def test_finish_reason_length_is_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "client",
                        _client([FakeMessage(content="partial")],
                                finish="length"))
    out = agent.run_agent(
        [{"role": "system", "content": "S"},
         {"role": "user", "content": "go"}], lambda *a: "yes")
    assert out.startswith("[error:")
    assert "truncated" in out


def test_empty_response_is_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "client", _client([FakeMessage(content="")]))
    out = agent.run_agent(
        [{"role": "system", "content": "S"},
         {"role": "user", "content": "go"}], lambda *a: "yes")
    assert out.startswith("[error:")


def test_plan_mode_removes_mutating_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = _client([FakeMessage(content="plan")])
    monkeypatch.setattr(agent, "client", fake)
    agent.run_agent([{"role": "system", "content": "S"},
                     {"role": "user", "content": "go"}],
                    lambda *a: "yes", mode="plan")
    names = [t["function"]["name"]
             for t in fake.chat.completions.calls[0]["tools"]]
    assert names == ["read_file", "background_list", "background_output",
                     "glob_files", "web_fetch", "web_search", "task", "skill", "grep_search"]
    # defense in depth: dispatch also refuses
    out = agent.dispatch(
        _call("write_file", {"path": "a.txt", "content": "x"}),
        lambda *a: "yes", mode="review")
    assert "not available in review mode" in out


def test_stop_event_interrupts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    stop = threading.Event()
    stop.set()
    with pytest.raises(agent.AgentStopped):
        agent.run_agent([{"role": "system", "content": "S"},
                         {"role": "user", "content": "go"}],
                        lambda *a: "yes", stop_event=stop)


# 6. Context --------------------------------------------------------------

def test_tool_call_arguments_counted():
    msgs = [{"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "function": {"name": "write_file",
                                  "arguments": "x" * 4000}}]}]
    assert budget.count_messages(msgs) >= 1000


def test_calibration_from_usage():
    budget.calibrate(1000, 2000)
    # Gentle calibration: one report moves the factor only slightly,
    # so displayed segment numbers do not visibly shrink between turns.
    assert budget.count_messages(
        [{"role": "user", "content": "x" * 400}]) == 106


def test_overflow_compacts_and_retries_once(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    history = [{"role": "user", "content": f"u{i}"} for i in range(10)]
    messages = [{"role": "system", "content": "S"}, *history]
    fake = _client([Exception("context_length_exceeded"),
                    FakeMessage(content="ok")])
    monkeypatch.setattr(agent, "client", fake)
    monkeypatch.setattr(compact_mod, "client",
                        _client([FakeMessage(content="SUMMARY")]))
    out = agent.run_agent(messages, lambda *a: "yes")
    assert out == "ok"
    assert any("SUMMARY" in str(m.get("content")) for m in messages)


def test_empty_summary_rejected_and_breaker(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(compact_mod, "client",
                        _client([FakeMessage(content="")]))
    msgs = [{"role": "system", "content": "S"}] + [
        {"role": "user", "content": "x" * 40000} for _ in range(10)]
    with pytest.raises(ValueError):
        compact_mod.maybe_compact(msgs)
    assert compact_mod._failures == 1


# 4/9. Web server ----------------------------------------------------------

def test_web_token_and_host_required(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    server, session = webui.create_server(
        str(tmp_path), host="127.0.0.1", port=0, prefetch=False,
        state_dir=str(tmp_path / "state"), token="test-token")
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    import http.client
    port = server.server_address[1]
    try:
        def req(path, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            resp.read()
            conn.close()
            return resp.status
        assert req("/api/state") == 401
        assert req("/api/state", {"X-Devagent-Token": "wrong"}) == 401
        assert req("/api/state", {"X-Devagent-Token": "test-token"}) == 200
        assert req("/?token=test-token") == 200
        assert req("/api/state", {"X-Devagent-Token": "test-token",
                                  "Host": "evil.example"}) == 403
    finally:
        server.shutdown()
        session.close()
        server.server_close()
        thread.join(timeout=3)


def test_permission_timeout_auto_denies(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session = webui.AgentSession(str(tmp_path), prefetch=False,
                                 state_dir=str(tmp_path / "state"))
    session.permission_timeout = 0.2
    try:
        assert session.ask_user("write_file", {"path": "a.txt"}, "why") == "no"
    finally:
        session.close()


def test_stop_and_revoke_allowlist(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session = webui.AgentSession(str(tmp_path), prefetch=False,
                                 state_dir=str(tmp_path / "state"))
    try:
        agent.ALLOWLIST.add("write_file:project")
        assert session.revoke_allowlist("write_file:project") == []
        assert session.stop_turn() is True
        assert session.stop_event.is_set()
    finally:
        session.close()
