import json
from types import SimpleNamespace

import pytest

from devagent import agent, webui
from devagent.context import memory, system
from devagent.tools.permissions import Decision, classify


def _call(name, args, call_id="c1"):
    return SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)))


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    home = tmp_path / "home"
    (home / ".devagent").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    return tmp_path, home


def test_loading_order_user_project_devagent_notes(project):
    root, home = project
    (home / ".devagent" / "AGENTS.md").write_text("USER RULE", encoding="utf-8")
    (root / "AGENTS.md").write_text("PROJECT RULE", encoding="utf-8")
    (root / "DEVAGENT.md").write_text("DEVAGENT RULE", encoding="utf-8")
    memory.write_notes(str(root), ["tests run with pytest"])
    loaded = memory.load_project_memory()
    order = [loaded.index(x) for x in
             ("USER RULE", "PROJECT RULE", "DEVAGENT RULE",
              "tests run with pytest")]
    assert order == sorted(order)
    assert '<user_instructions source="~/.devagent/AGENTS.md">' in loaded
    assert '<project_instructions source="DEVAGENT.md">' in loaded
    assert '<memory_notes source=".devagent/memory.md">' in loaded


def test_missing_files_are_silent(project):
    assert memory.load_project_memory() == ""
    status = memory.memory_status()
    assert status["notes"] == []
    assert all(not s["exists"] for s in status["instructions"])


def test_notes_capped_in_prompt(project):
    root, _ = project
    memory.write_notes(str(root), ["x" * 500] * 30)
    loaded = memory.load_memory_notes()
    assert "[truncated:" in loaded
    assert len(loaded) < memory.MAX_NOTES_CHARS + 500


def test_remember_appends_dedupes_and_validates(project):
    root, _ = project
    assert "remembered" in memory.append_note("  deploy   via  make ship ")
    assert memory.read_notes(str(root)) == ["deploy via make ship"]
    assert "already remembered" in memory.append_note("deploy via make ship")
    assert memory.read_notes(str(root)) == ["deploy via make ship"]
    with pytest.raises(ValueError):
        memory.append_note("   ")
    with pytest.raises(ValueError):
        memory.append_note("y" * (memory.MAX_NOTE_CHARS + 1))


def test_remember_permission_asks_and_rules_apply(project):
    decision, why = classify("remember", {"note": "fact"}, set(), rules=[])
    assert decision == Decision.ASK and "memory.md" in why
    allow = [{"effect": "allow", "pattern": "Remember"}]
    assert classify("remember", {"note": "fact"}, set(),
                    rules=allow)[0] == Decision.ALLOW
    deny = [{"effect": "deny", "pattern": "Remember(secret*)"}]
    assert classify("remember", {"note": "secret plan"}, set(),
                    rules=deny)[0] == Decision.DENY
    # "always" is remembered for the session
    assert classify("remember", {"note": "fact"},
                    {"remember:project"}, rules=[])[0] == Decision.ALLOW


def test_remember_dispatch_permission_and_checkpoint(project):
    root, _ = project
    asked = []
    result = agent.dispatch(
        _call("remember", {"note": "api base is /v2"}),
        lambda name, args, why: asked.append(name) or "yes")
    assert asked == ["remember"]
    assert "remembered" in result
    assert memory.read_notes(str(root)) == ["api base is /v2"]
    # denied: nothing written
    result = agent.dispatch(
        _call("remember", {"note": "nope"}, "c2"), lambda *a: "no")
    assert "denied" in result
    assert memory.read_notes(str(root)) == ["api base is /v2"]
    # plan mode: remember is mutating, excluded
    result = agent.dispatch(
        _call("remember", {"note": "nope"}, "c3"), lambda *a: "yes",
        mode="plan")
    assert "not available in plan mode" in result


def test_remember_checkpoint_snapshots_memory_file(project, tmp_path):
    from devagent.checkpoints import CheckpointManager, CheckpointStore
    root, _ = project
    memory.write_notes(str(root), ["old fact"])
    store = CheckpointStore(str(tmp_path / "state"), str(root), "s1")
    manager = CheckpointManager(store, "remember something")
    agent.dispatch(_call("remember", {"note": "new fact"}),
                   lambda *a: "yes", checkpoint_manager=manager)
    manager.finalize()
    summary = store.summary(manager.checkpoint)
    paths = [f["path"] for f in summary["files"]]
    assert ".devagent/memory.md" in paths


def test_prompt_includes_memory_and_guidance(project):
    root, home = project
    (home / ".devagent" / "AGENTS.md").write_text("USER RULE", encoding="utf-8")
    memory.write_notes(str(root), ["staging is on port 9000"])
    prompt = system.build_system_prompt()
    assert "USER RULE" in prompt
    assert "staging is on port 9000" in prompt
    assert "remember tool" in prompt


def test_subagent_gets_same_memory(project, monkeypatch):
    root, _ = project
    (root / "AGENTS.md").write_text("PROJECT RULE", encoding="utf-8")
    memory.write_notes(str(root), ["db is postgres"])
    seen = {}

    def handler(messages, tools):
        text = "\n".join(str(m.get("content") or "") for m in messages)
        if "Subagent assignment" in text:
            seen["sub"] = text
            seen["tools"] = [t["function"]["name"] for t in tools]
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content="report", tool_calls=None),
                finish_reason="stop")], usage=None)
        if "subagent explore report" in text:
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content="done", tool_calls=None),
                finish_reason="stop")], usage=None)
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=None, tool_calls=[_call(
                "task", {"task": "look", "subagent_type": "explore"}, "t1")]),
            finish_reason="stop")], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kw: handler(kw["messages"], kw.get("tools") or []))))
    monkeypatch.setattr(agent, "client", client)
    messages = [{"role": "system", "content": "S"},
                {"role": "user", "content": "delegate"}]
    assert agent.run_agent(messages, lambda *a: "yes") == "done"
    assert "PROJECT RULE" in seen["sub"]
    assert "db is postgres" in seen["sub"]
    assert "remember" not in seen["tools"]  # explore is read-only


def test_web_memory_payload_and_save(project, tmp_path):
    root, home = project
    (root / "AGENTS.md").write_text("PROJECT RULE", encoding="utf-8")
    server, session = webui.create_server(
        str(root), host="127.0.0.1", port=0, prefetch=False,
        state_dir=str(tmp_path / "state"))
    try:
        info = session.memory_info()
        labels = {s["label"]: s["exists"] for s in info["instructions"]}
        assert labels["AGENTS.md"] is True
        assert labels["~/.devagent/AGENTS.md"] is False
        assert info["notes"] == []
        saved = session.update_memory_notes(["fact one", "fact two"])
        assert saved["notes"] == ["fact one", "fact two"]
        assert memory.read_notes(str(root)) == ["fact one", "fact two"]
        # edit + delete through the same save path
        saved = session.update_memory_notes(["fact one edited"])
        assert saved["notes"] == ["fact one edited"]
        with pytest.raises(ValueError):
            session.update_memory_notes(["x" * 501])
    finally:
        session.close()
        server.server_close()
