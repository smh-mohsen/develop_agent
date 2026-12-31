import json
from types import SimpleNamespace

import pytest

from devagent import agent, cli, llm, webstore
from devagent.context.budget import reset_calibration
from devagent.usage import estimate_cost, format_usage


@pytest.fixture(autouse=True)
def _reset_calibration():
    reset_calibration()
    before = (llm.API_KEY, llm.BASE_URL, llm.MODEL)
    yield
    reset_calibration()
    llm.configure(api_key=before[0], base_url=before[1], model=before[2])


def _chunk(content=None, tool_calls=None, finish=None, usage=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(delta=delta, finish_reason=finish)
    return SimpleNamespace(choices=[choice], usage=usage)


def _usage(p, c):
    return SimpleNamespace(prompt_tokens=p, completion_tokens=c,
                           total_tokens=p + c)


class StreamingClient:
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.calls = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        script = self.scripts.pop(0)
        if isinstance(script, Exception):
            raise script
        return iter(script)


def test_streaming_text_and_usage(monkeypatch):
    chunks = [_chunk("Hel"), _chunk("lo"), _chunk(finish="stop",
                                                    usage=_usage(10, 5))]
    monkeypatch.setattr(agent, "client", StreamingClient([chunks]))
    seen, events, usage_out = [], [], {}
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "hi"}]
    answer = agent.run_agent(messages, lambda *a: "yes",
                             on_text=seen.append,
                             on_event=lambda k, d: events.append(k),
                             usage_out=usage_out)
    assert answer == "Hello"
    assert seen == ["Hel", "lo"]
    assert usage_out == {"prompt_tokens": 10, "completion_tokens": 5,
                         "total_tokens": 15}
    assert "text_delta" in events and "usage" in events
    assert messages[-1] == {"role": "assistant", "content": "Hello"}


def test_streaming_tool_call_deltas_assembled(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("data")
    tc1 = SimpleNamespace(index=0, id="c1", function=SimpleNamespace(
        name="read_", arguments='{"path": "a'))
    tc2 = SimpleNamespace(index=0, id=None, function=SimpleNamespace(
        name="file", arguments='.txt"}'))
    scripts = [
        [_chunk(tool_calls=[tc1]), _chunk(tool_calls=[tc2]),
         _chunk(finish="tool_calls", usage=_usage(20, 8))],
        [_chunk("done"), _chunk(finish="stop", usage=_usage(30, 2))],
    ]
    monkeypatch.setattr(agent, "client", StreamingClient(scripts))
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "read"}]
    usage_out = {}
    answer = agent.run_agent(messages, lambda *a: "yes", stream=True,
                             usage_out=usage_out)
    assert answer == "done"
    tool_msgs = [m for m in messages if m.get("role") == "tool"]
    assert "data" in tool_msgs[0]["content"]
    assert usage_out["total_tokens"] == 60


def test_streaming_rejected_falls_back(monkeypatch):
    plain = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content="plain", tool_calls=None),
        finish_reason="stop")], usage=_usage(3, 1))

    class Client:
        def __init__(self):
            self.calls = []
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            self.calls.append(kwargs)
            if kwargs.get("stream"):
                raise RuntimeError("streaming not supported")
            return plain

    client = Client()
    monkeypatch.setattr(agent, "client", client)
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "hi"}]
    assert agent.run_agent(messages, lambda *a: "yes",
                           on_text=lambda t: None) == "plain"
    assert len(client.calls) == 2


def _plain_client(plain_content, finish="stop"):
    plain = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=plain_content, tool_calls=None),
        finish_reason=finish)], usage=_usage(7, 2))

    class Client:
        def __init__(self):
            self.calls = []
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            self.calls.append(kwargs)
            if kwargs.get("stream"):
                # Reasoning-only / empty stream: no content deltas.
                return iter([_chunk(finish="stop", usage=_usage(10, 0))])
            return plain

    return Client()


def test_empty_stream_falls_back_to_plain_call(monkeypatch):
    client = _plain_client("plain answer")
    monkeypatch.setattr(agent, "client", client)
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "hi"}]
    usage_out = {}
    answer = agent.run_agent(messages, lambda *a: "yes", stream=True,
                             usage_out=usage_out)
    assert answer == "plain answer"
    assert len(client.calls) == 2
    assert usage_out == {"prompt_tokens": 17, "completion_tokens": 2,
                         "total_tokens": 19}


def test_empty_stream_and_plain_error_names_finish_reason(monkeypatch):
    client = _plain_client(None, finish="stop")
    monkeypatch.setattr(agent, "client", client)
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "hi"}]
    answer = agent.run_agent(messages, lambda *a: "yes", stream=True)
    assert "empty response" in answer
    assert "finish_reason=stop" in answer
    assert len(client.calls) == 2


def test_cost_only_when_priced():
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 500_000,
             "total_tokens": 1_500_000}
    assert estimate_cost(usage, {}) is None
    assert estimate_cost(usage, {"price_input_per_1m": 2,
                                 "price_output_per_1m": 4}) == 4.0
    assert "cost" not in format_usage(usage, {})
    assert "cost" in format_usage(usage, {"price_input_per_1m": 2,
                                          "price_output_per_1m": 4})


def test_shared_settings_and_sessions_roundtrip(tmp_path, monkeypatch):
    state = str(tmp_path / "state")
    webstore.save_settings(state, {"api_key": "sk-test", "model": "m1",
                                   "price_input_per_1m": 2})
    saved = webstore.load_settings(state)
    assert saved["model"] == "m1" and saved["price_input_per_1m"] == 2.0
    monkeypatch.setattr(llm, "API_KEY", None)
    webstore.apply_saved_settings(state)
    assert llm.API_KEY == "sk-test" and llm.MODEL == "m1"

    cwd = str(tmp_path / "proj")
    sessions = [{"id": "abc123", "title": "t", "updated_at": 1,
                 "messages": [{"role": "user", "content": "hi"}]}]
    webstore.save_sessions(state, cwd, sessions)
    assert webstore.load_sessions(state, cwd)[0]["id"] == "abc123"


def test_cli_model_switch_persists_and_sessions_list(tmp_path, monkeypatch,
                                                    capsys):
    state = tmp_path / "state"
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(state))
    monkeypatch.setenv("DEVAGENT_API_KEY", "sk-test")
    llm.configure(api_key="sk-test", model="old-model",
                  base_url=llm.DEFAULT_BASE_URL)
    inputs = iter(["/model new-model", "/model", "/usage", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    assert cli.main(["--cwd", str(tmp_path), "--no-prefetch"]) == 0
    out = capsys.readouterr().out
    assert "model switched to new-model" in out
    saved = webstore.load_settings(str(state))
    assert saved["model"] == "new-model"

    assert cli.main(["--cwd", str(tmp_path), "--sessions"]) == 0
    assert "no saved sessions" in capsys.readouterr().out
