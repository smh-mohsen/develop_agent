"""Prompt templates: registry, fill, shared-settings CRUD, web payload."""

import pytest

from devagent import prompt_templates, webstore
from devagent.cli import _all_prompt_templates, _fill_prompt_template


def test_builtin_registry_complete_and_consistent():
    templates = prompt_templates.builtin_templates()
    ids = [t["id"] for t in templates]
    assert len(ids) == len(set(ids)) >= 12
    for expected in ("explain-code", "review-code", "fix-bug", "write-tests",
                     "refactor-safely", "design-first", "step-by-step",
                     "expert-role", "structured-output", "few-shot",
                     "self-critique", "rubber-duck"):
        assert expected in ids
    for template in templates:
        assert template["builtin"] is True
        assert template["title"] and template["description"]
        keys = prompt_templates.placeholder_keys(template["body"])
        assert keys == [f["key"] for f in template["fields"]]
        assert all(f["label"] for f in template["fields"])


def test_builtin_copies_do_not_mutate_registry():
    first = prompt_templates.builtin_templates()
    first[0]["title"] = "changed"
    first[0]["fields"][0]["label"] = "changed"
    assert prompt_templates.builtin_templates()[0]["title"] != "changed"


def test_fill_template_replaces_and_keeps_unknown():
    body = "سلام {{name}}، {{ task }} را انجام بده {{missing}}"
    assert prompt_templates.fill_template(
        body, {"name": "علی", "task": "تست"}) == \
        "سلام علی، تست را انجام بده {{missing}}"


def test_user_template_fields_derived_from_body():
    template = prompt_templates.validate_user_template({
        "title": "قالب من", "description": "توضیح",
        "body": "{{a}} و {{b}} و {{a}}"})
    assert [f["key"] for f in template["fields"]] == ["a", "b"]
    assert template["builtin"] is False


@pytest.mark.parametrize("raw", [
    {"title": "", "body": "x"},
    {"title": "x", "body": "  "},
    {"title": "x" * 81, "body": "x"},
    {"title": "x", "body": "x" * 8001},
    "not-a-dict",
])
def test_user_template_validation(raw):
    with pytest.raises(ValueError):
        prompt_templates.validate_user_template(raw)


def test_settings_crud_roundtrip(tmp_path):
    state = str(tmp_path)
    saved = webstore.upsert_prompt_template(state, {
        "title": "قالب من", "description": "د",
        "body": "انجام بده {{task}}"})
    template = saved["prompt_templates"][0]
    assert template["id"].startswith("user-")
    assert [f["key"] for f in template["fields"]] == ["task"]

    saved = webstore.upsert_prompt_template(state, {
        "id": template["id"], "title": "عنوان تازه", "body": "{{x}}"})
    assert len(saved["prompt_templates"]) == 1
    assert saved["prompt_templates"][0]["title"] == "عنوان تازه"

    # Provider/general saves must not wipe user templates.
    webstore.set_max_parallel_subagents(state, 2)
    assert webstore.load_settings(state)["prompt_templates"]

    saved = webstore.delete_prompt_template(state, template["id"])
    assert saved["prompt_templates"] == []
    with pytest.raises(ValueError):
        webstore.delete_prompt_template(state, template["id"])


def test_replace_all_and_limits(tmp_path):
    state = str(tmp_path)
    saved = webstore.save_prompt_templates(state, [
        {"title": "یک", "body": "{{a}}"},
        {"title": "دو", "body": "بدون جای خالی"}])
    assert [t["title"] for t in saved["prompt_templates"]] == ["یک", "دو"]
    with pytest.raises(ValueError):
        webstore.save_prompt_templates(state, [
            {"title": str(i), "body": "x"} for i in range(51)])


def test_broken_stored_templates_drop_out(tmp_path):
    state = str(tmp_path)
    webstore._write_json(webstore.settings_path(state), {
        "prompt_templates": [{"title": "", "body": ""},
                             {"title": "خوب", "body": "{{a}}"}, "junk"]})
    loaded = webstore.load_settings(state)["prompt_templates"]
    assert [t["title"] for t in loaded] == ["خوب"]


def test_cli_list_and_fill(tmp_path):
    state = str(tmp_path)
    webstore.upsert_prompt_template(state, {
        "title": "قالب من", "body": "سلام {{name}}"})
    ids = [t["id"] for t in _all_prompt_templates(state)]
    assert "explain-code" in ids and len(ids) == 13
    answers = iter(["علی"])
    filled = _fill_prompt_template(
        state, "قالب من", input_fn=lambda prompt: next(answers))
    assert filled == "سلام علی"
    assert _fill_prompt_template(state, "nope", input_fn=lambda p: "") is None


def test_web_payload_and_update(tmp_path, monkeypatch):
    from devagent import webui
    monkeypatch.chdir(tmp_path)
    server, session = webui.create_server(
        str(tmp_path), host="127.0.0.1", port=0, prefetch=False,
        state_dir=str(tmp_path / "state"))
    try:
        info = session.prompt_templates_info()
        assert len(info["builtin"]) >= 12
        assert info["custom"] == []
        result = session.update_prompt_templates([
            {"title": "شخصی", "description": "د", "body": "{{task}}"}])
        assert result["custom"][0]["title"] == "شخصی"
        assert result["custom"][0]["fields"][0]["key"] == "task"
        payload = session.settings_info()["settings"]
        assert payload["prompt_templates"][0]["title"] == "شخصی"
        with pytest.raises(ValueError):
            session.update_prompt_templates([{"title": "", "body": "x"}])
    finally:
        session.close()
        server.server_close()
