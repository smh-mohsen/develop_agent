import copy
import json
from types import SimpleNamespace

import pytest

from mycode import agent
from mycode.tools.specs import TOOL_SPECS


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
                 "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in self.tool_calls
            ]
        if exclude_none:
            d = {k: v for k, v in d.items() if v is not None}
        return d


class FakeCompletions:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not self.script:
            raise AssertionError("model called more times than the test script allows")
        return SimpleNamespace(choices=[SimpleNamespace(message=self.script.pop(0))])


class FakeClient:
    def __init__(self, script):
        self.completions = FakeCompletions(script)
        self.chat = SimpleNamespace(completions=self.completions)


def _call(name, args, call_id):
    arguments = args if isinstance(args, str) else json.dumps(args)
    return FakeCall(name, arguments, call_id)


def _ok(result):
    assert not result.startswith("<tool_error>"), result
    return result


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------

def test_agent_loop_fixes_a_bug_with_read_edit_verify(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "utils.py").write_text(
        "import re\n\n"
        "def parse_duration(s):\n"
        "    total = 0\n"
        "    for value, unit in re.findall(r'(\\d+)([hms])', s):\n"
        "        total += int(value)\n"
        "    return total\n",
        encoding="utf-8",
    )
    script = [
        FakeMessage(tool_calls=[_call("read_file", {"path": "utils.py"}, "c1")]),
        FakeMessage(tool_calls=[
            _call("edit_file", {
                "path": "utils.py",
                "old_string": "        total += int(value)\n",
                "new_string": "        total += int(value) * {'h': 3600, 'm': 60, 's': 1}[unit]\n",
            }, "c2"),
            _call("run_bash", {"command": "python verify.py", "reason": "verify the fix"}, "c3"),
        ]),
        FakeMessage(content="Fixed parse_duration and verified it."),
    ]
    fake = FakeClient(script)
    monkeypatch.setattr(agent, "client", fake)
    (tmp_path / "verify.py").write_text(
        "from utils import parse_duration\nassert parse_duration('1h30m') == 5400\nprint('5400')\n",
        encoding="utf-8",
    )
    prompts = []

    def ask_user(tool, args, why):
        prompts.append((tool, args, why))
        return "yes"

    messages = [
        {"role": "system", "content": "SYSTEM"},
        {"role": "user", "content": "fix parse_duration in utils.py"},
    ]
    answer = agent.run_agent(messages, ask_user)

    assert answer == "Fixed parse_duration and verified it."
    assert "5400" in agent.TOOLS["run_bash"]("python verify.py")
    # edit and bash asked, read_file did not
    assert [p[0] for p in prompts] == ["edit_file", "run_bash"]
    assert prompts[0][1]["path"] == "utils.py"
    assert prompts[1][1]["command"] == "python verify.py"
    # every tool call got exactly one tool result, in order
    tool_results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    assert list(tool_results) == ["c1", "c2", "c3"]
    assert "    4|     total = 0" in tool_results["c1"]
    assert tool_results["c2"] == "edited utils.py"
    assert tool_results["c3"].startswith("exit code: 0\n") and "5400" in tool_results["c3"]

    # three API round trips, and the model saw the growing history + tool specs
    assert len(fake.completions.calls) == 3
    first, second, third = fake.completions.calls
    assert first["tools"] == TOOL_SPECS
    assert first["model"] == agent.MODEL
    assert [m["role"] for m in first["messages"]] == ["system", "user"]
    assert [m["role"] for m in second["messages"]] == ["system", "user", "assistant", "tool"]
    assert [m["role"] for m in third["messages"]] == [
        "system", "user", "assistant", "tool", "assistant", "tool", "tool"]
    # assistant tool-call message is stored without a null content field
    assert "content" not in third["messages"][2]
    assert third["messages"][2]["tool_calls"][0]["id"] == "c1"


def test_no_tool_calls_means_done_immediately(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeClient([FakeMessage(content="Just an answer.")])
    monkeypatch.setattr(agent, "client", fake)
    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "hi"}]
    asked = []
    assert agent.run_agent(messages, lambda *a: asked.append(a) or "yes") == "Just an answer."
    assert len(fake.completions.calls) == 1
    assert asked == []
    assert messages[-1] == {"role": "assistant", "content": "Just an answer."}


def test_step_limit_stops_an_endless_tool_loop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(agent, "MAX_STEPS", 2)
    fake = FakeClient([
        FakeMessage(tool_calls=[_call("read_file", {"path": "a.txt"}, "c1")]),
        FakeMessage(tool_calls=[_call("read_file", {"path": "a.txt"}, "c2")]),
    ])
    monkeypatch.setattr(agent, "client", fake)
    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "loop"}]
    assert agent.run_agent(messages, lambda *a: "no") == "[stopped: hit the step limit]"
    assert len(fake.completions.calls) == 2
    # both calls still got results the API could accept
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["c1", "c2"]


def test_dispatch_handles_multiple_calls_denied_and_user_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "keep.txt").write_text("precious\n", encoding="utf-8")
    script = [
        FakeMessage(tool_calls=[
            _call("run_bash", {"command": "rm -rf /", "reason": "cleanup"}, "bad"),
            _call("edit_file", {"path": "keep.txt", "old_string": "precious",
                                "new_string": "gone"}, "refused"),
            _call("write_file", {"path": "new.txt", "content": "ok"}, "allowed"),
        ]),
        FakeMessage(content="Done."),
    ]
    fake = FakeClient(script)
    monkeypatch.setattr(agent, "client", fake)
    asked = []

    def ask_user(tool, args, why):
        asked.append(tool)
        return "yes" if tool == "write_file" else "no"

    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "go"}]
    assert agent.run_agent(messages, ask_user) == "Done."
    results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    assert set(results) == {"bad", "refused", "allowed"}
    assert results["bad"].startswith("<tool_error>denied: matches dangerous pattern")
    assert results["refused"] == "<tool_error>the user denied this action</tool_error>"
    assert results["allowed"] == "created new.txt (2 chars)"
    # dangerous call never reached the human prompt
    assert asked == ["edit_file", "write_file"]
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "precious\n"
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "ok"


def test_dispatch_always_remembers_bash_prefix_for_the_session(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = [_call("run_bash", {"command": "python -c \"print(1)\"", "reason": "test"}, "c1"),
             _call("run_bash", {"command": "python -c \"print(2)\"", "reason": "test"}, "c2")]
    asked = []

    def ask_user(tool, args, why):
        asked.append((tool, args["command"], why))
        return "always"

    r1 = agent.dispatch(calls[0], ask_user)
    r2 = agent.dispatch(calls[1], ask_user)
    assert r1 == "exit code: 0\n1"
    assert r2 == "exit code: 0\n2"
    assert len(asked) == 1  # second call was allowlisted
    assert "run_bash:python" in agent.ALLOWLIST
    assert agent.ALLOWLIST == {"run_bash:python"}


def test_dispatch_always_remembers_whole_tool(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    asked = []
    fn = lambda *a: asked.append(a) or "always"
    r1 = agent.dispatch(_call("write_file", {"path": "a.txt", "content": "a"}, "c1"), fn)
    r2 = agent.dispatch(_call("write_file", {"path": "b.txt", "content": "b"}, "c2"), fn)
    assert r1.startswith("created a.txt") and r2.startswith("created b.txt")
    assert len(asked) == 1
    assert "write_file" in agent.ALLOWLIST


def test_dispatch_bad_model_calls_become_tool_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    asked = []
    fn = lambda *a: asked.append(a) or "yes"
    assert agent.dispatch(_call("read_file", "{not json", "c1"), fn).startswith(
        "<tool_error>bad arguments:")
    assert agent.dispatch(_call("read_file", '["not", "an", "object"]', "c2"), fn) == (
        "<tool_error>bad arguments: expected a JSON object</tool_error>")
    assert agent.dispatch(_call("no_such_tool", {}, "c3"), fn) == (
        "<tool_error>unknown tool: no_such_tool</tool_error>")
    missing = agent.dispatch(_call("read_file", {}, "c4"), fn)
    assert missing.startswith("<tool_error>bad arguments for read_file:")
    assert asked == []  # none of these reached the permission prompt


def test_dispatch_unexpected_tool_exception_is_data(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def boom(pattern):
        raise RuntimeError("kaboom")

    monkeypatch.setitem(agent.TOOLS, "glob_files", boom)
    result = agent.dispatch(_call("glob_files", {"pattern": "*"}, "c1"), lambda *a: "no")
    assert result == "<tool_error>RuntimeError: kaboom</tool_error>"


def test_run_agent_compacts_caller_history_in_place(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeClient([FakeMessage(content="ok")])
    monkeypatch.setattr(agent, "client", fake)
    compacted = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "summary + recent"},
    ]

    def fake_maybe_compact(messages):
        return compacted  # a brand-new list, like real compaction after summarizing

    monkeypatch.setattr(agent, "maybe_compact", fake_maybe_compact)
    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "old long history"}]
    assert agent.run_agent(messages, lambda *a: "no") == "ok"
    # in-place slice assignment: the REPL's list object now holds the compacted history
    assert messages[:2] == compacted
    assert messages[2] == {"role": "assistant", "content": "ok"}
    assert fake.completions.calls[0]["messages"][1]["content"] == "summary + recent"


def test_run_agent_emits_compacted_event(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeClient([FakeMessage(content="ok")])
    monkeypatch.setattr(agent, "client", fake)
    compacted = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "summary + recent"},
    ]
    monkeypatch.setattr(agent, "maybe_compact", lambda messages: compacted)
    events = []
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "old long history " * 40}]
    assert agent.run_agent(messages, lambda *a: "no",
                           on_event=lambda kind, data: events.append((kind, data))) == "ok"
    assert len(events) == 1
    assert events[0][0] == "compacted"
    assert events[0][1]["before"] > events[0][1]["after"]
    assert events[0][1]["after"] == len("summary + recent") // 4


def test_dispatch_emits_events_for_rejected_calls(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    events = []

    def collect(kind, data):
        events.append((kind, copy.deepcopy(data)))

    result = agent.dispatch(
        _call("run_bash", {"command": "rm -rf /"}, "bad"),
        lambda *a: "yes", on_event=collect)
    assert result.startswith("<tool_error>denied:")
    assert [k for k, _ in events] == ["tool_call", "tool_result"]
    call = events[0][1]
    assert call["call_id"] == "bad"
    assert call["name"] == "run_bash"
    assert call["args"] == {"command": "rm -rf /"}
    assert call["decision"] == "deny"
    assert call["reason"]
    assert events[1][1]["call_id"] == "bad"
    assert events[1][1]["content"] == result

    events.clear()
    result = agent.dispatch(_call("read_file", "{bad json", "badargs"),
                            lambda *a: "yes", on_event=collect)
    assert result.startswith("<tool_error>bad arguments:")
    assert [k for k, _ in events] == ["tool_call", "tool_result"]
    call = events[0][1]
    assert call["decision"] == "error"
    assert call["reason"] == "bad arguments"
    assert call["args"] is None
    assert events[1][1]["content"] == result
