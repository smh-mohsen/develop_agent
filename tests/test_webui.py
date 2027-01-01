import copy
import http.client
import json
import re
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from devagent import __version__, agent, llm, webstore, webui


@pytest.fixture(autouse=True)
def _restore_llm_settings():
    saved = (llm.API_KEY, llm.BASE_URL, llm.MODEL)
    yield
    llm.configure(api_key=saved[0], base_url=saved[1], model=saved[2])


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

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
        if kwargs.get("stream"):
            raise RuntimeError("streaming not supported by fake")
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


def _until(q, predicate, timeout=5):
    events = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(
                f"timed out waiting for event; got {[e['type'] for e in events]}")
        event = q.get(timeout=remaining)
        if event is None:
            raise AssertionError("event queue closed before expected event")
        events.append(event)
        if predicate(event):
            return events


def _wait_for(predicate, timeout=5, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {message}")


@contextmanager
def _running_server(tmp_path, monkeypatch, **kwargs):
    monkeypatch.chdir(tmp_path)
    # Keep settings/chats out of the real ~/.devagent during tests.
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(tmp_path / ".devagent-state"))
    server, session = webui.create_server(str(tmp_path), host="127.0.0.1",
                                          port=0, **kwargs)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server, session
    finally:
        server.shutdown()
        session.close()
        server.server_close()
        thread.join(timeout=3)


def _request(server, method, path, body=None, headers=None):
    port = server.server_address[1]
    hdrs = dict(headers or {})
    hdrs.setdefault("X-Devagent-Token", server.token)
    data = None
    if body is not None:
        if isinstance(body, bytes):
            data = body
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    finally:
        conn.close()


# --------------------------------------------------------------------------
# AgentSession
# --------------------------------------------------------------------------

def test_session_snapshot_first_turn_prefetch_and_timeline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(webui.llm, "MODEL", "test-model")
    monkeypatch.setattr(webui.llm, "BASE_URL", "https://example.test/v1")
    (tmp_path / "AGENTS.md").write_text("# Project instructions (AGENTS.md)\nRULE\n",
                                        encoding="utf-8")
    (tmp_path / "utils.py").write_text("x = 1\n", encoding="utf-8")
    seen = []

    def fake_run_agent(messages, ask_user, on_event=None):
        seen.append([m.get("content") for m in messages])
        messages.append({"role": "assistant", "content": "انجام شد"})
        return "انجام شد"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    session = webui.AgentSession(str(tmp_path), prefetch=True, prefetch_files=10)
    try:
        snap = session.snapshot()
        assert snap["type"] == "snapshot"
        assert snap["version"] == __version__
        assert snap["project"] == {
            "name": tmp_path.name,
            "cwd": str(tmp_path),
            "branch": session.branch,
            "memory_loaded": True,
            "prefetch": True,
            "prefetch_files": 10,
        }
        assert snap["mode"] == "build"
        assert snap["model"] == {"name": "test-model",
                                 "base_url": "https://example.test/v1"}
        assert snap["allowlist"] == []
        assert snap["busy"] is False
        assert snap["timeline"] == []
        assert snap["pending_permission"] is None
        ctx = snap["context"]
        assert ctx["window"] == webui.CONTEXT_WINDOW
        assert ctx["compact_at"] == webui.COMPACT_AT
        # Exact-only: unknown before the first model call.
        assert ctx["total"] is None
        assert ctx["prompt_tokens"] is None
        assert ctx["completion_tokens"] is None
        assert ctx["messages"] == 0

        q = session.subscribe()
        first = q.get(timeout=2)
        assert first["type"] == "snapshot"
        assert first["timeline"] == []

        session.start_turn("سلام")
        events = _until(q, lambda e: e["type"] == "turn_done")
        types = [e["type"] for e in events]
        assert types == ["item", "turn_start", "item", "context", "turn_done"]
        user_item = events[0]["item"]
        assert user_item["kind"] == "user"
        assert user_item["content"] == "سلام"
        assert user_item["prefetched"] is True
        assistant_item = events[2]["item"]
        assert assistant_item["kind"] == "assistant"
        assert assistant_item["content"] == "انجام شد"
        assert assistant_item["tone"] == "normal"

        first_contents = seen[0]
        assert first_contents[1].startswith("# Project files")
        assert "utils.py" in first_contents[1]
        assert first_contents[1].endswith("# User request\nسلام")
        done_snap = session.snapshot()
        assert done_snap["busy"] is False
        assert [it["kind"] for it in done_snap["timeline"]] == ["user", "assistant"]
        assert done_snap["context"]["messages"] == 2

        session.start_turn("دوم")
        _until(q, lambda e: e["type"] == "turn_done")
        assert seen[1][-1] == "دوم"
        assert "# Project files" not in seen[1][-1]
        snap2 = session.snapshot()
        assert snap2["timeline"][-2]["content"] == "دوم"
        assert snap2["timeline"][-2]["prefetched"] is False
        assert snap2["context"]["messages"] == 4

        with pytest.raises(ValueError):
            session.start_turn("   ")
        assert session.snapshot()["busy"] is False
    finally:
        session.close()


@pytest.mark.parametrize(
    "decision, expected_status, expected_output",
    [
        ("yes", "done", "edited utils.py"),
        ("always", "done", "edited utils.py"),
        ("no", "denied", "<tool_error>the user denied this action</tool_error>"),
    ],
)
def test_session_permission_flow_and_busy_guards(tmp_path, monkeypatch, decision,
                                                 expected_status, expected_output):
    monkeypatch.chdir(tmp_path)
    choices = []
    args = {"path": "utils.py", "old_string": "a", "new_string": "b"}

    def fake_run_agent(messages, ask_user, on_event=None):
        on_event("tool_call", {"call_id": "c1", "name": "edit_file", "args": args,
                               "reason": "رفع باگ", "decision": "ask"})
        choice = ask_user("edit_file", args, "editing files asks first")
        choices.append(choice)
        if choice == "no":
            content = "<tool_error>the user denied this action</tool_error>"
        else:
            content = "edited utils.py"
        on_event("tool_result", {"call_id": "c1", "content": content})
        return "تمام"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    session = webui.AgentSession(str(tmp_path), prefetch=False)
    try:
        q = session.subscribe()
        q.get(timeout=2)  # snapshot

        session.start_turn("فایل را ویرایش کن")
        events = _until(q, lambda e: e["type"] == "permission_request")
        assert [e["type"] for e in events] == [
            "item", "turn_start", "item", "item_update", "permission_request"]

        tool_item = events[2]["item"]
        assert tool_item["kind"] == "tool"
        assert tool_item["name"] == "edit_file"
        assert tool_item["args"] == args
        assert tool_item["decision"] == "ask"
        assert tool_item["status"] == "running"
        assert tool_item["output"] is None

        perm = events[-1]["permission"]
        assert perm["tool"] == "edit_file"
        assert perm["args"] == args
        assert perm["item_id"] == tool_item["id"]
        assert events[3]["patch"] == {"status": "waiting",
                                      "permission_id": perm["id"]}

        snap = session.snapshot()
        assert snap["busy"] is True
        assert snap["pending_permission"]["id"] == perm["id"]
        with pytest.raises(webui.SessionBusy):
            session.start_turn("دوم")
        with pytest.raises(webui.SessionBusy):
            session.compact_now()
        with pytest.raises(webui.SessionBusy):
            session.reset()
        assert session.resolve_permission(perm["id"], "maybe") is False

        assert session.resolve_permission(perm["id"], decision) is True
        assert session.resolve_permission(perm["id"], decision) is False

        rest = _until(q, lambda e: e["type"] == "turn_done")
        resolved = next(e for e in rest if e["type"] == "permission_resolved")
        assert resolved["id"] == perm["id"]
        assert resolved["decision"] == decision
        assert resolved["item_id"] == tool_item["id"]
        assert resolved["patch"]["permission_id"] is None
        assert resolved["patch"]["status"] == (
            "denied" if decision == "no" else "running")
        assert choices == [decision]

        done = session.snapshot()
        assert done["busy"] is False
        assert done["pending_permission"] is None
        tool = next(it for it in done["timeline"] if it["kind"] == "tool")
        assert tool["status"] == expected_status
        assert tool["output"] == expected_output
        assert tool["permission_id"] is None
        assert done["timeline"][-1]["content"] == "تمام"
    finally:
        session.close()


def test_session_with_real_run_agent_emits_tool_activity(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hello.txt").write_text("hello from file\n", encoding="utf-8")
    fake = FakeClient([
        FakeMessage(tool_calls=[_call("read_file", {"path": "hello.txt"}, "c1")]),
        FakeMessage(content="done"),
    ])
    monkeypatch.setattr(agent, "client", fake)
    session = webui.AgentSession(str(tmp_path), prefetch=False)
    try:
        q = session.subscribe()
        q.get(timeout=2)  # snapshot
        session.start_turn("فایل را بخوان")
        events = _until(q, lambda e: e["type"] == "turn_done")
        types = [e["type"] for e in events]
        assert types == [
            "item", "turn_start", "item", "item_update", "allowlist",
            "step", "item", "context", "turn_done",
        ]
        tool_call_item = events[2]["item"]
        assert tool_call_item["kind"] == "tool"
        assert tool_call_item["name"] == "read_file"
        assert tool_call_item["decision"] == "allow"
        assert tool_call_item["status"] == "running"
        call_update = events[3]
        assert call_update["id"] == tool_call_item["id"]
        assert call_update["patch"]["status"] == "done"
        assert "hello from file" in call_update["patch"]["output"]
        assert events[4]["allowlist"] == []
        assert events[5]["type"] == "step"
        assert events[6]["item"]["content"] == "done"

        snap = session.snapshot()
        assert [it["kind"] for it in snap["timeline"]] == ["user", "tool", "assistant"]
        tool = snap["timeline"][1]
        assert tool["status"] == "done"
        assert tool["output"] == call_update["patch"]["output"]
        assert snap["busy"] is False
    finally:
        session.close()


def test_background_http_server_survives_turn_and_serves(tmp_path,
                                                           monkeypatch):
    """End to end: agent starts http.server in background during a web
    turn; after turn_done the port must actually answer, and stopping
    it must close the port. Regression for "bg1 active but curl
    connection refused"."""
    from devagent.tools.background import MANAGER
    monkeypatch.chdir(tmp_path)
    (tmp_path / "index.html").write_text("bg-ok", encoding="utf-8")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    command = f"{sys.executable} -m http.server {port}"
    fake = FakeClient([
        FakeMessage(tool_calls=[_call(
            "run_bash",
            {"command": command, "reason": "server", "background": True},
            "c1")]),
        FakeMessage(tool_calls=[_call(
            "background_output", {"process_id": "bg1"}, "c2")]),
        FakeMessage(content="active"),
    ])
    # The real manager is shared with the web layer; ids continue from
    # earlier tests, so read the id back from the tool output instead
    # of assuming bg1 in assertions below.
    monkeypatch.setattr(agent, "client", fake)
    session = webui.AgentSession(str(tmp_path), prefetch=False)
    bg_id = None
    try:
        q = session.subscribe()
        q.get(timeout=2)  # snapshot
        session.start_turn("یه سرور ساده در پس‌زمینه اجرا کن")
        deadline = time.monotonic() + 15
        while True:
            event = q.get(timeout=max(0.1, deadline - time.monotonic()))
            if event["type"] == "permission_request":
                assert session.resolve_permission(
                    event["permission"]["id"], "yes")
            if event["type"] == "turn_done":
                break
        tool = next(it for it in session.snapshot()["timeline"]
                    if it["kind"] == "tool" and it["name"] == "run_bash")
        match = re.search(r"background process (bg\d+): running",
                          tool["output"])
        assert match, tool["output"]
        bg_id = match.group(1)
        # The start result itself proves the bind (serving line), it is
        # not just a live shell wrapper.
        assert "Serving HTTP" in tool["output"]
        # After the turn ended, the port really answers.
        body = None
        for _ in range(50):
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=2)
                conn.request("GET", "/index.html")
                resp = conn.getresponse()
                body = resp.read().decode("utf-8")
                conn.close()
                if resp.status == 200:
                    break
            except OSError:
                time.sleep(0.1)
        assert body == "bg-ok"
        entry = next(e for e in MANAGER.entries() if e["id"] == bg_id)
        assert entry["running"]
        # Stopping closes the port.
        MANAGER.stop(bg_id)
        assert not next(e for e in MANAGER.entries()
                        if e["id"] == bg_id)["running"]
        with pytest.raises(OSError):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request("GET", "/index.html")
            conn.getresponse().read()
    finally:
        if bg_id:
            MANAGER.stop(bg_id)
        session.close()


def test_session_compact_success_short_failure_and_reset(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session = webui.AgentSession(str(tmp_path), prefetch=False)
    try:
        session.messages.extend([
            {"role": "user", "content": "old request " * 100},
            {"role": "assistant", "content": "old answer " * 100},
            {"role": "user", "content": "recent question"},
            {"role": "assistant", "content": "recent answer"},
        ])
        q = session.subscribe()
        q.get(timeout=2)  # snapshot
        assert session.context_info()["total"] is None

        monkeypatch.setattr(
            webui, "compact",
            lambda msgs: [msgs[0], {"role": "user", "content": "[summary]"},
                          *msgs[-2:]])
        result = session.compact_now()
        events = _until(q, lambda e: e["type"] == "turn_done")
        assert result["compacted"] is True
        assert result["context"]["total"] is None
        assert events[0]["type"] == "turn_start"
        note = next(e["item"] for e in events if e["type"] == "item")
        assert note["kind"] == "note" and note["tone"] == "good"
        assert "فشرده شد" in note["content"]
        assert events[-1]["compacted"] is True
        assert session.messages[1] == {"role": "user", "content": "[summary]"}
        assert session.messages[-1]["content"] == "recent answer"
        assert session.snapshot()["busy"] is False

        before_short = list(session.messages)
        monkeypatch.setattr(webui, "compact", lambda msgs: msgs)
        result = session.compact_now()
        events = _until(q, lambda e: e["type"] == "turn_done")
        assert result["compacted"] is False
        assert session.messages == before_short
        note = next(e["item"] for e in events if e["type"] == "item")
        assert note["tone"] == "info"
        assert "کوتاه است" in note["content"]

        def boom(msgs):
            raise RuntimeError("boom")

        monkeypatch.setattr(webui, "compact", boom)
        before_error = session.snapshot()["context"]["total"]
        with pytest.raises(RuntimeError, match="boom"):
            session.compact_now()
        events = _until(q, lambda e: e["type"] == "turn_error")
        assert [e["type"] for e in events] == ["turn_start", "turn_error"]
        assert events[-1]["message"] == "فشرده‌سازی ناموفق بود: RuntimeError: boom"
        assert session.snapshot()["busy"] is False
        assert session.snapshot()["context"]["total"] == before_error
        assert session.messages == before_short

        agent.ALLOWLIST.add("write_file:project")
        session.reset()
        reset_events = _until(q, lambda e: e["type"] == "snapshot")
        snap = reset_events[-1]
        assert snap["timeline"] == []
        assert snap["allowlist"] == []
        assert snap["busy"] is False
        assert snap["pending_permission"] is None
        assert snap["context"]["messages"] == 0
        assert agent.ALLOWLIST == set()
        assert len(session.messages) == 1
        assert session.first_turn is True
    finally:
        session.close()


# --------------------------------------------------------------------------
# HTTP + SSE bridge
# --------------------------------------------------------------------------

def test_web_server_refuses_a_port_already_in_use(tmp_path, monkeypatch):
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        port = server.server_address[1]
        with pytest.raises(OSError):
            webui.create_server(str(tmp_path), host="127.0.0.1", port=port,
                                prefetch=False)


def test_http_static_state_and_error_responses(tmp_path, monkeypatch):
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        status, headers, body = _request(server, "GET", "/")
        assert status == 200
        assert "text/html" in headers["content-type"]
        assert "default-src 'self'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        html = body.decode("utf-8")
        assert 'dir="rtl"' in html
        assert "/static/app.js" in html

        status, headers, body = _request(server, "GET", "/static/app.css")
        assert status == 200
        assert "text/css" in headers["content-type"]
        css = body.decode("utf-8")
        assert "@font-face" in css and "Vazirmatn" in css

        status, headers, body = _request(server, "GET", "/static/app.js")
        assert status == 200
        assert "javascript" in headers["content-type"]
        assert '/api/events' in body.decode("utf-8")

        status, headers, body = _request(
            server, "GET", "/fonts/Vazirmatn-Variable.woff2")
        assert status == 200
        assert headers["content-type"] == "font/woff2"
        assert body[:4] == b"wOF2"

        status, _, body = _request(server, "GET", "/static/..%2fwebui.py")
        assert status == 404
        assert json.loads(body)["error"] == "not_found"

        status, _, body = _request(server, "GET", "/fonts/..%2f..%2fwebui.py")
        assert status == 404

        status, _, body = _request(server, "GET", "/favicon.ico")
        assert status == 204 and body == b""

        status, _, body = _request(server, "GET", "/api/state")
        assert status == 200
        snap = json.loads(body)
        assert snap["type"] == "snapshot"
        assert snap["project"]["prefetch"] is False
        assert snap["timeline"] == []

        status, _, body = _request(server, "GET", "/api/context")
        assert status == 200
        ctx = json.loads(body)["context"]
        assert ctx["window"] == webui.CONTEXT_WINDOW
        assert ctx["messages"] == 0

        status, _, body = _request(server, "GET", "/nope")
        assert status == 404
        assert json.loads(body)["error"] == "not_found"


def test_sse_stream_snapshot_and_turn_events(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        webui, "run_agent",
        lambda messages, ask_user, on_event=None: "سلام از سرور")
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_address[1], timeout=5)
        try:
            conn.request("GET", "/api/events", headers={"X-Devagent-Token": server.token})
            resp = conn.getresponse()
            assert resp.status == 200
            assert "text/event-stream" in resp.getheader("Content-Type").lower()
            assert resp.getheader("Cache-Control") == "no-cache, no-transform"

            def read_event():
                while True:
                    line = resp.readline()
                    if not line:
                        raise AssertionError("SSE stream closed unexpectedly")
                    text = line.decode("utf-8").rstrip("\r\n")
                    if text.startswith(":") or not text:
                        continue
                    if text.startswith("data: "):
                        return json.loads(text[6:])

            snap = read_event()
            assert snap["type"] == "snapshot"
            assert snap["timeline"] == []

            session.start_turn("سلام")
            events = []
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                event = read_event()
                events.append(event)
                if event["type"] == "turn_done":
                    break
            assert events[-1]["type"] == "turn_done"
            assert [e["type"] for e in events] == [
                "item", "turn_start", "item", "context", "turn_done"]
            assert events[0]["item"]["content"] == "سلام"
            assert events[2]["item"]["content"] == "سلام از سرور"
        finally:
            conn.close()


def test_http_chat_busy_permission_compact_reset_and_origin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    release = threading.Event()
    args = {"path": "a.txt", "content": "hi"}

    def fake_run_agent(messages, ask_user, on_event=None):
        on_event("tool_call", {"call_id": "c1", "name": "write_file",
                               "args": args, "reason": "create",
                               "decision": "ask"})
        choice = ask_user("write_file", args, "writing files asks first")
        if choice == "no":
            content = "<tool_error>the user denied this action</tool_error>"
        else:
            content = "created a.txt (2 chars)"
        on_event("tool_result", {"call_id": "c1", "content": content})
        release.wait(5)
        return "انجام شد"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    try:
        with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
            status, _, body = _request(
                server, "POST", "/api/chat", {"text": "سلام"},
                headers={"Origin": "http://evil.example"})
            assert status == 403
            assert json.loads(body)["error"] == "bad_origin"

            status, _, body = _request(
                server, "POST", "/api/chat", body="text=hi",
                headers={"Content-Type": "text/plain"})
            assert status == 400
            assert json.loads(body)["error"] == "bad_request"

            status, _, body = _request(
                server, "POST", "/api/chat", body="{oops",
                headers={"Content-Type": "application/json"})
            assert status == 400
            assert json.loads(body)["error"] == "bad_request"

            status, _, body = _request(server, "POST", "/api/chat", {})
            assert status == 400
            assert json.loads(body)["error"] == "empty_message"
            assert session.snapshot()["busy"] is False

            status, _, body = _request(
                server, "POST", "/api/chat", {"text": "یک فایل بساز"})
            assert status == 202
            assert json.loads(body) == {"ok": True}

            pending = _wait_for(
                lambda: session.snapshot()["pending_permission"],
                message="pending permission")
            assert pending["tool"] == "write_file"
            assert pending["args"] == args

            status, _, body = _request(
                server, "POST", "/api/chat", {"text": "دوم"})
            assert status == 409
            assert json.loads(body)["error"] == "busy"

            status, _, body = _request(server, "POST", "/api/compact", {})
            assert status == 409
            status, _, body = _request(server, "POST", "/api/reset", {})
            assert status == 409
            active_chat = session.snapshot()["active_chat_id"]
            for path, payload in (
                ("/api/chats/new", {}),
                ("/api/chats/select", {"id": active_chat}),
                ("/api/chats/delete", {"id": active_chat}),
                ("/api/settings", {"model": "another-model"}),
                ("/api/mode", {"mode": "plan"}),
                ("/api/project", {"cwd": str(tmp_path)}),
            ):
                status, _, body = _request(server, "POST", path, payload)
                assert status == 409, (path, status, body)
                assert json.loads(body)["error"] == "busy"

            status, _, body = _request(
                server, "POST", "/api/permission",
                {"id": pending["id"], "decision": "maybe"})
            assert status == 400

            status, _, body = _request(
                server, "POST", "/api/permission",
                {"id": "not-a-permission", "decision": "yes"})
            assert status == 409
            assert json.loads(body)["error"] == "no_such_permission"

            status, _, body = _request(
                server, "POST", "/api/permission",
                {"id": pending["id"], "decision": "no"})
            assert status == 200
            assert json.loads(body) == {"ok": True}

            release.set()
            _wait_for(lambda: not session.snapshot()["busy"],
                      message="turn completion")
            snap = session.snapshot()
            tool = next(it for it in snap["timeline"] if it["kind"] == "tool")
            assert tool["status"] == "denied"
            assert snap["timeline"][-1]["content"] == "انجام شد"

            status, _, body = _request(server, "POST", "/api/compact", {})
            assert status == 200
            payload = json.loads(body)
            assert payload["ok"] is True and payload["compacted"] is False

            monkeypatch.setattr(
                webui, "compact",
                lambda msgs: [msgs[0], {"role": "user", "content": "[summary]"}, *msgs[-2:]])
            status, _, body = _request(server, "POST", "/api/compact", {})
            assert status == 200
            payload = json.loads(body)
            assert payload["compacted"] is True
            assert session.snapshot()["busy"] is False

            def boom(msgs):
                raise RuntimeError("boom")

            monkeypatch.setattr(webui, "compact", boom)
            status, _, body = _request(server, "POST", "/api/compact", {})
            assert status == 502
            payload = json.loads(body)
            assert payload["error"] == "compact_failed"
            assert payload["message"] == "فشرده‌سازی ناموفق بود: RuntimeError: boom"
            assert session.snapshot()["busy"] is False

            status, _, body = _request(server, "POST", "/api/reset", {})
            assert status == 200
            snap = session.snapshot()
            assert snap["timeline"] == []
            assert snap["pending_permission"] is None
            assert snap["allowlist"] == []
    finally:
        release.set()


# --------------------------------------------------------------------------
# Conversations, runtime settings, and responsiveness safeguards
# --------------------------------------------------------------------------

def test_session_chats_create_switch_delete_and_persist(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agent.clear_allowlist()

    def fake_run_agent(messages, ask_user, on_event=None):
        messages.append({"role": "assistant", "content": "پاسخ"})
        return "پاسخ"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    state_dir = tmp_path / "state"
    session = webui.AgentSession(str(tmp_path), prefetch=False,
                                 state_dir=str(state_dir))
    try:
        snap = session.snapshot()
        assert len(snap["chats"]) == 1
        first_id = snap["active_chat_id"]
        assert snap["chats"][0]["id"] == first_id
        assert snap["chats"][0]["title"] == "گفتگوی جدید"
        assert snap["chats"][0]["message_count"] == 0

        q = session.subscribe()
        q.get(timeout=2)  # snapshot
        session.start_turn("باگ اول را رفع کن")
        _until(q, lambda e: e["type"] == "turn_done")
        snap = session.snapshot()
        first_chat = next(c for c in snap["chats"] if c["id"] == first_id)
        assert first_chat["title"].startswith("باگ اول")
        assert first_chat["message_count"] == 2

        agent.ALLOWLIST.add("write_file:project")
        second_id = session.create_chat()
        assert second_id != first_id
        snap = session.snapshot()
        assert snap["active_chat_id"] == second_id
        assert len(snap["chats"]) == 2
        assert snap["timeline"] == []
        assert agent.ALLOWLIST == set()

        session.select_chat(first_id)
        snap = session.snapshot()
        assert snap["active_chat_id"] == first_id
        assert [it["kind"] for it in snap["timeline"]] == ["user", "assistant"]
        assert snap["context"]["messages"] == 2
        assert agent.ALLOWLIST == {"write_file:project"}
        assert session.select_chat(first_id) == first_id

        assert session.delete_chat(second_id) is False
        events = _until(q, lambda e: e["type"] == "chats")
        assert [c["id"] for c in events[-1]["chats"]] == [first_id]

        assert session.delete_chat(first_id) is True
        events = _until(q, lambda e: e["type"] == "snapshot")
        new_snap = events[-1]
        assert len(new_snap["chats"]) == 1
        replacement_id = new_snap["active_chat_id"]
        assert replacement_id != first_id
        assert agent.ALLOWLIST == set()

        session.start_turn("گفتگوی ماندگار")
        _until(q, lambda e: e["type"] == "turn_done")
        assert session.snapshot()["timeline"][0]["content"] == "گفتگوی ماندگار"
    finally:
        session.close()

    reopened = webui.AgentSession(str(tmp_path), prefetch=False,
                                  state_dir=str(state_dir))
    try:
        snap = reopened.snapshot()
        assert snap["active_chat_id"] == replacement_id
        assert len(snap["chats"]) == 1
        assert snap["timeline"][0]["content"] == "گفتگوی ماندگار"
    finally:
        reopened.close()
        agent.clear_allowlist()


def test_http_chats_endpoints_new_select_delete(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        status, _, body = _request(server, "GET", "/api/chats")
        assert status == 200
        data = json.loads(body)
        assert len(data["chats"]) == 1
        first = data["active_chat_id"]

        status, _, body = _request(server, "POST", "/api/chats/new",
                                   {"title": "گفتگوی دوم"})
        assert status == 200
        second = json.loads(body)["active_chat_id"]
        assert second != first

        status, _, body = _request(server, "POST", "/api/chats/select",
                                   {"id": first})
        assert status == 200
        assert json.loads(body)["active_chat_id"] == first
        assert session.snapshot()["active_chat_id"] == first

        status, _, body = _request(server, "POST", "/api/chats/select", {})
        assert status == 400
        status, _, body = _request(server, "POST", "/api/chats/select",
                                   {"id": "nope"})
        assert status == 404
        assert json.loads(body)["error"] == "chat_not_found"

        status, _, body = _request(server, "POST", "/api/chats/select",
                                   {"id": first})
        assert status == 200

        status, _, body = _request(server, "POST", "/api/chats/delete",
                                   {"id": second})
        assert status == 200
        assert json.loads(body) == {"ok": True, "active_changed": False}

        status, _, body = _request(server, "GET", "/api/chats")
        chats = json.loads(body)["chats"]
        assert [c["id"] for c in chats] == [first]

        status, _, body = _request(server, "POST", "/api/chats/delete",
                                   {"id": "nope"})
        assert status == 404
        status, _, body = _request(server, "POST", "/api/chats/new",
                                   {"title": 5})
        assert status == 400


def test_http_settings_update_masks_key_and_validates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        status, _, body = _request(server, "GET", "/api/settings")
        assert status == 200
        data = json.loads(body)
        assert data["settings"]["has_api_key"] is False
        assert data["settings"]["api_key_hint"] == ""

        secret = "sk-super-secret-1234"
        status, _, body = _request(server, "POST", "/api/settings", {
            "base_url": "https://example.test/v1/",
            "model": "my-model",
            "api_key": secret,
        })
        assert status == 200
        text = body.decode("utf-8")
        assert secret not in text
        payload = json.loads(text)
        assert payload["ok"] is True
        assert payload["model"] == {"name": "my-model",
                                    "base_url": "https://example.test/v1"}
        assert payload["settings"]["has_api_key"] is True
        assert payload["settings"]["api_key_hint"].endswith("1234")
        assert llm.API_KEY == secret
        assert llm.MODEL == "my-model"
        assert llm.BASE_URL == "https://example.test/v1"
        assert agent.MODEL == "my-model"
        assert agent.client is llm.client
        assert session.snapshot()["model"]["name"] == "my-model"

        status, _, body = _request(server, "GET", "/api/state")
        state_text = body.decode("utf-8")
        assert secret not in state_text
        snap = json.loads(state_text)
        assert snap["settings"]["has_api_key"] is True
        assert len(snap["chats"]) == 1
        assert snap["active_chat_id"] == snap["chats"][0]["id"]

        # Blank api_key keeps the current one.
        status, _, body = _request(server, "POST", "/api/settings", {
            "base_url": "https://example.test/v2",
            "model": "my-model-2",
            "api_key": "   ",
        })
        assert status == 200
        assert llm.API_KEY == secret
        assert llm.BASE_URL == "https://example.test/v2"

        for bad in (
            {"base_url": "ftp://example.test/v1"},
            {"base_url": "not a url"},
            {"model": ""},
            {"model": "has space"},
            {"api_key": 123},
            {"api_key": "sk-\n123"},
        ):
            status, _, body = _request(server, "POST", "/api/settings", bad)
            assert status == 400, (bad, status, body)
            assert json.loads(body)["error"] == "bad_settings"

        status, _, body = _request(server, "POST", "/api/settings",
                                   {"clear_api_key": "yes"})
        assert status == 400
        assert json.loads(body)["error"] == "bad_request"

        status, _, body = _request(server, "POST", "/api/settings",
                                   {"clear_api_key": True})
        assert status == 200
        payload = json.loads(body)
        assert payload["settings"]["has_api_key"] is False
        assert payload["settings"]["api_key_hint"] == ""
        assert llm.API_KEY is None
        assert llm.MODEL == "my-model-2"


def test_settings_persist_across_server_restart(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state_dir = tmp_path / ".devagent-state"
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        status, _, body = _request(server, "POST", "/api/settings", {
            "base_url": "https://saved.test/v1",
            "model": "saved-model",
            "api_key": "sk-saved-key-9876",
        })
        assert status == 200

    saved = webstore.load_settings(str(state_dir))
    assert saved["api_key"] == "sk-saved-key-9876"
    assert saved["base_url"] == "https://saved.test/v1"
    assert saved["model"] == "saved-model"

    llm.configure(api_key=None, base_url=llm.DEFAULT_BASE_URL,
                  model=llm.DEFAULT_MODEL)
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        status, _, body = _request(server, "GET", "/api/settings")
        data = json.loads(body)
        assert status == 200
        assert data["settings"]["has_api_key"] is True
        assert data["settings"]["model"] == "saved-model"
        assert data["settings"]["base_url"] == "https://saved.test/v1"
        assert llm.API_KEY == "sk-saved-key-9876"
        status, _, body = _request(server, "POST", "/api/settings",
                                   {"clear_api_key": True})
        assert status == 200

    # An explicitly cleared key stays cleared even if an env key exists later.
    llm.configure(api_key="sk-env-key", base_url=llm.DEFAULT_BASE_URL,
                  model=llm.DEFAULT_MODEL)
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, session):
        status, _, body = _request(server, "GET", "/api/settings")
        data = json.loads(body)
        assert data["settings"]["has_api_key"] is False
        assert llm.API_KEY is None


def test_timeline_tool_output_is_bounded_for_browser(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    big = "\n".join(f"line {i}" for i in range(5000))

    def fake_run_agent(messages, ask_user, on_event=None):
        on_event("tool_call", {"call_id": "c1", "name": "run_bash",
                               "args": {"command": "big-output"},
                               "reason": "test", "decision": "ask"})
        on_event("tool_result", {"call_id": "c1", "content": big})
        return "تمام"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    session = webui.AgentSession(str(tmp_path), prefetch=False)
    try:
        q = session.subscribe()
        q.get(timeout=2)
        session.start_turn("خروجی بزرگ")
        events = _until(q, lambda e: e["type"] == "turn_done")
        update = next(e for e in events if e["type"] == "item_update")
        assert len(update["patch"]["output"]) <= webui.MAX_TIMELINE_OUTPUT
        assert "حذف شد" in update["patch"]["output"]
        snap = session.snapshot()
        tool = next(it for it in snap["timeline"] if it["kind"] == "tool")
        assert len(tool["output"]) <= webui.MAX_TIMELINE_OUTPUT
        assert tool["status"] == "done"
    finally:
        session.close()


def test_session_mode_attachments_and_validation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen = []

    def fake_run_agent(messages, ask_user, on_event=None):
        seen.append([m.get("content") for m in messages])
        messages.append({"role": "assistant", "content": "انجام شد"})
        return "انجام شد"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    session = webui.AgentSession(str(tmp_path), prefetch=False)
    try:
        q = session.subscribe()
        q.get(timeout=2)  # snapshot
        with pytest.raises(ValueError):
            session.set_mode("bogus")
        assert session.set_mode("plan") == "plan"
        assert q.get(timeout=2) == {"type": "mode", "mode": "plan"}
        assert session.snapshot()["mode"] == "plan"

        session.start_turn("فایل را بررسی کن", attachments=[
            {"name": "../notes.txt", "content": "محتوای یادداشت"},
            {"name": "data.py", "content": "value = 42\n"},
        ])
        events = _until(q, lambda e: e["type"] == "turn_done")
        user_item = events[0]["item"]
        assert user_item["kind"] == "user"
        assert user_item["content"] == "فایل را بررسی کن"
        assert user_item["attachments"] == [
            {"name": "notes.txt", "size": len("محتوای یادداشت")},
            {"name": "data.py", "size": len("value = 42\n")},
        ]
        sent = seen[0][1]
        assert "Plan mode" in sent
        assert "# Attached files" in sent
        assert "notes.txt" in sent and "محتوای یادداشت" in sent
        assert sent.endswith("# User request\nفایل را بررسی کن")
        assert "attachments" not in session.messages[-2]  # model gets text only

        session.create_chat()
        session.start_turn("", attachments=[{"name": "only.txt", "content": "x"}])
        _until(q, lambda e: e["type"] == "turn_done")
        assert seen[1][1].endswith("# User request\n(see attached files)")
        active = session.snapshot()["active_chat_id"]
        chat = next(c for c in session.snapshot()["chats"] if c["id"] == active)
        assert chat["title"].startswith("only.txt")

        with pytest.raises(ValueError):
            session.start_turn("")
        with pytest.raises(ValueError):
            session.start_turn("x", attachments="nope")
        with pytest.raises(ValueError):
            session.start_turn("x", attachments=[
                {"name": f"f{i}.txt", "content": "x"} for i in range(6)])
        with pytest.raises(ValueError):
            session.start_turn("x", attachments=[
                {"name": "bin.dat", "content": "a\x00b"}])
    finally:
        session.close()


def test_http_project_change_modes_attachments_and_validation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    project_a.mkdir()
    project_b.mkdir()
    (project_b / "AGENTS.md").write_text(
        "# Project instructions (AGENTS.md)\nB RULE\n", encoding="utf-8")
    seen = []

    def fake_run_agent(messages, ask_user, on_event=None):
        seen.append([m.get("content") for m in messages])
        messages.append({"role": "assistant", "content": "ok"})
        return "ok"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    with _running_server(project_a, monkeypatch, prefetch=False) as (server, session):
        status, _, body = _request(server, "POST", "/api/mode", {"mode": "review"})
        assert status == 200
        assert json.loads(body) == {"ok": True, "mode": "review"}
        status, _, body = _request(server, "POST", "/api/mode", {"mode": "x"})
        assert status == 400
        assert json.loads(body)["error"] == "bad_mode"

        status, _, body = _request(server, "POST", "/api/project",
                                   {"cwd": str(project_b)})
        assert status == 200
        data = json.loads(body)
        assert data["project"]["cwd"] == str(project_b)
        assert data["project"]["name"] == "project-b"
        assert data["project"]["memory_loaded"] is True
        snap = session.snapshot()
        assert snap["project"]["cwd"] == str(project_b)
        assert snap["mode"] == "review"
        assert len(snap["chats"]) == 1
        assert snap["timeline"] == []

        status, _, body = _request(server, "POST", "/api/project",
                                   {"cwd": str(project_b / "missing")})
        assert status == 400
        assert json.loads(body)["error"] == "bad_project"
        status, _, body = _request(server, "POST", "/api/project", {"cwd": ""})
        assert status == 400
        status, _, body = _request(server, "POST", "/api/project",
                                   {"cwd": "../project-a"})
        assert status == 200
        assert json.loads(body)["project"]["cwd"] == str(project_a)

        # Relative cwd resolves against the current project directory.
        status, _, body = _request(server, "POST", "/api/chat", {
            "text": "", "attachments": [{"name": "a.txt", "content": "hello"}],
        })
        assert status == 202
        _wait_for(lambda: not session.snapshot()["busy"], message="turn done")
        assert seen[-1][1].endswith("# User request\n(see attached files)")
        snap = session.snapshot()
        assert snap["timeline"][0]["attachments"] == [
            {"name": "a.txt", "size": 5}]

        status, _, body = _request(server, "POST", "/api/chat", {
            "text": "x", "attachments": [{"name": "bin", "content": "a\x00b"}]})
        assert status == 400
        assert json.loads(body)["error"] == "bad_attachments"
        status, _, body = _request(server, "POST", "/api/chat",
                                   {"text": "x", "attachments": "bad"})
        assert status == 400
        assert json.loads(body)["error"] == "bad_attachments"


def test_web_ui_contains_chat_list_settings_and_fixed_markdown_regex():
    root = Path(webui.STATIC_ROOT)
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    css = (root / "app.css").read_text(encoding="utf-8")
    assert 'id="chatList"' in html
    assert 'id="settingsDialog"' in html
    assert 'id="providerApiKey"' in html
    assert 'id="settingsGearBtn"' in html
    assert 'id="settingsBtn"' not in html
    assert 'data-settings-menu="connection"' in html
    assert 'data-settings-menu="rules"' in html
    assert 'data-settings-menu="hooks"' in html
    assert 'data-settings-menu="mcp"' in html
    assert 'data-settings-section="connection"' in html
    assert 'data-settings-section="mcp"' in html
    assert "/api/chats/new" in js
    assert "/api/chats/select" in js
    assert "/api/chats/delete" in js
    assert "/api/providers" in js
    assert "/api/providers/active" in js
    assert "/api/providers/delete" in js
    assert "showSettingsSection" in js
    # The project sidebar section was removed in favour of the composer footer.
    assert 'id="sideProjectName"' not in html
    assert 'id="sideProjectPath"' not in html
    assert "sideProjectName" not in js
    assert 'id="footerProjectName"' in html
    assert 'id="footerBranch"' in html
    assert 'id="footerCwd"' in html
    assert 'id="cwdDialog"' in html
    assert 'id="slashMenu"' in html
    assert 'id="attachBtn"' in html
    assert 'id="modeBtn"' in html
    # Provider/model selection lives only in the settings modal; the
    # header keeps a read-only active-model label.
    assert 'id="modelBtn"' not in html
    assert 'id="modelCombo"' not in html
    assert 'id="topModelName"' in html
    assert "/api/project" in js
    assert "/api/mode" in js
    assert "SLASH_COMMANDS" in js
    # Regression: recursion in appendInline must not share one global regex.
    assert "INLINE_PATTERN" in js
    assert "INLINE_RE" not in js
    assert ".chat-list" in css
    assert ".settings-dialog" in css
    assert ".slash-menu" in css
    assert ".composer-footer" in css
    assert ".combo-menu" in css


def test_directories_endpoint_lists_only_directories(tmp_path, monkeypatch):
    (tmp_path / "alpha").mkdir()
    (tmp_path / "beta").mkdir()
    (tmp_path / "notes.txt").write_text("secret", encoding="utf-8")
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, _):
        status, _, body = _request(server, "GET", "/api/directories")
        assert status == 200
        data = json.loads(body)
        assert data["path"] == str(tmp_path)
        assert data["parent"] == str(tmp_path.parent)
        names = [d["name"] for d in data["directories"]]
        assert "alpha" in names and "beta" in names
        assert "notes.txt" not in names
        assert all(d["path"].startswith(str(tmp_path))
                   for d in data["directories"])

        status, _, body = _request(
            server, "GET",
            "/api/directories?path=" + str(tmp_path / "alpha"))
        assert status == 200
        assert json.loads(body)["directories"] == []

        status, _, body = _request(
            server, "GET",
            "/api/directories?path=" + str(tmp_path / "missing"))
        assert status == 400
        assert json.loads(body)["error"] == "bad_path"

        status, _, body = _request(
            server, "GET",
            "/api/directories?path=" + str(tmp_path / "notes.txt"))
        assert status == 400
        assert json.loads(body)["error"] == "bad_path"


def test_directories_endpoint_requires_token(tmp_path, monkeypatch):
    with _running_server(tmp_path, monkeypatch, prefetch=False) as (server, _):
        status, _, _ = _request(server, "GET", "/api/directories",
                                headers={"X-Devagent-Token": "wrong"})
        assert status == 401


def test_web_ui_header_budget_and_directory_browser_markup():
    root = Path(webui.STATIC_ROOT)
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    css = (root / "app.css").read_text(encoding="utf-8")
    # Budget lives in the header bar with a hover popover, not the sidebar.
    assert 'id="ctxWidget"' in html
    assert 'id="ctxBarPercent"' in html
    assert 'id="ctxPopover"' in html
    assert html.index('id="ctxWidget"') > html.index('class="topbar"')
    assert 'id="compactBtn"' in html
    assert 'id="refreshContextBtn"' in html
    assert ".ctx-widget:hover .ctx-popover" in css
    # Directory browser in the folder dialog.
    assert 'id="cwdBrowseBtn"' in html
    assert 'id="dirBrowser"' in html
    assert "/api/directories" in js
    # Stop button sits in the composer action row next to send.
    assert html.index('id="stopBtn"') < html.index('id="sendBtn"')
    assert ".composer-bar:has(.stop-btn:not([hidden]))" in css
    # Own messages start side, model messages end side (RTL swap).
    assert ".msg-user {\n  align-self: flex-start;" in css
    assert ".msg-assistant {\n  align-self: flex-end;" in css


def test_context_exact_totals_are_per_chat_and_persisted(tmp_path, monkeypatch):
    from devagent.context import budget as budget_mod
    monkeypatch.chdir(tmp_path)
    state_dir = tmp_path / "state"
    session = webui.AgentSession(str(tmp_path), prefetch=False,
                                 state_dir=str(state_dir))
    try:
        first_id = session.snapshot()["active_chat_id"]
        # Simulate two model calls in the first chat.
        session.messages.append({"role": "user", "content": "سلام"})
        budget_mod.record_exact_usage(session.messages, 2582, 16)
        chat = session.chats[first_id]
        chat["usage"] = {"prompt_tokens": 2582 + 2598,
                         "completion_tokens": 16 + 20,
                         "total_tokens": 2582 + 2598 + 36}
        ctx = session.context_info()
        assert ctx["total"] == 2598
        assert ctx["conversation_prompt_tokens"] == 5180
        assert ctx["conversation_completion_tokens"] == 36
        assert ctx["conversation_total_tokens"] == 5216

        second_id = session.create_chat()
        ctx = session.context_info()
        assert ctx["total"] is None  # new chat: unknown until first call
        assert ctx["conversation_total_tokens"] == 0

        session.select_chat(first_id)
        ctx = session.context_info()
        assert ctx["total"] == 2598
        assert ctx["conversation_total_tokens"] == 5216
        with session.lock:
            session._persist_locked()
    finally:
        session.close()

    reopened = webui.AgentSession(str(tmp_path), prefetch=False,
                                  state_dir=str(state_dir))
    try:
        ctx = reopened.context_info()
        assert ctx["total"] == 2598
        assert ctx["conversation_total_tokens"] == 5216
    finally:
        reopened.close()


def test_web_ui_layout_sidebars_and_boot_regression():
    root = Path(webui.STATIC_ROOT)
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    css = (root / "app.css").read_text(encoding="utf-8")
    # Regression: a renamed helper left stale calls that threw at init,
    # before connect() ran, leaving the app stuck on "connecting".
    assert "refreshSettingsStatus" not in js
    assert "function updateSettingsButtons()" in js
    assert js.index("updateSettingsButtons();") < js.index("connect();")
    # New-chat button sits next to the chats heading; no bottom button.
    assert html.count('id="newChatBtn"') == 1
    assert 'id="newChatMiniBtn"' not in html
    assert "sidebar-footer" not in html
    assert html.index('id="sideChatsTitle"') < html.index('id="newChatBtn"') \
        < html.index('id="chatList"')
    assert "گفتگوی جدید" in html
    # Changed-files panel lives in its own left sidebar, clearly named.
    assert 'id="filesSidebar"' in html
    assert html.index("</main>") < html.index('id="filesSidebar"')
    assert "فایل‌های تغییرکرده" in html
    assert "نقطه‌های بازگشت" not in html
    assert "نقطه بازگشت" not in html and "نقطهٔ بازگشت" not in html
    assert "نقطه بازگشت" not in js and "نقطه‌های بازگشت" not in js
    # Rollback uses a designed in-app modal, not browser confirm().
    assert 'id="rollbackDialog"' in html
    assert 'id="confirmRollbackBtn"' in html
    assert "بازگردانی این نوبت؟" in html
    assert "rollbackCheckpoint" in js and "confirmRollback" in js
    # Full user message expandable + per-entry changes viewer.
    assert "نمایش کامل پیام" in js and "مشاهده تغییرات" in js
    assert 'id="changesDialog"' in html
    assert "/api/checkpoints/changes" in js
    assert 'id="checkpointList"' in html
    # Both sidebars collapse/expand with persisted state, toggled by
    # vertical header strips carrying their titles.
    assert 'id="toggleRightSidebarBtn"' in html
    assert "sidebar-strip-right" in html
    assert 'class="left-edge-tabs"' in html
    assert "تاریخچهٔ گفتگوها" in html
    assert "writing-mode: vertical-rl" in css
    # Tabs sit on each panel's chat-facing edge (between panel and
    # chat) so they travel with the panel when it opens, not fixed
    # at the screen edge.
    assert html.index('id="sidebar"') < html.index('id="toggleRightSidebarBtn"')
    assert html.index('id="toggleRightSidebarBtn"') < html.index('class="main"')
    assert html.index('class="main"') < html.index('class="left-edge-tabs"')
    assert html.index('class="left-edge-tabs"') < html.index('id="filesSidebar"')
    assert "devagent-sidebars" in js
    assert "sidebar-right-collapsed" in js and "sidebar-left-collapsed" in js
    assert "body.sidebar-right-collapsed #sidebar" in css
    assert "body.sidebar-left-collapsed #filesSidebar" in css
    # Open/close animates (width transition, tabs travel as flex
    # siblings) instead of snapping with display:none; the persisted
    # state applies unanimated on first paint.
    assert "transition: flex-basis" in css
    assert "flex-basis: 0" in css
    assert "sidebars-ready" in css and "sidebars-ready" in js
    # No full-height scrollbar strip beside the tabs.
    assert "scrollbar-width: none" in css
    assert ".chat::-webkit-scrollbar { display: none; }" in css
    # No solid column behind the tabs either: the dotted chat
    # background is painted by the shell (tab columns are flex
    # siblings of .main), .main and the tab container are transparent.
    assert '[data-theme="dark"] .app-shell' in css
    assert '[data-theme="dark"] .main' not in css
    main_block = css.split(".main {", 1)[1].split("}", 1)[0]
    assert "background: transparent" in main_block
    tabs_block = css.split(".left-edge-tabs {", 1)[1].split("}", 1)[0]
    assert "background: transparent" in tabs_block
    assert ".sidebar-left" in css
    # No explanatory paragraph under the changed-files list; the list
    # fills the sidebar height and scrolls internally.
    assert "checkpoint-note" not in html and "checkpoint-note" not in css
    assert ".sidebar-left .checkpoint-list" in css
    assert "max-height: none" in css
    # New records animate in at the top; unseen count badges the strip.
    assert 'id="filesTabBadge"' in html
    assert "setCheckpoints" in js and "unseenCheckpointCount" in js
    # Left edge tabs: two vertical pills stacked outside the sidebar.
    assert 'class="left-edge-tabs"' in html and 'role="tablist"' in html
    assert 'class="left-tabs"' not in html
    assert 'id="leftTabFiles"' in html and 'id="leftTabBackground"' in html
    assert 'data-left-tab="files"' in html
    assert 'data-left-tab="background"' in html
    assert 'id="leftPanelFiles"' in html and 'id="leftPanelBackground"' in html
    assert 'id="filesTabBadge"' in html and 'id="backgroundTabBadge"' in html
    assert ".left-edge-tabs" in css and ".left-edge-tab.is-active" in css
    # Regression: BOTH edge tabs open the sidebar (files tab only
    # selected before); one shared click handler, no bg-only toggle.
    assert "handleLeftTabClick" in js
    assert "handleLeftTabClick(btn.dataset.leftTab)" in js
    assert "els.leftTabBackground.addEventListener" not in js
    # Folder-tab shape on both edges: flat against panel, rounded
    # bulge toward the chat, stacked sharing a border.
    assert "border-radius: 24px 0 0 24px" in css
    assert "border-radius: 0 24px 24px 0" in css
    assert "flex-direction: column" in css
    assert "border-radius: 999px" in css
    assert "selectLeftTab" in js and "leftTab" in js
    assert "filesTabVisible" in js
    assert "is-new" in js and ".checkpoint-item.is-new" in css
    assert "@keyframes checkpoint-in" in css
    assert "clearUnseenCheckpoints" in js
    # Rolled-back records show a persisted badge; button stays enabled.
    assert "rolled_back_at" in js and "checkpoint-rolled-back" in js
    assert "بازگردانی شد" in js and ".checkpoint-item.is-rolled-back" in css
    assert "rollbackBtn.disabled = state.busy" in js
    # Strips are protruding folder tabs, not full-height bars.
    assert "align-self: flex-start" in css
    # Chat notes stay RTL with latin ids/paths isolated in <bdi>.
    assert "bidiText" in js and "bidi-isolate" in js
    assert ".note-text" in css and "unicode-bidi: isolate" in css
    # Each note line is its own RTL block; latin runs get <bdi dir=ltr>.
    assert "note-line" in js and ".note-line" in css
    assert 'row.dir = "rtl"' in js and 'bdi.dir = "ltr"' in js
