"""Multiple providers: store CRUD, migration, masking, CLI switching."""

import json
from pathlib import Path

import pytest

from devagent import cli, llm, webstore, webui


@pytest.fixture(autouse=True)
def _restore_llm():
    saved = (llm.API_KEY, llm.BASE_URL, llm.MODEL)
    yield
    llm.configure(api_key=saved[0], base_url=saved[1], model=saved[2])


def _add(state, name, model="m1", key="sk-one-1111", **extra):
    return webstore.upsert_provider(state, {
        "name": name, "base_url": f"https://{name.lower()}.test/v1",
        "model": model, "api_key": key, **extra})


def test_provider_crud_and_active_switching(tmp_path):
    state = str(tmp_path / "state")
    saved = _add(state, "Alpha")
    assert len(saved["providers"]) == 1
    alpha = saved["providers"][0]
    assert saved["active_provider_id"] == alpha["id"]  # first is active

    saved = _add(state, "Beta", model="m2", key="sk-two-2222")
    beta = saved["providers"][1]
    assert saved["active_provider_id"] == alpha["id"]  # not auto-switched

    saved = webstore.set_active_provider(state, beta["id"])
    assert saved["active_provider_id"] == beta["id"]
    assert saved["model"] == "m2" and saved["api_key"] == "sk-two-2222"

    # Edit keeps the stored key when api_key is blank.
    saved = webstore.upsert_provider(state, {
        "id": beta["id"], "name": "Beta", "model": "m3",
        "base_url": beta["base_url"], "api_key": ""})
    edited = webstore.find_provider(saved, "beta")
    assert edited["model"] == "m3" and edited["api_key"] == "sk-two-2222"

    # Clear key explicitly; make_active on save switches.
    saved = webstore.upsert_provider(state, {
        "id": alpha["id"], "name": "Alpha", "model": "m1",
        "base_url": alpha["base_url"], "make_active": True},
        clear_api_key=True)
    assert saved["active_provider_id"] == alpha["id"]
    assert webstore.find_provider(saved, "Alpha")["api_key"] == ""

    # Active provider cannot be deleted; inactive can.
    with pytest.raises(ValueError):
        webstore.delete_provider(state, alpha["id"])
    saved = webstore.delete_provider(state, beta["id"])
    assert [p["name"] for p in saved["providers"]] == ["Alpha"]

    # Duplicate names and bad fields are rejected.
    with pytest.raises(ValueError):
        _add(state, "alpha")
    with pytest.raises(ValueError):
        webstore.upsert_provider(state, {
            "name": "Bad", "base_url": "not-a-url", "model": "m"})
    with pytest.raises(ValueError):
        webstore.set_active_provider(state, "missing")


def test_legacy_settings_migrate_to_provider(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "settings.json").write_text(json.dumps({
        "api_key": "sk-legacy-9999",
        "base_url": "https://api.gapgpt.ir/v1",
        "model": "gpt-6-luna",
        "price_input_per_1m": 2,
    }), encoding="utf-8")
    saved = webstore.load_settings(str(state))
    assert len(saved["providers"]) == 1
    provider = saved["providers"][0]
    assert provider["name"] == "Gapgpt"
    assert provider["api_key"] == "sk-legacy-9999"
    assert provider["model"] == "gpt-6-luna"
    assert saved["active_provider_id"] == provider["id"]
    assert saved["price_input_per_1m"] == 2.0
    # Stable id across loads, and saving persists the new shape.
    assert webstore.load_settings(str(state))["providers"][0]["id"] \
        == provider["id"]
    webstore.save_settings(str(state), saved)
    raw = json.loads((state / "settings.json").read_text(encoding="utf-8"))
    assert raw["providers"][0]["api_key"] == "sk-legacy-9999"
    assert raw["active_provider_id"] == provider["id"]


def test_legacy_save_updates_active_provider_only(tmp_path):
    state = str(tmp_path / "state")
    _add(state, "Alpha")
    saved = _add(state, "Beta", model="m2")
    beta = saved["providers"][1]
    webstore.set_active_provider(state, beta["id"])
    # CLI /model style: full dict with legacy model edited.
    merged = dict(webstore.load_settings(state))
    merged["model"] = "m2-new"
    saved = webstore.save_settings(state, merged)
    assert webstore.find_provider(saved, "Beta")["model"] == "m2-new"
    assert webstore.find_provider(saved, "Alpha")["model"] == "m1"
    # Legacy-only save also lands on the active provider.
    saved = webstore.save_settings(state, {"model": "m2-final"})
    assert webstore.find_provider(saved, "Beta")["model"] == "m2-final"
    assert len(saved["providers"]) == 2


def test_apply_saved_settings_uses_active_provider(tmp_path):
    state = str(tmp_path / "state")
    _add(state, "Alpha", model="m1", key="sk-alpha-1111")
    saved = _add(state, "Beta", model="m2", key="")
    webstore.set_active_provider(state, saved["providers"][1]["id"])
    llm.configure(api_key="sk-env", model="env-model",
                  base_url="https://env.test/v1")
    webstore.apply_saved_settings(state)
    assert llm.MODEL == "m2"
    assert llm.BASE_URL == "https://beta.test/v1"
    assert llm.API_KEY is None  # no key leaks from the other provider


def test_settings_payload_masks_provider_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = str(tmp_path / "state")
    _add(state, "Alpha", key="sk-secret-4321")
    session = webui.AgentSession(str(tmp_path), prefetch=False,
                                 state_dir=state)
    try:
        payload = session.settings_info()["settings"]
        assert payload["providers"][0]["has_api_key"] is True
        assert payload["providers"][0]["api_key_hint"] == "…4321"
        assert "sk-secret-4321" not in json.dumps(payload)
        # Switch active through the session API.
        saved = _add(state, "Beta", model="m2", key="sk-beta-8765")
        beta = saved["providers"][1]
        result = session.set_active_provider(beta["id"])
        assert llm.MODEL == "m2" and llm.API_KEY == "sk-beta-8765"
        assert "sk-beta-8765" not in json.dumps(result)
        with pytest.raises(ValueError):
            session.delete_provider(beta["id"])  # active
        result = session.delete_provider(
            result["settings"]["providers"][0]["id"])
        assert [p["name"] for p in result["settings"]["providers"]] == ["Beta"]
    finally:
        session.close()


def test_cli_provider_list_and_switch(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(state))
    monkeypatch.setenv("DEVAGENT_API_KEY", "sk-test")
    _add(str(state), "Alpha", model="m1")
    _add(str(state), "Beta", model="m2", key="sk-beta-2222")
    inputs = iter(["/provider", "/provider Beta", "/provider", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    assert cli.main(["--cwd", str(tmp_path), "--no-prefetch"]) == 0
    out = capsys.readouterr().out
    assert "* Alpha" in out and "Beta" in out
    assert "provider switched to Beta" in out
    assert "* Beta" in out
    saved = webstore.load_settings(str(state))
    assert webstore.active_provider(saved)["name"] == "Beta"
    assert llm.MODEL == "m2"


def test_settings_modal_markup_and_menu_wiring():
    root = Path(webui.STATIC_ROOT)
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    css = (root / "app.css").read_text(encoding="utf-8")
    # Gear button bottom-right opens the modal; no header settings button.
    assert 'id="settingsGearBtn"' in html
    assert 'id="settingsBtn"' not in html
    assert ".settings-gear-btn" in css
    assert "position: fixed" in css
    # Right-side menu with the four sections, one visible at a time.
    for name in ("connection", "rules", "hooks", "mcp"):
        assert f'data-settings-menu="{name}"' in html
        assert f'data-settings-section="{name}"' in html
    assert html.index('data-settings-menu="connection"') \
        < html.index('data-settings-section="connection"')
    assert 'data-settings-section="rules" aria-labelledby="rulesTitle" hidden' in html
    assert "showSettingsSection" in js
    assert 'querySelectorAll("[data-settings-menu]")' in js
    assert 'querySelectorAll("[data-settings-section]")' in js
    # Provider management lives in the connection section only.
    assert 'id="providerList"' in html
    assert 'id="addProviderBtn"' in html
    assert 'id="providerEditor"' in html
    assert "/api/providers" in js
    assert "/api/providers/active" in js
    assert "/api/providers/delete" in js
    # No provider/model controls in header or composer.
    assert 'id="modelBtn"' not in html
    assert 'id="modelCombo"' not in html
    assert "changeModel" not in js
    assert "renderModelMenu" not in js
    # Read-only active model label stays in the header.
    assert 'id="topModelName"' in html
