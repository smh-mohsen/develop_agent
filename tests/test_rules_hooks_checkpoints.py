"""Project permission rules, hooks, and checkpoints/rollback."""

import http.client
import json
import os
import sys
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from devagent import agent, cli, project_settings, webui
from devagent.checkpoints import (MAX_CHECKPOINTS, MAX_FILE_BYTES,
                                  CheckpointManager, CheckpointStore)
from devagent.tools.permissions import Decision, classify


def _call(name, args, call_id="c1"):
    return SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _rules(*pairs):
    return [{"effect": effect, "pattern": pattern} for effect, pattern in pairs]


# ----------------------------------------------------------------------
# Pattern matching
# ----------------------------------------------------------------------

def test_rule_pattern_matching_bash_and_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    match = project_settings.rule_matches
    bash_prefix = {"effect": "allow", "pattern": "Bash(npm test:*)"}
    assert match(bash_prefix, "run_bash", {"command": "npm test"}, str(tmp_path))
    assert match(bash_prefix, "run_bash",
                 {"command": "npm test -- --watch"}, str(tmp_path))
    assert not match(bash_prefix, "run_bash",
                     {"command": "npm testfoo"}, str(tmp_path))
    assert not match(bash_prefix, "run_bash",
                     {"command": "npm run test"}, str(tmp_path))

    exact = {"effect": "allow", "pattern": "Bash(git status)"}
    assert match(exact, "run_bash", {"command": "git  status"}, str(tmp_path))
    assert not match(exact, "run_bash",
                     {"command": "git status --short"}, str(tmp_path))

    edit = {"effect": "ask", "pattern": "Edit(src/**)"}
    assert match(edit, "edit_file", {"path": "src/a.py"}, str(tmp_path))
    assert match(edit, "edit_file", {"path": "src/pkg/b.py"}, str(tmp_path))
    assert not match(edit, "edit_file", {"path": "tests/a.py"}, str(tmp_path))
    assert not match(edit, "write_file", {"path": "src/a.py"}, str(tmp_path))

    read_env = {"effect": "deny", "pattern": "Read(.env)"}
    assert match(read_env, "read_file", {"path": ".env"}, str(tmp_path))
    assert match(read_env, "read_file", {"path": "sub/.env"}, str(tmp_path))
    assert not match(read_env, "read_file", {"path": ".env.example"},
                     str(tmp_path))

    bare = {"effect": "deny", "pattern": "Bash"}
    assert match(bare, "run_bash", {"command": "anything"}, str(tmp_path))
    internal = {"effect": "allow", "pattern": "run_bash(echo:*)"}
    assert match(internal, "run_bash", {"command": "echo hi"}, str(tmp_path))


def test_rule_pattern_validation_rejects_unknown_tool():
    with pytest.raises(ValueError):
        project_settings.parse_rule_pattern("Fly(to the moon)")
    with pytest.raises(ValueError):
        project_settings.parse_rule_pattern("Bash()")
    with pytest.raises(ValueError):
        project_settings.validate_settings(
            {"permissions": {"rules": [{"effect": "maybe",
                                         "pattern": "Bash(ls)"}]}})
    with pytest.raises(ValueError):
        project_settings.validate_settings(
            {"hooks": {"pre_tool": [{"matcher": "run_bash", "command": "",
                                      "timeout_s": 5}]}})
    with pytest.raises(ValueError):
        project_settings.validate_settings(
            {"hooks": {"post_tool": [{"matcher": "*", "command": "true",
                                       "timeout_s": 999}]}})
    with pytest.raises(ValueError):
        project_settings.validate_settings({"surprise": {}})


def test_settings_save_load_roundtrip_human_readable(tmp_path):
    data = {
        "permissions": {"rules": [
            {"effect": "allow", "pattern": "Bash(npm test:*)"}]},
        "hooks": {"pre_tool": [{"matcher": "Edit|Write",
                                 "command": "python check.py",
                                 "timeout_s": 5}],
                  "post_tool": []},
    }
    saved = project_settings.save_settings(str(tmp_path), data)
    path = tmp_path / ".devagent" / "settings.json"
    text = path.read_text(encoding="utf-8")
    assert '"Bash(npm test:*)"' in text and "\n  " in text  # readable JSON
    assert project_settings.load_settings(str(tmp_path)) == saved
    # Missing file -> empty settings, not an error.
    assert project_settings.load_settings(str(tmp_path / "elsewhere")) == \
        project_settings.empty_settings()


def test_invalid_settings_file_raises_and_classify_asks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".devagent").mkdir()
    (tmp_path / ".devagent" / "settings.json").write_text(
        "{not json", encoding="utf-8")
    with pytest.raises(project_settings.ProjectSettingsError):
        project_settings.load_settings(str(tmp_path))
    decision, why = classify("read_file", {"path": "a.py"}, set())
    assert decision == Decision.ASK
    assert "invalid" in why


# ----------------------------------------------------------------------
# Rule precedence vs hard protections and the allowlist
# ----------------------------------------------------------------------

def test_deny_rule_beats_allow_rule_and_allowlist(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rules = _rules(("allow", "Bash(npm test:*)"), ("deny", "Bash(npm test:*)"))
    decision, why = classify("run_bash", {"command": "npm test"},
                             {"run_bash:prefix:npm test"}, rules=rules)
    assert decision == Decision.DENY
    assert "deny" in why


def test_ask_rule_beats_allowlist_and_allow_rule(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rules = _rules(("allow", "Edit(src/**)"), ("ask", "Edit(src/**)"))
    decision, _ = classify("edit_file", {"path": "src/a.py"},
                           {"edit_file:project"}, rules=rules)
    assert decision == Decision.ASK
    rules = _rules(("ask", "Bash(git status)"))
    decision, _ = classify("run_bash", {"command": "git status"},
                           {"run_bash:prefix:git status"}, rules=rules)
    assert decision == Decision.ASK


def test_allow_rule_applies_and_metachars_still_ask(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rules = _rules(("allow", "Bash(npm test:*)"), ("allow", "Edit(src/**)"))
    assert classify("run_bash", {"command": "npm test --watch"}, set(),
                    rules=rules)[0] == Decision.ALLOW
    assert classify("edit_file", {"path": "src/a.py"}, set(),
                    rules=rules)[0] == Decision.ALLOW
    # A compound command must not ride an allow prefix.
    assert classify("run_bash", {"command": "npm test; echo hi"}, set(),
                    rules=rules)[0] == Decision.ASK


def test_allow_rule_never_overrides_sensitive_or_outside(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rules = _rules(("allow", "Read(.env)"), ("allow", "Edit(.env)"),
                   ("allow", "Read(**)"), ("allow", "Write(**)"))
    assert classify("read_file", {"path": ".env"}, set(),
                    rules=rules)[0] == Decision.ASK
    assert classify("edit_file", {"path": ".env"}, set(),
                    rules=rules)[0] == Decision.ASK
    outside = str(tmp_path.parent / "outside.txt")
    assert classify("read_file", {"path": outside}, set(),
                    rules=rules)[0] == Decision.ASK
    assert classify("write_file", {"path": outside}, set(),
                    rules=rules)[0] == Decision.ASK


def test_hard_protections_beat_allow_rules(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rules = _rules(("allow", "Bash"), ("allow", "Read(**)"))
    assert classify("run_bash", {"command": "sudo ls"}, set(),
                    rules=rules)[0] == Decision.DENY
    secret = os.path.join(os.path.expanduser("~"), ".ssh", "id_rsa")
    if os.path.realpath(secret).startswith(os.path.realpath(str(tmp_path))):
        pytest.skip("tmp dir is inside home .ssh path")
    assert classify("read_file", {"path": secret}, set(),
                    rules=rules)[0] == Decision.DENY


def test_deny_rule_blocks_read_that_would_auto_allow(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rules = _rules(("deny", "Read(secrets/**)"))
    assert classify("read_file", {"path": "secrets/key.txt"}, set(),
                    rules=rules)[0] == Decision.DENY
    assert classify("read_file", {"path": "a.py"}, set(),
                    rules=rules)[0] == Decision.ALLOW


# ----------------------------------------------------------------------
# Hooks through dispatch
# ----------------------------------------------------------------------

def _settings_with_hooks(pre=(), post=(), rules=()):
    return {"permissions": {"rules": list(rules)},
            "hooks": {"pre_tool": list(pre), "post_tool": list(post)}}


def test_pre_hook_blocks_tool_with_reason(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = _settings_with_hooks(pre=[{
        "matcher": "write_file",
        "command": f'"{sys.executable}" -c "import sys; '
                   'print(\'no writes today\'); sys.exit(3)"',
        "timeout_s": 10}])
    result = agent.dispatch(
        _call("write_file", {"path": "a.txt", "content": "x"}),
        lambda *a: "yes", settings=settings)
    assert "blocked by pre_tool hook" in result
    assert "no writes today" in result
    assert not (tmp_path / "a.txt").exists()


def test_post_hook_output_appended_to_tool_result(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    settings = _settings_with_hooks(post=[{
        "matcher": "Read",
        "command": f'"{sys.executable}" -c "import json,sys; '
                   'ctx=json.load(sys.stdin); '
                   'print(\'hook saw\', ctx[\'event\'], ctx[\'tool\'], '
                   'ctx[\'args\'][\'path\'])"',
        "timeout_s": 10}])
    result = agent.dispatch(_call("read_file", {"path": "a.txt"}),
                            lambda *a: "yes", settings=settings)
    assert "hello" in result
    assert "[post_tool hook]" in result
    assert "hook saw post_tool read_file a.txt" in result


def test_hook_env_is_scrubbed_of_secrets(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEVAGENT_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-also-secret")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "tok-secret")
    monkeypatch.setenv("HARMLESS_VALUE", "visible")
    settings = _settings_with_hooks(post=[{
        "matcher": "*",
        "command": f'"{sys.executable}" -c "import os; '
                   'print(sorted(k for k in os.environ '
                   'if \'KEY\' in k or \'TOKEN\' in k or \'SECRET\' in k)); '
                   'print(os.environ.get(\'HARMLESS_VALUE\')); '
                   'print(os.environ.get(\'DEVAGENT_HOOK_EVENT\'))"',
        "timeout_s": 10}])
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    result = agent.dispatch(_call("read_file", {"path": "a.txt"}),
                            lambda *a: "yes", settings=settings)
    assert "sk-should-not-leak" not in result
    assert "[]" in result
    assert "visible" in result
    assert "post_tool" in result


def test_pre_hook_timeout_blocks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = _settings_with_hooks(pre=[{
        "matcher": "*",
        "command": f'"{sys.executable}" -c "import time; time.sleep(5)"',
        "timeout_s": 1}])
    result = agent.dispatch(
        _call("write_file", {"path": "a.txt", "content": "x"}),
        lambda *a: "yes", settings=settings)
    assert "blocked by pre_tool hook" in result
    assert "timed out" in result
    assert not (tmp_path / "a.txt").exists()


def test_hook_matcher_alternatives_and_nonmatching(tmp_path, monkeypatch):
    assert project_settings.hook_matches("Edit|Write", "write_file")
    assert project_settings.hook_matches("write_*", "write_file")
    assert project_settings.hook_matches("", "run_bash")
    assert not project_settings.hook_matches("run_bash", "read_file")
    monkeypatch.chdir(tmp_path)
    settings = _settings_with_hooks(pre=[{
        "matcher": "run_bash", "command": "exit 1", "timeout_s": 5}])
    result = agent.dispatch(
        _call("write_file", {"path": "a.txt", "content": "x"}),
        lambda *a: "yes", settings=settings)
    assert result.startswith("created")
    assert (tmp_path / "a.txt").exists()


def test_rules_and_hooks_loaded_from_project_file_in_dispatch(
        tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    project_settings.save_settings(str(tmp_path), {
        "permissions": {"rules": [{"effect": "allow",
                                    "pattern": "Write(docs/**)"}]},
        "hooks": {"pre_tool": [], "post_tool": []}})
    asked = []
    result = agent.dispatch(
        _call("write_file", {"path": "docs/a.md", "content": "x"}),
        lambda *a: asked.append(a) or "no")
    assert result.startswith("created")
    assert asked == []  # allow rule: no prompt


# ----------------------------------------------------------------------
# Checkpoints
# ----------------------------------------------------------------------

def _store(tmp_path, session="s1"):
    return CheckpointStore(str(tmp_path / "state"), str(tmp_path / "proj"),
                           session)


def test_checkpoint_restore_modified_and_delete_created(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("before\n", encoding="utf-8")
    store = _store(tmp_path)
    manager = CheckpointManager(store, label="turn one")
    assert manager.snapshot_before(str(proj / "a.txt")) is True
    # Same file again in the same turn: no re-snapshot, original kept.
    (proj / "a.txt").write_text("changed\n", encoding="utf-8")
    assert manager.snapshot_before(str(proj / "a.txt")) is False
    # A later file in the same turn is added before its first mutation.
    assert manager.snapshot_before(str(proj / "b.txt")) is False
    (proj / "b.txt").write_text("new\n", encoding="utf-8")

    listed = store.list()
    assert len(listed) == 1
    assert listed[0]["label"] == "turn one"
    assert {f["path"] for f in listed[0]["files"]} == {"a.txt", "b.txt"}

    report = store.rollback()
    assert report["restored"] == ["a.txt"]
    assert report["deleted"] == ["b.txt"]
    assert (proj / "a.txt").read_text(encoding="utf-8") == "before\n"
    assert not (proj / "b.txt").exists()


def test_checkpoint_rollback_state_persists_and_repeats(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    target = proj / "a.txt"
    target.write_text("before", encoding="utf-8")
    store = _store(tmp_path)
    CheckpointManager(store, label="turn").snapshot_before(str(target))
    target.write_text("after", encoding="utf-8")
    assert store.list()[0]["rolled_back_at"] is None
    assert store.list()[0]["rollback_count"] == 0

    report = store.rollback()
    assert report["rollback_count"] == 1
    # State survives a fresh store (reload) and rollback stays repeatable.
    listed = _store(tmp_path).list()[0]
    assert listed["rolled_back_at"]
    assert listed["rollback_count"] == 1
    target.write_text("after again", encoding="utf-8")
    report = store.rollback()
    assert report["restored"] == ["a.txt"]
    assert report["rollback_count"] == 2
    assert _store(tmp_path).list()[0]["rollback_count"] == 2


def test_checkpoint_binary_roundtrip_and_size_skip(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    blob = bytes(range(256)) * 4
    (proj / "bin.dat").write_bytes(blob)
    big = proj / "big.txt"
    big.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    store = _store(tmp_path)
    manager = CheckpointManager(store)
    manager.snapshot_before(str(proj / "bin.dat"))
    manager.snapshot_before(str(big))
    summary = store.list()[0]
    by_path = {f["path"]: f for f in summary["files"]}
    assert by_path["bin.dat"]["binary"] is True
    assert by_path["big.txt"]["skipped"]
    assert summary["skipped_count"] == 1

    (proj / "bin.dat").write_bytes(b"other")
    big.write_bytes(b"small now")
    report = store.rollback(1)
    assert report["restored"] == ["bin.dat"]
    assert [s["path"] for s in report["skipped"]] == ["big.txt"]
    assert (proj / "bin.dat").read_bytes() == blob
    assert big.read_bytes() == b"small now"  # skipped: untouched


def test_checkpoint_cap_prunes_oldest(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("x", encoding="utf-8")
    store = _store(tmp_path)
    for i in range(MAX_CHECKPOINTS + 3):
        manager = CheckpointManager(store, label=f"turn {i}")
        manager.snapshot_before(str(proj / "a.txt"))
    listed = store.list()
    assert len(listed) == MAX_CHECKPOINTS
    assert listed[0]["label"] == f"turn {MAX_CHECKPOINTS + 2}"
    assert listed[-1]["label"] == "turn 3"


def test_checkpoint_rollback_selector_by_number_and_id_prefix(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    target = proj / "a.txt"
    target.write_text("v1", encoding="utf-8")
    store = _store(tmp_path)
    CheckpointManager(store, label="first").snapshot_before(str(target))
    target.write_text("v2", encoding="utf-8")
    CheckpointManager(store, label="second").snapshot_before(str(target))
    target.write_text("v3", encoding="utf-8")

    assert store.rollback(99) is None
    assert store.rollback("no-such-id") is None
    report = store.rollback(2)  # second newest = first turn
    assert report["label"] == "first"
    assert target.read_text(encoding="utf-8") == "v1"
    newest_id = store.list()[0]["id"]
    report = store.rollback(newest_id[:-1])  # unique id prefix
    assert report["checkpoint_id"] == newest_id
    assert target.read_text(encoding="utf-8") == "v2"


def test_dispatch_snapshots_before_write_via_manager(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("old\n", encoding="utf-8")
    from devagent.tools.fs import read_file
    read_file("a.txt")  # arm the read-before-write gate
    store = CheckpointStore(str(tmp_path / "state"), str(tmp_path), "chat1")
    manager = CheckpointManager(store, label="edit a")
    events = []
    result = agent.dispatch(
        _call("write_file", {"path": "a.txt", "content": "new\n"}),
        lambda *a: "yes", on_event=lambda k, d: events.append((k, d)),
        checkpoint_manager=manager, settings=project_settings.empty_settings())
    assert result.startswith("overwrote")
    assert [k for k, _ in events].count("checkpoint") == 1
    assert store.rollback()["restored"] == ["a.txt"]
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "old\n"


# ----------------------------------------------------------------------
# Web endpoints
# ----------------------------------------------------------------------

@contextmanager
def _running_server(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(tmp_path / ".state"))
    server, session = webui.create_server(str(tmp_path), host="127.0.0.1",
                                          port=0)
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


def _request(server, method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-Devagent-Token": server.token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(
        "127.0.0.1", server.server_address[1], timeout=5)
    try:
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    finally:
        conn.close()


def test_web_project_settings_get_save_and_validation(tmp_path, monkeypatch):
    with _running_server(tmp_path, monkeypatch) as (server, session):
        status, data = _request(server, "GET", "/api/project-settings")
        assert status == 200
        assert data["exists"] is False
        assert data["settings"]["permissions"]["rules"] == []

        payload = {"settings": {
            "permissions": {"rules": [
                {"effect": "allow", "pattern": "Bash(npm test:*)"},
                {"effect": "deny", "pattern": "Read(.env)"}]},
            "hooks": {"pre_tool": [{"matcher": "run_bash",
                                     "command": "python check.py",
                                     "timeout_s": 5}],
                      "post_tool": []},
            "mcpServers": {}}}
        status, data = _request(server, "POST", "/api/project-settings",
                                payload)
        assert status == 200 and data["ok"] is True
        on_disk = json.loads((tmp_path / ".devagent" / "settings.json")
                             .read_text(encoding="utf-8"))
        assert on_disk == payload["settings"]

        status, data = _request(server, "GET", "/api/project-settings")
        assert data["exists"] is True
        assert data["settings"] == payload["settings"]

        for bad in (
                {"settings": {"permissions": {"rules": [
                    {"effect": "allow", "pattern": "Nope(x)"}]}}},
                {"settings": {"permissions": {"rules": [
                    {"effect": "sometimes", "pattern": "Bash(ls)"}]}}},
                {"settings": {"hooks": {"pre_tool": [
                    {"matcher": "*", "command": "", "timeout_s": 5}]}}},
                {"settings": {"hooks": {"post_tool": [
                    {"matcher": "*", "command": "true",
                     "timeout_s": 0}]}}}):
            status, data = _request(server, "POST", "/api/project-settings",
                                    bad)
            assert status == 400, bad
            assert data["message"]
        # Failed saves never clobber the good file.
        assert json.loads((tmp_path / ".devagent" / "settings.json")
                          .read_text(encoding="utf-8")) == payload["settings"]


def test_web_checkpoints_list_and_rollback(tmp_path, monkeypatch):
    with _running_server(tmp_path, monkeypatch) as (server, session):
        status, data = _request(server, "GET", "/api/checkpoints")
        assert status == 200 and data["checkpoints"] == []

        target = tmp_path / "a.txt"
        target.write_text("before\n", encoding="utf-8")
        store = CheckpointStore(session.state_dir, str(tmp_path),
                                session.active_chat_id)
        manager = CheckpointManager(store, label="web turn")
        manager.snapshot_before(str(target))
        manager.snapshot_before(str(tmp_path / "made.txt"))
        target.write_text("after\n", encoding="utf-8")
        (tmp_path / "made.txt").write_text("new\n", encoding="utf-8")

        status, data = _request(server, "GET", "/api/checkpoints")
        assert status == 200
        assert len(data["checkpoints"]) == 1
        checkpoint_id = data["checkpoints"][0]["id"]
        assert session.snapshot()["checkpoints"][0]["id"] == checkpoint_id

        status, data = _request(server, "POST", "/api/checkpoints/rollback",
                                {"id": "missing"})
        assert status == 404

        status, data = _request(server, "POST", "/api/checkpoints/rollback",
                                {"id": checkpoint_id})
        assert status == 200 and data["ok"] is True
        assert data["report"]["restored"] == ["a.txt"]
        assert data["report"]["deleted"] == ["made.txt"]
        assert target.read_text(encoding="utf-8") == "before\n"
        assert not (tmp_path / "made.txt").exists()
        # Rollback note: filename anchored between Persian words on its
        # own line, never at a line edge where bidi order flips.
        note = [i for i in session.timeline if i["kind"] == "note"][-1]
        lines = note["content"].splitlines()
        assert "فایل made.txt حذف شد، چون در آن نوبت ساخته شده بود." in lines
        assert "فایل a.txt بازیابی شد." in lines
        for line in lines:
            assert not line[:1].isascii() or not line[:1].isalnum(), line


def test_web_turn_creates_checkpoint_for_active_chat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state_dir = str(tmp_path / ".state")
    target = tmp_path / "a.txt"
    target.write_text("before\n", encoding="utf-8")

    def fake_run_agent(messages, ask_user, on_event=None, mode="build",
                       stop_event=None, stream=False, usage_out=None,
                       checkpoint_manager=None):
        assert checkpoint_manager is not None
        checkpoint_manager.snapshot_before(str(target))
        target.write_text("after\n", encoding="utf-8")
        return "done"

    monkeypatch.setattr(webui, "run_agent", fake_run_agent)
    session = webui.AgentSession(str(tmp_path), state_dir=state_dir)
    try:
        session.start_turn("edit a.txt")
        for _ in range(200):
            if not session.busy:
                break
            threading.Event().wait(0.01)
        assert not session.busy
        checkpoints = session.list_checkpoints()["checkpoints"]
        assert len(checkpoints) == 1
        assert checkpoints[0]["label"] == "edit a.txt"
        report = session.rollback_checkpoint(checkpoints[0]["id"])["report"]
        assert report["restored"] == ["a.txt"]
        assert target.read_text(encoding="utf-8") == "before\n"
    finally:
        session.close()


# ----------------------------------------------------------------------
# CLI commands
# ----------------------------------------------------------------------

def test_cli_help_and_checkpoint_helpers(tmp_path, capsys):
    assert "/checkpoints" in cli.HELP
    assert "/rollback" in cli.HELP
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("v1", encoding="utf-8")
    store = _store(tmp_path)
    cli._print_checkpoints(store)
    assert "no checkpoints" in capsys.readouterr().out
    CheckpointManager(store, label="cli turn").snapshot_before(
        str(proj / "a.txt"))
    (proj / "a.txt").write_text("v2", encoding="utf-8")
    cli._print_checkpoints(store)
    out = capsys.readouterr().out
    assert "cli turn" in out and "a.txt" in out
    assert "not snapshotted" in out
    assert cli._rollback(store, "1") is True
    out = capsys.readouterr().out
    assert "restored: a.txt" in out
    assert (proj / "a.txt").read_text(encoding="utf-8") == "v1"
    assert cli._rollback(store, "nope") is False


def test_cli_repl_checkpoints_and_rollback_commands(
        tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(tmp_path / ".state"))
    monkeypatch.setattr(cli.llm, "API_KEY", "test-key")
    monkeypatch.setattr(cli, "build_system_prompt", lambda: "SYSTEM")
    monkeypatch.setattr(cli, "project_snapshot",
                        lambda max_files=40: "# files\n")
    target = tmp_path / "a.txt"
    target.write_text("before\n", encoding="utf-8")

    def fake_run_agent(messages, ask_user, on_event=None, on_text=None,
                       usage_out=None, checkpoint_manager=None,
                       mcp_manager=None, max_parallel_subagents=4):
        assert checkpoint_manager is not None
        if checkpoint_manager.snapshot_before(str(target)):
            on_event("checkpoint",
                     {"checkpoint": checkpoint_manager.summary()})
        target.write_text("after\n", encoding="utf-8")
        return "done"

    monkeypatch.setattr(cli, "run_agent", fake_run_agent)
    answers = iter(["edit a.txt", "/checkpoints", "/rollback", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert cli.main(["--cwd", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "checkpoint" in out
    assert "restored: a.txt" in out
    assert target.read_text(encoding="utf-8") == "before\n"


def test_checkpoint_changes_diff_and_full_label(tmp_path, monkeypatch):
    long_label = "پیام کاربر " * 40
    with _running_server(tmp_path, monkeypatch) as (server, session):
        target = tmp_path / "a.txt"
        target.write_text("before\nkeep\n", encoding="utf-8")
        store = CheckpointStore(session.state_dir, str(tmp_path),
                                session.active_chat_id)
        manager = CheckpointManager(store, label=long_label)
        manager.snapshot_before(str(target))
        manager.snapshot_before(str(tmp_path / "made.txt"))
        target.write_text("after\nkeep\n", encoding="utf-8")
        (tmp_path / "made.txt").write_text("new\n", encoding="utf-8")
        manager.finalize()

        status, data = _request(server, "GET", "/api/checkpoints")
        assert status == 200
        # Full user message is kept, not truncated to a short label.
        assert data["checkpoints"][0]["label"] == long_label.strip()
        checkpoint_id = data["checkpoints"][0]["id"]

        status, data = _request(
            server, "GET", f"/api/checkpoints/changes?id={checkpoint_id}")
        assert status == 200
        changes = data["changes"]
        assert changes["label"] == long_label.strip()
        by_path = {f["path"]: f for f in changes["files"]}
        assert by_path["a.txt"]["status"] == "modified"
        assert "-before" in by_path["a.txt"]["diff"]
        assert "+after" in by_path["a.txt"]["diff"]
        assert by_path["made.txt"]["status"] == "created"
        assert "+new" in by_path["made.txt"]["diff"]
        assert changes["legacy"] is False
        for f in changes["files"]:
            for line in (f["diff"] or "").splitlines():
                assert not line.startswith(("--- ", "+++ ", "@@ "))

        status, _ = _request(server, "GET",
                             "/api/checkpoints/changes?id=missing")
        assert status == 404


def test_checkpoint_diff_excludes_later_turns(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = CheckpointStore(str(tmp_path / ".state"), str(tmp_path), "s1")
    target = tmp_path / "smh.txt"
    # Turn 1: create with one line. Turn 2: append a second line.
    first = CheckpointManager(store, label="create smh.txt")
    first.snapshot_before(str(target))
    target.write_text("smh\n", encoding="utf-8")
    first.finalize()
    second = CheckpointManager(store, label="append date")
    second.snapshot_before(str(target))
    target.write_text("smh\n2027-01-01\n", encoding="utf-8")
    second.finalize()

    first_changes = store.changes(first.checkpoint_id)
    assert first_changes["legacy"] is False
    diff = first_changes["files"][0]["diff"]
    assert "+smh" in diff
    assert "2027-01-01" not in diff  # later turn must not leak in
    second_diff = store.changes(second.checkpoint_id)["files"][0]["diff"]
    assert "+2027-01-01" in second_diff
    # Rollback of the first turn still deletes the created file.
    report = store.rollback(first.checkpoint_id)
    assert report["deleted"] == ["smh.txt"]
    assert not target.exists()


def test_checkpoint_legacy_entry_flagged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = CheckpointStore(str(tmp_path / ".state"), str(tmp_path), "s1")
    target = tmp_path / "a.txt"
    target.write_text("before\n", encoding="utf-8")
    manager = CheckpointManager(store, label="old turn")
    manager.snapshot_before(str(target))  # no finalize: legacy entry
    target.write_text("after\n", encoding="utf-8")
    changes = store.changes(manager.checkpoint_id)
    assert changes["legacy"] is True
    assert "+after" in changes["files"][0]["diff"]
    for line in changes["files"][0]["diff"].splitlines():
        assert not line.startswith(("--- ", "+++ ", "@@ "))
