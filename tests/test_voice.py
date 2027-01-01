"""Persian voice input: settings storage and web wiring."""

import pathlib

import pytest

from devagent import webstore

WEB = pathlib.Path(__file__).resolve().parent.parent / "devagent" / "web"


def test_voice_language_defaults_to_persian(tmp_path):
    settings = webstore.load_settings(str(tmp_path))
    assert settings["voice_language"] == "fa-IR"


def test_voice_language_saved_and_survives_other_saves(tmp_path):
    state = str(tmp_path)
    webstore.set_general_settings(state, voice_language="en-US")
    assert webstore.load_settings(state)["voice_language"] == "en-US"
    webstore.set_max_parallel_subagents(state, 2)
    settings = webstore.load_settings(state)
    assert settings["voice_language"] == "en-US"
    assert settings["max_parallel_subagents"] == 2


@pytest.mark.parametrize("bad", ["", "fa IR", "f", "fa-IR;drop", 5, None])
def test_voice_language_validation(tmp_path, bad):
    with pytest.raises(ValueError):
        webstore.validate_voice_language(bad)


def test_broken_voice_language_in_file_falls_back(tmp_path):
    (tmp_path / "settings.json").write_text(
        '{"voice_language": "!!bad!!"}', encoding="utf-8")
    assert webstore.load_settings(str(tmp_path))["voice_language"] == "fa-IR"


def test_mic_button_and_recognition_wiring():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'id="micBtn"' in html
    assert 'id="voiceStatus"' in html
    assert 'id="voiceLanguage"' in html
    assert "webkitSpeechRecognition" in js
    assert "recognition.lang" in js
    assert "voice_language" in js
    assert "is-recording" in js
    # Transcript is inserted for editing, never auto-sent.
    assert "els.promptInput.value" in js
