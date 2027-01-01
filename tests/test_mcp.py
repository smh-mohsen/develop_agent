"""MCP client: stdio + streamable HTTP servers, permissions, settings."""

import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from devagent import agent, cli, project_settings, webui
from devagent.mcp import McpError, McpManager
from devagent.tools.permissions import Decision, always_key, classify

FAKE_SERVER = r'''
import json, os, sys, time

mode = sys.argv[1] if len(sys.argv) > 1 else "normal"
if mode == "fail-start":
    print("boom on startup", file=sys.stderr)
    sys.exit(3)
if mode == "hang-start":
    time.sleep(30)

TOOLS = [
    {"name": "echo", "description": "Echo text back",
     "inputSchema": {"type": "object",
                     "properties": {"text": {"type": "string"}},
                     "required": ["text"]}},
    {"name": "add", "description": "Add two numbers",
     "inputSchema": {"type": "object",
                     "properties": {"a": {"type": "number"},
                                    "b": {"type": "number"}},
                     "required": ["a", "b"]}},
    {"name": "boom", "description": "Always errors",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "crash", "description": "Kills the server",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "slow", "description": "Sleeps",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "env_report", "description": "Reports environment",
     "inputSchema": {"type": "object", "properties": {}}},
]

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    if "id" not in msg:
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "protocolVersion": msg["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "1.0"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": msg["id"],
              "result": {"tools": TOOLS}})
    elif method == "tools/call":
        name = msg["params"]["name"]
        args = msg["params"].get("arguments") or {}
        if name == "crash":
            os._exit(4)
        if name == "slow":
            time.sleep(2)
        if name == "echo":
            result = {"content": [{"type": "text",
                                   "text": "echo: " + args.get("text", "")}]}
        elif name == "add":
            result = {"content": [{"type": "text",
                                   "text": str(args["a"] + args["b"])}],
                      "structuredContent": {"sum": args["a"] + args["b"]}}
        elif name == "boom":
            result = {"content": [{"type": "text", "text": "it broke"}],
                      "isError": True}
        elif name == "env_report":
            result = {"content": [{"type": "text", "text": json.dumps({
                "api_key_present": "DEVAGENT_API_KEY" in os.environ,
                "openai_key_present": "OPENAI_API_KEY" in os.environ,
                "my_token": os.environ.get("MY_TOKEN")})}]}
        else:
            send({"jsonrpc": "2.0", "id": msg["id"],
                  "error": {"code": -32602, "message": "unknown tool"}})
            continue
        send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
    else:
        send({"jsonrpc": "2.0", "id": msg["id"],
              "error": {"code": -32601, "message": "nope"}})
'''


def _write_fake(tmp_path):
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    return script


def _stdio_cfg(script, mode="normal", **extra):
    cfg = {"command": sys.executable, "args": [str(script), mode]}
    cfg.update(extra)
    return cfg


@contextmanager
def _manager(tmp_path, config):
    manager = McpManager(str(tmp_path), config=config)
    manager.ensure_current()
    try:
        yield manager
    finally:
        manager.close()


def _call(name, args, call_id="c1"):
    return SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _rules(*pairs):
    return [{"effect": e, "pattern": p} for e, p in pairs]


# ----------------------------------------------------------------------
# stdio transport
# ----------------------------------------------------------------------

def test_stdio_connect_list_and_call(tmp_path):
    script = _write_fake(tmp_path)
    with _manager(tmp_path, {"fake": _stdio_cfg(script)}) as manager:
        status = manager.status()
        assert status[0]["status"] == "connected"
        assert status[0]["transport"] == "stdio"
        assert "mcp__fake__echo" in status[0]["tools"]

        specs = {s["function"]["name"]: s for s in manager.specs()}
        echo = specs["mcp__fake__echo"]["function"]
        assert echo["description"] == "Echo text back"
        assert echo["parameters"]["required"] == ["text"]

        assert manager.call("mcp__fake__echo", {"text": "سلام"}) == "echo: سلام"
        added = manager.call("mcp__fake__add", {"a": 2, "b": 3})
        assert "5" in added and '"sum": 5' in added
        with pytest.raises(McpError, match="it broke"):
            manager.call("mcp__fake__boom", {})
        with pytest.raises(McpError, match="not available"):
            manager.call("mcp__fake__nope", {})


def test_stdio_server_failing_to_start_is_reported_not_fatal(tmp_path):
    script = _write_fake(tmp_path)
    config = {
        "bad": _stdio_cfg(script, "fail-start"),
        "missing": {"command": "devagent-no-such-command-xyz"},
        "fake": _stdio_cfg(script),
    }
    with _manager(tmp_path, config) as manager:
        by_name = {s["name"]: s for s in manager.status()}
        assert by_name["bad"]["status"] == "error"
        assert "boom on startup" in by_name["bad"]["error"]
        assert by_name["missing"]["status"] == "error"
        # The healthy server and its tools are unaffected.
        assert by_name["fake"]["status"] == "connected"
        assert manager.call("mcp__fake__echo", {"text": "x"}) == "echo: x"


def test_stdio_startup_timeout(tmp_path):
    script = _write_fake(tmp_path)
    config = {"hang": _stdio_cfg(script, "hang-start",
                                 startup_timeout_s=1)}
    started = time.monotonic()
    with _manager(tmp_path, config) as manager:
        assert time.monotonic() - started < 8
        status = manager.status()[0]
        assert status["status"] == "error"
        assert "did not answer initialize" in status["error"]
        assert manager.specs() == []


def test_stdio_call_timeout_and_crash_mid_call(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    script = _write_fake(tmp_path)
    config = {"fake": _stdio_cfg(script, timeout_s=1)}
    with _manager(tmp_path, config) as manager:
        with pytest.raises(McpError, match="did not answer tools/call"):
            manager.call("mcp__fake__slow", {})
        # A timeout does not kill the server: once the slow call drains
        # (the fake server is single-threaded), later calls work again.
        deadline = time.monotonic() + 10
        while True:
            try:
                assert manager.call("mcp__fake__echo",
                                    {"text": "ok"}) == "echo: ok"
                break
            except McpError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)

    # Crash mid-call, on a fresh server with the default call timeout.
    with _manager(tmp_path, {"fake": _stdio_cfg(script)}) as manager:
        with pytest.raises(McpError, match="exited with code 4"):
            manager.call("mcp__fake__crash", {})
        assert manager.status()[0]["status"] == "error"
        # Built-in tools keep working after the crash.
        result = agent.dispatch(_call("glob_files", {"pattern": "*.py"}),
                                lambda *a: "yes", mcp_manager=manager)
        assert not result.startswith("<tool_error>"), result


def test_stdio_env_is_scrubbed_and_refs_expand(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVAGENT_API_KEY", "secret-key")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-key-2")
    monkeypatch.setenv("MY_TOKEN", "token-123")
    script = _write_fake(tmp_path)
    config = {"fake": _stdio_cfg(script, env={"MY_TOKEN": "${MY_TOKEN}"})}
    with _manager(tmp_path, config) as manager:
        report = json.loads(manager.call("mcp__fake__env_report", {}))
        assert report == {"api_key_present": False,
                          "openai_key_present": False,
                          "my_token": "token-123"}

    monkeypatch.delenv("MY_TOKEN")
    with _manager(tmp_path, config) as manager:
        status = manager.status()[0]
        assert status["status"] == "error"
        assert "MY_TOKEN" in status["error"]


def test_disabled_server_does_not_connect(tmp_path):
    script = _write_fake(tmp_path)
    config = {"fake": _stdio_cfg(script, disabled=True)}
    with _manager(tmp_path, config) as manager:
        assert manager.status()[0]["status"] == "disabled"
        assert manager.specs() == []


# ----------------------------------------------------------------------
# streamable HTTP transport
# ----------------------------------------------------------------------

class _FakeHttpMcp(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def _reply(self, code, body, content_type="application/json",
               extra=None):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        msg = json.loads(self.rfile.read(length) or b"{}")
        type(self).seen.append((msg.get("method"),
                                self.headers.get("Mcp-Session-Id"),
                                self.headers.get("Authorization")))
        method = msg.get("method")
        if method == "initialize":
            self._reply(200, json.dumps({
                "jsonrpc": "2.0", "id": msg["id"], "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake-http", "version": "1"}}}),
                extra={"Mcp-Session-Id": "sess-1"})
        elif method == "notifications/initialized":
            self._reply(202, "")
        elif method == "tools/list":
            # Answer as an SSE stream, as streamable HTTP allows.
            payload = {"jsonrpc": "2.0", "id": msg["id"], "result": {
                "tools": [{"name": "echo", "description": "Echo",
                           "inputSchema": {"type": "object",
                                           "properties": {
                                               "text": {"type": "string"}},
                                           "required": ["text"]}}]}}
            self._reply(200, f"event: message\ndata: {json.dumps(payload)}\n\n",
                        content_type="text/event-stream")
        elif method == "tools/call":
            self._reply(200, json.dumps({
                "jsonrpc": "2.0", "id": msg["id"], "result": {
                    "content": [{"type": "text",
                                 "text": "http echo: "
                                         + msg["params"]["arguments"]["text"]}]}}))
        else:
            self._reply(200, json.dumps({
                "jsonrpc": "2.0", "id": msg.get("id"),
                "error": {"code": -32601, "message": "nope"}}))

    def do_DELETE(self):
        type(self).seen.append(("DELETE",
                                self.headers.get("Mcp-Session-Id"),
                                self.headers.get("Authorization")))
        self._reply(200, "")


def test_http_connect_list_call_and_session_header(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_TOKEN", "tok-9")
    _FakeHttpMcp.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeHttpMcp)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
        config = {"remote": {
            "url": url,
            "headers": {"Authorization": "Bearer ${REMOTE_TOKEN}"}}}
        with _manager(tmp_path, config) as manager:
            assert manager.status()[0]["status"] == "connected"
            assert manager.status()[0]["transport"] == "http"
            assert manager.call("mcp__remote__echo", {"text": "hi"}) \
                == "http echo: hi"
        seen = _FakeHttpMcp.seen
        assert seen[0][0] == "initialize" and seen[0][1] is None
        assert all(s[1] == "sess-1" for s in seen[1:])
        assert all(s[2] == "Bearer tok-9" for s in seen)
        assert seen[-1][0] == "DELETE"  # session teardown on close
    finally:
        server.shutdown()
        server.server_close()


def test_http_unreachable_server_is_an_error_status(tmp_path):
    config = {"remote": {"url": "http://127.0.0.1:1/mcp",
                         "startup_timeout_s": 2}}
    with _manager(tmp_path, config) as manager:
        status = manager.status()[0]
        assert status["status"] == "error"
        assert "unreachable" in status["error"]


# ----------------------------------------------------------------------
# Permissions, rules, hooks, plan mode
# ----------------------------------------------------------------------

def test_mcp_permission_defaults_and_rules(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tool = "mcp__fake__echo"
    decision, why = classify(tool, {"text": "x"}, set(), rules=[])
    assert decision == Decision.ASK and "MCP tool" in why

    allow = _rules(("allow", "mcp__fake__echo"))
    assert classify(tool, {}, set(), rules=allow)[0] == Decision.ALLOW
    glob = _rules(("allow", "mcp__fake__*"))
    assert classify(tool, {}, set(), rules=glob)[0] == Decision.ALLOW
    assert classify("mcp__other__echo", {}, set(),
                    rules=glob)[0] == Decision.ASK

    deny_beats = _rules(("allow", "mcp__fake__*"),
                        ("deny", "mcp__fake__echo"))
    assert classify(tool, {}, set(), rules=deny_beats)[0] == Decision.DENY

    # Ask rule beats the session allowlist; "always" remembers one tool.
    assert always_key(tool, {}) == f"mcp:{tool}"
    assert classify(tool, {}, {f"mcp:{tool}"},
                    rules=[])[0] == Decision.ALLOW
    ask = _rules(("ask", "mcp__fake__echo"))
    assert classify(tool, {}, {f"mcp:{tool}"},
                    rules=ask)[0] == Decision.ASK

    # Argument glob in parentheses matches the JSON arguments.
    arg_rule = _rules(("allow", 'mcp__fake__echo(*"text": "safe"*)'))
    assert classify(tool, {"text": "safe"}, set(),
                    rules=arg_rule)[0] == Decision.ALLOW
    assert classify(tool, {"text": "other"}, set(),
                    rules=arg_rule)[0] == Decision.ASK


def test_mcp_dispatch_ask_deny_allow_and_hooks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    script = _write_fake(tmp_path)
    settings = project_settings.empty_settings()
    with _manager(tmp_path, {"fake": _stdio_cfg(script)}) as manager:
        asked = []

        def deny(name, args, why, meta=None):
            asked.append(name)
            return "no"

        result = agent.dispatch(_call("mcp__fake__echo", {"text": "x"}),
                                deny, settings=settings,
                                mcp_manager=manager)
        assert "denied" in result and asked == ["mcp__fake__echo"]

        def yes(name, args, why, meta=None):
            asked.append(name)
            return "yes"

        result = agent.dispatch(_call("mcp__fake__echo", {"text": "x"}),
                                yes, settings=settings, mcp_manager=manager)
        assert result == "echo: x"

        # Allow rule: no prompt at all.
        allowed = project_settings.validate_settings({
            "permissions": {"rules": [
                {"effect": "allow", "pattern": "mcp__fake__echo"}]}})
        asked.clear()
        result = agent.dispatch(_call("mcp__fake__echo", {"text": "y"}),
                                deny, settings=allowed, mcp_manager=manager)
        assert result == "echo: y" and asked == []

        # Hooks fire for MCP tools; pre_tool can block, post_tool appends.
        hooked = project_settings.validate_settings({
            "permissions": {"rules": [
                {"effect": "allow", "pattern": "mcp__fake__*"}]},
            "hooks": {
                "pre_tool": [{"matcher": "mcp__fake__boom",
                              "command": f"{sys.executable} -c "
                                         "\"import sys; sys.exit(1)\"",
                              "timeout_s": 5}],
                "post_tool": [{"matcher": "mcp__fake__echo",
                               "command": f"{sys.executable} -c "
                                          "\"print('hook note')\"",
                               "timeout_s": 5}]}})
        result = agent.dispatch(_call("mcp__fake__boom", {}), yes,
                                settings=hooked, mcp_manager=manager)
        assert "blocked by pre_tool hook" in result
        result = agent.dispatch(_call("mcp__fake__echo", {"text": "z"}),
                                yes, settings=hooked, mcp_manager=manager)
        assert result.startswith("echo: z") and "hook note" in result

        # Missing required argument is caught before the server call.
        result = agent.dispatch(_call("mcp__fake__echo", {}), yes,
                                settings=allowed, mcp_manager=manager)
        assert "missing ['text']" in result


def test_mcp_excluded_from_plan_and_review(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    script = _write_fake(tmp_path)
    allowed = project_settings.validate_settings({
        "permissions": {"rules": [
            {"effect": "allow", "pattern": "mcp__fake__*"}]}})
    with _manager(tmp_path, {"fake": _stdio_cfg(script)}) as manager:
        build = [s["function"]["name"]
                 for s in agent._specs_for_mode("build", manager)]
        assert "mcp__fake__echo" in build
        for mode in ("plan", "review"):
            names = [s["function"]["name"]
                     for s in agent._specs_for_mode(mode, manager)]
            assert not any(n.startswith("mcp__") for n in names)
            result = agent.dispatch(
                _call("mcp__fake__echo", {"text": "x"}),
                lambda *a: "yes", mode=mode, settings=allowed,
                mcp_manager=manager)
            assert "not available in" in result


def test_run_agent_offers_and_runs_mcp_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    script = _write_fake(tmp_path)
    project_settings.save_settings(str(tmp_path), {
        "permissions": {"rules": [
            {"effect": "allow", "pattern": "mcp__fake__echo"}]},
        "mcpServers": {"fake": _stdio_cfg(script)}})

    def message(content=None, tool_calls=None):
        return SimpleNamespace(content=content, tool_calls=tool_calls,
                               finish_reason="stop")

    script_calls = [
        message(tool_calls=[_call("mcp__fake__echo", {"text": "hi"})]),
        message(content="done"),
    ]
    seen_specs = []

    class Completions:
        def create(self, **kwargs):
            seen_specs.append([s["function"]["name"]
                               for s in kwargs["tools"]])
            return SimpleNamespace(choices=[SimpleNamespace(
                message=script_calls.pop(0), finish_reason="stop")],
                usage=None)

    monkeypatch.setattr(agent, "client",
                        SimpleNamespace(chat=SimpleNamespace(
                            completions=Completions())))
    manager = McpManager(str(tmp_path))
    try:
        messages = [{"role": "system", "content": "sys"},
                    {"role": "user", "content": "echo hi"}]
        answer = agent.run_agent(messages, lambda *a: "no",
                                 mcp_manager=manager)
        assert answer == "done"
        assert "mcp__fake__echo" in seen_specs[0]
        tool_results = [m["content"] for m in messages
                        if m.get("role") == "tool"]
        assert tool_results == ["echo: hi"]
    finally:
        manager.close()


# ----------------------------------------------------------------------
# Config validation + settings page + CLI
# ----------------------------------------------------------------------

def test_mcp_config_validation():
    ok = project_settings.validate_settings({"mcpServers": {
        "files": {"command": "npx", "args": ["-y", "x"],
                  "env": {"A": "1"}},
        "remote": {"url": "https://example.com/mcp"}}})
    assert ok["mcpServers"]["files"]["timeout_s"] == 60
    assert ok["mcpServers"]["remote"]["startup_timeout_s"] == 10

    bad_configs = [
        {"bad__name": {"command": "x"}},
        {"a": {}},
        {"a": {"command": "x", "url": "https://e.com/mcp"}},
        {"a": {"command": "x", "headers": {"H": "v"}}},
        {"a": {"url": "ftp://e.com/mcp"}},
        {"a": {"url": "https://user:pw@e.com/mcp"}},
        {"a": {"url": "https://e.com/mcp", "args": ["x"]}},
        {"a": {"command": "x", "args": [1]}},
        {"a": {"command": "x", "env": {"1BAD": "v"}}},
        {"a": {"command": "x", "timeout_s": 0}},
        {"a": {"command": "x", "startup_timeout_s": 999}},
        {"a": {"command": "x", "disabled": "yes"}},
        {"a": {"command": "x", "surprise": True}},
    ]
    for cfg in bad_configs:
        with pytest.raises(ValueError):
            project_settings.validate_settings({"mcpServers": cfg})

    # Rule patterns for MCP tools validate; unknown tools still fail.
    project_settings.validate_settings({"permissions": {"rules": [
        {"effect": "allow", "pattern": "mcp__files__*"}]}})
    with pytest.raises(ValueError):
        project_settings.validate_settings({"permissions": {"rules": [
            {"effect": "allow", "pattern": "Nope(x)"}]}})


def test_web_settings_save_connects_mcp_and_reports_status(tmp_path,
                                                           monkeypatch):
    monkeypatch.chdir(tmp_path)
    script = _write_fake(tmp_path)
    session = webui.AgentSession(str(tmp_path),
                                state_dir=str(tmp_path / ".state"))
    try:
        result = session.update_project_settings({
            "permissions": {"rules": []},
            "hooks": {"pre_tool": [], "post_tool": []},
            "mcpServers": {"fake": _stdio_cfg(script)}})
        assert result["mcp"][0]["status"] == "connected"
        assert "mcp__fake__echo" in result["mcp"][0]["tools"]
        info = session.project_settings_info()
        assert info["settings"]["mcpServers"]["fake"]["command"] \
            == sys.executable
        assert info["mcp"][0]["status"] == "connected"

        # Invalid MCP config is rejected and the good file survives.
        with pytest.raises(ValueError):
            session.update_project_settings({
                "mcpServers": {"a": {"command": "x",
                                     "url": "https://e.com/mcp"}}})
        info = session.project_settings_info()
        assert "fake" in info["settings"]["mcpServers"]
    finally:
        session.close()


def test_cli_mcp_command_lists_servers(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(tmp_path / ".state"))
    monkeypatch.setattr(cli.llm, "API_KEY", "test-key")
    script = _write_fake(tmp_path)
    project_settings.save_settings(str(tmp_path), {
        "mcpServers": {"fake": _stdio_cfg(script),
                       "off": _stdio_cfg(script, disabled=True)}})
    answers = iter(["/mcp", "/mcp reload", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert cli.main(["--cwd", str(tmp_path), "--no-prefetch"]) == 0
    out = capsys.readouterr().out
    assert "fake [stdio] connected" in out
    assert "mcp__fake__echo" in out
    assert "off [stdio] disabled" in out
