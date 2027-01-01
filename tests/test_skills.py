import json
import os
from types import SimpleNamespace

import pytest

from devagent import agent, skills, webui
from devagent.context import system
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


def _write_skill(base, name, description, body):
    folder = base / ".devagent" / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n",
        encoding="utf-8")


def test_discovery_project_and_user(project):
    root, home = project
    _write_skill(root, "deploy", "Deploy this project", "Run make ship.")
    _write_skill(home, "review", "Review code", "Check tests first.")
    found = skills.discover_skills(str(root), home=str(home))
    assert found["errors"] == []
    by_name = {s["name"]: s for s in found["skills"]}
    assert by_name["deploy"]["scope"] == "project"
    assert by_name["review"]["scope"] == "user"
    assert all(s["effective"] for s in found["skills"])


def test_project_wins_name_clash(project):
    root, home = project
    _write_skill(root, "deploy", "Project deploy", "PROJECT BODY")
    _write_skill(home, "deploy", "User deploy", "USER BODY")
    status = skills.skills_status(str(root), home=str(home))
    rows = [s for s in status["skills"] if s["name"] == "deploy"]
    assert [(s["scope"], s["effective"]) for s in rows] == [
        ("project", True), ("user", False)]
    loaded = skills.load_skill("deploy", str(root), home=str(home))
    assert "PROJECT BODY" in loaded and "USER BODY" not in loaded


def test_prompt_lists_names_and_descriptions_only(project):
    root, home = project
    _write_skill(root, "deploy", "Deploy this project", "SECRET BODY TEXT")
    prompt = system.build_system_prompt()
    assert "# Skills" in prompt
    assert "- deploy (project): Deploy this project" in prompt
    assert "SECRET BODY TEXT" not in prompt


def test_no_skills_no_prompt_section(project):
    assert skills.skills_prompt() == ""
    assert "# Skills" not in system.build_system_prompt()


def test_load_tool_via_dispatch_no_permission_ask(project):
    root, _ = project
    _write_skill(root, "deploy", "Deploy", "Run make ship, then verify.")
    asked = []
    out = agent.dispatch(
        _call("skill", {"name": "deploy"}),
        lambda *a: asked.append(a) or "no")
    assert asked == []  # local instructions: no permission prompt
    assert '<skill name="deploy" scope="project">' in out
    assert "Run make ship, then verify." in out
    decision, _ = classify("skill", {"name": "deploy"}, set())
    assert decision == Decision.ALLOW
    assert "skill" in agent.READ_ONLY_TOOLS  # stays in plan/review


def test_load_unknown_skill_is_tool_error(project):
    root, _ = project
    _write_skill(root, "deploy", "Deploy", "Body.")
    out = agent.dispatch(_call("skill", {"name": "nope"}),
                         lambda *a: "yes")
    assert "<tool_error>" in out and "deploy" in out  # lists available


def test_rule_can_deny_skill(project):
    root, _ = project
    _write_skill(root, "deploy", "Deploy", "Body.")
    settings = {"permissions": {"rules": [
        {"effect": "deny", "pattern": "Skill(deploy)"}]},
        "hooks": {"pre_tool": [], "post_tool": []}, "mcpServers": {}}
    out = agent.dispatch(_call("skill", {"name": "deploy"}),
                         lambda *a: "yes", settings=settings)
    assert "<tool_error>denied" in out


def test_invalid_skill_reported_not_fatal(project):
    root, _ = project
    folder = root / ".devagent" / "skills" / "broken"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("no frontmatter, no description",
                                     encoding="utf-8")
    _write_skill(root, "deploy", "Deploy", "Body.")
    found = skills.discover_skills(str(root))
    assert [s["name"] for s in found["skills"]] == ["deploy"]
    assert found["errors"] and found["errors"][0]["folder"] == "broken"


def test_name_validation_blocks_traversal(project):
    root, _ = project
    for bad in ("../evil", "UPPER", "has space", "", "-lead"):
        with pytest.raises(skills.SkillError):
            skills.save_skill("project", bad, "d", "body", str(root))
    assert not (root / "evil").exists()


def test_settings_crud_roundtrip(project, tmp_path):
    root, home = project
    server, session = webui.create_server(
        str(root), host="127.0.0.1", port=0, prefetch=False,
        state_dir=str(tmp_path / "state"))
    try:
        result = session.update_skill({
            "action": "save", "scope": "project", "name": "deploy",
            "description": "Deploy this project", "body": "Run make ship."})
        assert [s["name"] for s in result["skills"]] == ["deploy"]
        path = root / ".devagent" / "skills" / "deploy" / "SKILL.md"
        assert "name: deploy" in path.read_text(encoding="utf-8")

        # Edit + rename + move to user scope in one save.
        result = session.update_skill({
            "action": "save", "scope": "user", "name": "ship-it",
            "description": "Ship it", "body": "Run make ship, verify.",
            "original_name": "deploy", "original_scope": "project"})
        assert [(s["name"], s["scope"]) for s in result["skills"]] == [
            ("ship-it", "user")]
        assert not path.exists()
        assert (home / ".devagent" / "skills" / "ship-it"
                / "SKILL.md").exists()

        result = session.update_skill({
            "action": "delete", "scope": "user", "name": "ship-it"})
        assert result["skills"] == []
        with pytest.raises(ValueError):
            session.update_skill({"action": "delete", "scope": "user",
                                  "name": "ship-it"})
        with pytest.raises(ValueError):
            session.update_skill({"action": "save", "scope": "project",
                                  "name": "Bad Name", "description": "d",
                                  "body": "b"})
    finally:
        session.close()
        server.server_close()


def test_delete_keeps_extra_files(project):
    root, _ = project
    _write_skill(root, "deploy", "Deploy", "Body.")
    extra = root / ".devagent" / "skills" / "deploy" / "checklist.md"
    extra.write_text("steps", encoding="utf-8")
    skills.delete_skill("project", "deploy", str(root))
    assert extra.exists()
    assert skills.discover_skills(str(root))["skills"] == []


def test_large_body_truncated_on_load(project):
    root, _ = project
    _write_skill(root, "big", "Big skill", "x" * (skills.MAX_BODY_CHARS + 5))
    loaded = skills.load_skill("big", str(root))
    assert "[truncated:" in loaded
    assert len(loaded) < skills.MAX_BODY_CHARS + 500
