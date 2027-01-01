"""On-device Persian voice input (TinyASR): model wiring and web UI.

The browser downloads the model files directly from Hugging Face
after consent, verifies them, and caches them unpacked; recognition
runs locally in a worker. These tests pin the URLs, sizes and hashes,
the CSP allowances, the bundled WASM assets, and the removal of the
old browser speech-recognition path and its language setting.
"""

import http.client
import inspect
import json
import pathlib
import threading
from contextlib import contextmanager

from devagent import webstore, webui

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB = ROOT / "devagent" / "web"

FA_URL = ("https://huggingface.co/TelegramMessenger/TinyASR/resolve/"
          "main/models/fa.tzf.gz")
VAD_URL = ("https://huggingface.co/TelegramMessenger/TinyASR/resolve/"
           "main/models/silero_vad.onnx.gz")
FA_GZ_SIZE = 35815690
FA_SIZE = 40114515
FA_SHA256 = ("a80a02ad9ebf8d07b44ab748f7117a76406dab060b4db24d919095e4a"
             "ab18d8e")
VAD_GZ_SIZE = 1936861
VAD_SIZE = 2204103
VAD_SHA256 = ("f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b"
              "448e09b31")


def _read(name):
    return (WEB / name).read_text(encoding="utf-8")


@contextmanager
def _running_server(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEVAGENT_STATE_DIR", str(tmp_path / ".devagent-state"))
    server, session = webui.create_server(
        str(tmp_path), host="127.0.0.1", port=0, prefetch=False)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        session.close()
        server.server_close()
        thread.join(timeout=3)


def _request(server, method, path, body=None):
    headers = {"X-Devagent-Token": server.token}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(
        "127.0.0.1", server.server_address[1], timeout=5)
    try:
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    finally:
        conn.close()


def test_model_urls_sizes_and_hashes_are_pinned():
    js = _read("app.js")
    assert FA_URL in js
    assert VAD_URL in js
    for value in (FA_GZ_SIZE, FA_SIZE, VAD_GZ_SIZE, VAD_SIZE):
        assert str(value) in js
    assert FA_SHA256 in js
    assert VAD_SHA256 in js
    # The consent copy quotes the combined download size.
    assert round((FA_GZ_SIZE + VAD_GZ_SIZE) / 1_000_000, 1) == 37.8
    assert "۳۷٫۸" in _read("index.html")
    # Download, gunzip, verify and cache all happen in the browser.
    assert "DecompressionStream" in js
    assert 'crypto.subtle.digest("SHA-256"' in js
    assert "caches.open" in js
    assert "ensureSpeechModels" in js


def test_consent_progress_and_settings_elements_exist():
    html = _read("index.html")
    js = _read("app.js")
    for element_id in ("micBtn", "voiceStatus", "voiceConsentDialog",
                       "confirmVoiceDownloadBtn", "cancelVoiceConsentBtn",
                       "voiceDownloadProgress", "voiceDownloadPercent",
                       "voiceConsentError", "voiceModelStatus",
                       "deleteVoiceModelBtn"):
        assert f'id="{element_id}"' in html
    assert "Hugging Face" in html
    assert "TinyASR" in html
    # Consent is asked before the first download, progress is shown,
    # and the cached model can be deleted from settings.
    assert "openVoiceConsentDialog" in js
    assert "setVoiceProgress" in js
    assert "deleteVoiceModel" in js
    assert "speechModelsCached" in js


def test_recording_flow_wiring():
    js = _read("app.js")
    worker = _read("tinyasr.worker.js")
    assert 'new Worker("/static/tinyasr.worker.js")' in js
    assert "getUserMedia" in js
    assert "AudioWorkletNode" in js
    assert "VOICE_MAX_SECONDS = 60" in js
    assert "is-recording" in js
    assert "formatVoiceElapsed" in js
    # Transcript lands in the composer for editing, never auto-sent,
    # and a sent composer discards the live session.
    assert "els.promptInput.value" in js
    assert js.count("discardVoiceSession();") >= 3
    # Worker protocol: init/model/start/audio/stop with session echo.
    for message in ("'init'", "'model'", "'start'", "'audio'", "'stop'"):
        assert message in worker
    assert "tinyasr_session_push" in worker
    assert "Apache-2.0" in worker
    assert "LICENSE-tinyasr.txt" in worker


def test_persian_error_messages_cover_each_failure():
    js = _read("app.js")
    for kind in ("unsupported", "permissionDenied", "downloadFailed",
                 "verifyFailed", "transcriptionFailed"):
        assert kind in js
    assert "دسترسی به میکروفون داده نشد" in js
    assert "دانلود مدل صوتی" in js
    assert "تبدیل صدا به متن ناموفق بود" in js


def test_wasm_assets_are_bundled_with_license():
    relaxed = WEB / "tinyasr-relaxed.wasm"
    plain = WEB / "tinyasr.wasm"
    assert relaxed.stat().st_size == 881201
    assert plain.stat().st_size == 885977
    assert relaxed.read_bytes()[:4] == b"\x00asm"
    assert plain.read_bytes()[:4] == b"\x00asm"
    license_text = _read("LICENSE-tinyasr.txt")
    assert "Apache License" in license_text
    # Package data ships the whole web directory, WASM included.
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"web/*"' in pyproject
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "recursive-include devagent/web" in manifest
    assert webui.STATIC_TYPES[".wasm"] == "application/wasm"


def test_no_browser_speech_recognition_or_language_setting_remains():
    sources = []
    for path in sorted((ROOT / "devagent").rglob("*")):
        if path.suffix in (".py", ".js", ".html", ".css") \
                and "__pycache__" not in path.parts:
            sources.append(path.read_text(encoding="utf-8"))
    joined = "\n".join(sources)
    assert "SpeechRecognition" not in joined
    assert "voice_language" not in joined
    assert "voiceLanguage" not in joined
    assert not hasattr(webstore, "validate_voice_language")
    params = inspect.signature(webstore.set_general_settings).parameters
    assert "voice_language" not in params


def test_settings_store_drops_old_voice_language(tmp_path):
    state = str(tmp_path)
    (tmp_path / "settings.json").write_text(
        '{"voice_language": "en-US", "max_parallel_subagents": 2}',
        encoding="utf-8")
    settings = webstore.load_settings(state)
    assert "voice_language" not in settings
    assert settings["max_parallel_subagents"] == 2
    webstore.set_general_settings(state, max_parallel_subagents=3)
    saved = json.loads(
        (tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert "voice_language" not in saved
    assert saved["max_parallel_subagents"] == 3


def test_http_csp_wasm_worker_and_settings_payload(tmp_path, monkeypatch):
    with _running_server(tmp_path, monkeypatch) as server:
        status, headers, _ = _request(server, "GET", "/")
        assert status == 200
        csp = headers["content-security-policy"]
        assert "default-src 'self'" in csp
        assert "connect-src 'self' https://huggingface.co" in csp
        assert "https://cdn-lfs.huggingface.co" in csp
        assert "https://*.hf.co" in csp
        assert "worker-src 'self' blob:" in csp
        assert "'wasm-unsafe-eval'" in csp
        # Nothing broader than the voice allowances.
        assert "'unsafe-eval'" not in csp.replace("'wasm-unsafe-eval'", "")
        assert "connect-src *" not in csp
        assert "script-src *" not in csp

        status, headers, body = _request(
            server, "GET", "/static/tinyasr.wasm")
        assert status == 200
        assert headers["content-type"] == "application/wasm"
        assert len(body) == 885977
        assert body[:4] == b"\x00asm"

        status, headers, body = _request(
            server, "GET", "/static/tinyasr-relaxed.wasm")
        assert status == 200
        assert headers["content-type"] == "application/wasm"
        assert len(body) == 881201

        status, headers, body = _request(
            server, "GET", "/static/tinyasr.worker.js")
        assert status == 200
        assert "javascript" in headers["content-type"]
        assert b"tinyasr_session_new" in body

        status, _, body = _request(server, "GET", "/api/settings")
        assert status == 200
        assert "voice_language" not in json.loads(body)["settings"]

        status, _, body = _request(
            server, "POST", "/api/settings/general",
            {"max_parallel_subagents": 2})
        assert status == 200
        payload = json.loads(body)
        assert payload["settings"]["max_parallel_subagents"] == 2
        assert "voice_language" not in payload["settings"]
