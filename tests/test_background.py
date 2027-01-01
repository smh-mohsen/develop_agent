import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

from devagent.agent import _specs_for_mode, dispatch
from devagent.tools import background as bg
from devagent.tools.permissions import Decision, classify
from devagent.tools.shell import run_bash

PY = sys.executable


@pytest.fixture(autouse=True)
def clean_manager(monkeypatch):
    manager = bg.BackgroundManager()
    monkeypatch.setattr(bg, "MANAGER", manager)
    yield manager
    manager.stop_all()


def wait_for(predicate, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def call(name, args):
    return SimpleNamespace(
        id="c1", function=SimpleNamespace(name=name,
                                         arguments=json.dumps(args)))


def test_start_read_output_and_stop(clean_manager):
    out = run_bash(
        f'{PY} -c "import time; print(\'ready\', flush=True); '
        f'time.sleep(60)"', reason="dev server", background=True)
    assert "background process bg1: running" in out
    assert "ready" in out
    assert "bg1  running" in bg.background_list()
    assert "ready" in bg.background_output("bg1")
    stopped = bg.background_stop("bg1")
    assert "exited with code" in stopped and "(stopped)" in stopped
    assert not clean_manager.entries()[0]["running"]
    # Stopping again is a clear no-op, not an error.
    assert "already exited" in bg.background_stop("bg1")


def test_exited_process_status_and_exit_code(clean_manager):
    out = run_bash(f'{PY} -c "import sys; print(\'boom\'); sys.exit(3)"',
                   reason="check", background=True)
    assert "already exited" in out
    assert "exited with code 3" in out
    assert "boom" in out
    assert "exited (3)" in bg.background_list()
    assert "exited with code 3" in bg.background_output("bg1")


def test_unknown_process_id(clean_manager):
    assert "no background process" in bg.background_output("bg99")
    assert "no background process" in bg.background_stop("bg99")
    assert "no background processes" in bg.background_list()


def test_output_buffer_is_bounded(clean_manager, monkeypatch):
    monkeypatch.setattr(bg, "MAX_BUFFER_CHARS", 2000)
    run_bash(f'{PY} -c "print(\'x\' * 5000, flush=True)"',
             reason="spam", background=True)
    assert wait_for(lambda: not clean_manager.entries()[0]["running"])
    entry = clean_manager._entries["bg1"]
    assert wait_for(lambda: entry.dropped_chars > 0)
    assert len(entry.buffer) <= 2000
    assert "earlier output dropped" in bg.background_output("bg1")


def test_stop_all_cleanup(clean_manager):
    run_bash(f'{PY} -c "import time; time.sleep(60)"',
             reason="sleeper", background=True)
    run_bash(f'{PY} -c "import time; time.sleep(60)"',
             reason="sleeper", background=True)
    assert clean_manager.stop_all() == 2
    assert all(not e["running"] for e in clean_manager.entries())


def test_permissions(clean_manager):
    # Starting is a run_bash call: same gate, dangerous still denied.
    assert classify("run_bash", {"command": "npm run dev",
                                 "background": True}, set())[0] == Decision.ASK
    assert classify("run_bash", {"command": "rm -rf /",
                                 "background": True}, set())[0] == Decision.DENY
    # Reading is free, stopping asks.
    assert classify("background_list", {}, set())[0] == Decision.ALLOW
    assert classify("background_output", {"process_id": "bg1"},
                    set())[0] == Decision.ALLOW
    assert classify("background_stop", {"process_id": "bg1"},
                    set())[0] == Decision.ASK
    # Rules can free/deny by tool name and process id.
    rules = [{"effect": "allow", "pattern": "BackgroundStop"}]
    assert classify("background_stop", {"process_id": "bg1"},
                    set(), rules=rules)[0] == Decision.ALLOW
    rules = [{"effect": "deny", "pattern": "BackgroundOutput(bg1)"}]
    assert classify("background_output", {"process_id": "bg1"},
                    set(), rules=rules)[0] == Decision.DENY
    assert classify("background_output", {"process_id": "bg2"},
                    set(), rules=rules)[0] == Decision.ALLOW


def test_plan_mode_excludes_start_and_stop(clean_manager, tmp_path,
                                          monkeypatch):
    monkeypatch.chdir(tmp_path)
    names = [s["function"]["name"] for s in _specs_for_mode("plan")]
    assert "background_list" in names and "background_output" in names
    assert "background_stop" not in names and "run_bash" not in names
    ask = lambda *a: "yes"
    out = dispatch(call("background_stop", {"process_id": "bg1"}), ask,
                   mode="plan", settings={"permissions": {"rules": []},
                                          "hooks": {}, "mcpServers": {}})
    assert "not available in plan mode" in out
    out = dispatch(call("background_list", {}), ask, mode="plan",
                   settings={"permissions": {"rules": []},
                             "hooks": {}, "mcpServers": {}})
    assert "no background processes" in out


def test_dispatch_background_start_asks_and_hooks(clean_manager, tmp_path,
                                                  monkeypatch):
    monkeypatch.chdir(tmp_path)
    asked = []
    settings = {
        "permissions": {"rules": []},
        "hooks": {"pre_tool": [{"matcher": "background_stop",
                                "command": f'{PY} -c "import sys; '
                                           f'sys.exit(1)"',
                                "timeout_s": 10}],
                  "post_tool": []},
        "mcpServers": {},
    }
    out = dispatch(
        call("run_bash", {"command": f'{PY} -c "import time; '
                                     f'print(\'up\', flush=True); '
                                     f'time.sleep(60)"',
                          "reason": "server", "background": True}),
        lambda name, args, why, meta=None: asked.append(name) or "yes",
        settings=settings)
    assert asked == ["run_bash"]
    assert "background process bg1: running" in out
    # The pre_tool hook blocks stopping by tool name.
    out = dispatch(call("background_stop", {"process_id": "bg1"}),
                   lambda *a: "yes", settings=settings)
    assert "blocked by pre_tool hook" in out
    assert clean_manager.entries()[0]["running"]


def test_web_endpoints_and_panel_markup(clean_manager, tmp_path,
                                        monkeypatch):
    from devagent import webui
    monkeypatch.chdir(tmp_path)
    run_bash(f'{PY} -c "import time; print(\'serving\', flush=True); '
             f'time.sleep(60)"', reason="server", background=True)
    # The web layer shares the same manager instance.
    monkeypatch.setattr(webui, "BG_MANAGER", clean_manager)
    entries = webui.BG_MANAGER.entries()
    assert entries[0]["id"] == "bg1" and entries[0]["running"]
    snap = webui.BG_MANAGER.output_snapshot("bg1")
    assert "serving" in snap["output"]
    assert webui.BG_MANAGER.output_snapshot("bg99") is None

    html = (webui.STATIC_ROOT + "/index.html")
    with open(html, encoding="utf-8") as fh:
        markup = fh.read()
    assert 'id="backgroundList"' in markup
    assert "فرایندهای پس‌زمینه" in markup
    # Collapsed left pill tab carries its own running-count badge, so a
    # hidden panel still signals a live background process.
    assert 'id="backgroundSidebarBadge"' in markup
    assert markup.index('id="toggleLeftSidebarBtn"') < \
        markup.index('id="backgroundSidebarBadge"')
    with open(webui.STATIC_ROOT + "/app.js", encoding="utf-8") as fh:
        js = fh.read()
    assert "/api/background" in js and "/api/background/stop" in js
    assert '"/bg"' in js
    # Polling and stop both funnel through the central setter that syncs
    # the strip badge and announces newly started processes.
    assert "setBackgroundProcesses(data.processes" in js
    assert "updateBackgroundBadge" in js and "has-running-bg" in js
    assert "bg-badge-pulse" in js and "knownRunningBackgroundIds" in js
    assert "window.setInterval(refreshBackground, 3000)" in js
    # Toast links straight to the panel when the sidebar is collapsed.
    assert "مشاهده پنل" in js and "openBackgroundPanel" in js
    # Background processes have their own left-sidebar tab with a
    # running badge; the toast opens that tab directly.
    assert 'id="leftTabBackground"' in markup
    assert 'id="backgroundTabBadge"' in markup
    assert 'selectLeftTab("background")' in js
    assert "toast-action" in js
    with open(webui.STATIC_ROOT + "/app.css", encoding="utf-8") as fh:
        css = fh.read()
    assert ".bg-strip-badge" in css and "@keyframes bg-badge-pulse" in css
    assert ".left-tab-badge-bg" in css
    assert ".toast-action" in css


def test_exec_wrap_only_for_simple_commands():
    assert bg._exec_wrapped("python3 -m http.server 8899") == \
        "exec python3 -m http.server 8899"
    assert bg._exec_wrapped("npm run dev") == "exec npm run dev"
    # Compound / assignment / builtin commands keep their shell.
    assert bg._exec_wrapped("cd sub && npm run dev") == \
        "cd sub && npm run dev"
    assert bg._exec_wrapped("PORT=3000 npm run dev") == \
        "PORT=3000 npm run dev"
    assert bg._exec_wrapped("echo hi > log.txt") == "echo hi > log.txt"
