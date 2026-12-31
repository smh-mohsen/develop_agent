import pytest

import devagent
import devagent.cli as cli
import devagent.llm as llm


# --------------------------------------------------------------------------
# Model provider configuration (any OpenAI-compatible endpoint)
# --------------------------------------------------------------------------

def test_resolve_config_defaults_to_openai_endpoint():
    api_key, base_url, model = llm.resolve_config({})
    assert api_key is None
    assert base_url == "https://api.openai.com/v1"
    assert model == "gpt-4o-mini"


def test_resolve_config_prefers_devagent_and_accepts_openai_fallbacks():
    key, base, model = llm.resolve_config({
        "DEVAGENT_API_KEY": "my-key",
        "OPENAI_API_KEY": "old-key",
        "DEVAGENT_BASE_URL": "https://example.test/v1",
        "OPENAI_BASE_URL": "https://other.test/v1",
        "DEVAGENT_MODEL": "gpt-4o",
    })
    assert (key, base, model) == ("my-key", "https://example.test/v1", "gpt-4o")

    key, base, model = llm.resolve_config({
        "OPENAI_API_KEY": "old-key",
        "OPENAI_BASE_URL": "https://other.test/v1",
    })
    assert (key, base, model) == ("old-key", "https://other.test/v1", "gpt-4o-mini")


def test_module_client_points_at_configured_endpoint():
    assert str(llm.client.base_url).rstrip("/") == llm.BASE_URL.rstrip("/")


def test_configure_updates_runtime_client_and_can_clear_key(monkeypatch):
    import devagent.agent as agent

    saved = (llm.API_KEY, llm.BASE_URL, llm.MODEL)
    try:
        monkeypatch.setattr(llm, "API_KEY", saved[0])
        monkeypatch.setattr(llm, "BASE_URL", saved[1])
        monkeypatch.setattr(llm, "MODEL", saved[2])
        llm.configure(api_key="sk-live-secret", base_url="https://example.test/v1",
                      model="custom-model")
        assert llm.API_KEY == "sk-live-secret"
        assert llm.BASE_URL == "https://example.test/v1"
        assert llm.MODEL == "custom-model"
        assert str(llm.client.base_url).rstrip("/") == "https://example.test/v1"
        assert agent.client is llm.client
        assert agent.MODEL == "custom-model"
        assert llm.mask_api_key(llm.API_KEY) == "…cret"
        llm.configure(api_key=None)
        assert llm.API_KEY is None
        assert llm.MODEL == "custom-model"
    finally:
        llm.configure(api_key=saved[0], base_url=saved[1], model=saved[2])


# --------------------------------------------------------------------------
# CLI startup checks
# --------------------------------------------------------------------------

def test_cli_without_key_explains_provider_setup(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.llm, "API_KEY", None)
    code = cli.main(["--cwd", str(tmp_path)])
    assert code == 2
    err = capsys.readouterr().err
    assert "API key is not set" in err
    assert "DEVAGENT_API_KEY" in err
    assert "OPENAI_API_KEY" in err
    assert "DEVAGENT_BASE_URL" in err
    assert "--web" in err


def test_cli_banner_shows_model_and_endpoint(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.llm, "API_KEY", "test-key")
    monkeypatch.setattr(cli.llm, "MODEL", "gpt-4o-mini")
    monkeypatch.setattr(cli.llm, "BASE_URL", "https://example.test/v1")
    monkeypatch.setattr(cli, "build_system_prompt", lambda: "SYSTEM")
    monkeypatch.setattr("builtins.input", lambda prompt="": "/exit")
    code = cli.main(["--cwd", str(tmp_path)])
    assert code == 0
    out = capsys.readouterr().out
    assert "model: gpt-4o-mini via https://example.test/v1" in out


def test_cli_one_shot_model_error_prints_error_and_returns_nonzero(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.llm, "API_KEY", "test-key")
    monkeypatch.setattr(cli, "build_system_prompt", lambda: "SYSTEM")
    monkeypatch.setattr(cli, "project_snapshot", lambda max_files=40: "# Project files\n")

    def boom(messages, ask_user, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(cli, "run_agent", boom)
    code = cli.main(["--cwd", str(tmp_path), "-p", "hi"])
    assert code == 1
    captured = capsys.readouterr()
    assert "devagent: model call failed: RuntimeError: boom" in captured.err


# --------------------------------------------------------------------------
# Web UI CLI flags
# --------------------------------------------------------------------------

def test_cli_version_reports_0_4_0(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert devagent.__version__ == "0.4.0"
    assert capsys.readouterr().out.strip() == "devagent 0.4.0"


def test_cli_web_starts_without_key_so_it_can_be_set_in_app(tmp_path, monkeypatch):
    import devagent.webui as webui

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.llm, "API_KEY", None)
    calls = []

    def fake_run_web(cwd, **kwargs):
        calls.append((cwd, kwargs))
        return 0

    monkeypatch.setattr(webui, "run_web", fake_run_web)
    code = cli.main(["--cwd", str(tmp_path), "--web", "--no-browser"])
    assert code == 0
    assert len(calls) == 1
    assert calls[0][0] == str(tmp_path)


def test_cli_web_rejects_prompt_flag(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.llm, "API_KEY", "test-key")
    code = cli.main(["--cwd", str(tmp_path), "--web", "-p", "hi"])
    assert code == 2
    err = capsys.readouterr().err
    assert "--web cannot be combined with -p/--prompt" in err


def test_cli_web_forwards_options_to_run_web(tmp_path, monkeypatch):
    import devagent.webui as webui

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.llm, "API_KEY", "test-key")
    calls = []

    def fake_run_web(cwd, **kwargs):
        calls.append((cwd, kwargs))
        return 0

    monkeypatch.setattr(webui, "run_web", fake_run_web)
    code = cli.main([
        "--cwd", str(tmp_path), "--web", "--host", "127.0.0.1",
        "--port", "9123", "--no-browser", "--no-prefetch",
        "--prefetch-files", "12",
    ])
    assert code == 0
    assert calls == [(str(tmp_path), {
        "host": "127.0.0.1",
        "port": 9123,
        "prefetch": False,
        "prefetch_files": 12,
        "open_browser": False,
    })]


def test_cli_web_port_error_returns_2(tmp_path, monkeypatch, capsys):
    import devagent.webui as webui

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.llm, "API_KEY", "test-key")

    def fail(*args, **kwargs):
        raise OSError("address already in use")

    monkeypatch.setattr(webui, "run_web", fail)
    code = cli.main([
        "--cwd", str(tmp_path), "--web", "--host", "127.0.0.1",
        "--port", "8765", "--no-browser",
    ])
    assert code == 2
    err = capsys.readouterr().err
    assert "could not start the Web UI on 127.0.0.1:8765" in err
    assert "address already in use" in err
