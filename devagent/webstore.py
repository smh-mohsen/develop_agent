"""Small JSON store for Web UI settings and per-project chat history.

Everything lives under the user's state directory (``~/.devagent`` by default,
or ``DEVAGENT_STATE_DIR``).  Settings may contain an API key, so the file is
written atomically and restricted to the current user on POSIX.  Chat history
is keyed by the absolute project path so each project keeps its own list.
"""

import hashlib
import json
import os
import re
import tempfile

SETTINGS_FILE = "settings.json"
CHATS_FILE = "chats.json"
SESSIONS_FILE = "cli-sessions.json"
PRICE_KEYS = ("price_input_per_1m", "price_output_per_1m")


def default_state_dir():
    override = os.environ.get("DEVAGENT_STATE_DIR")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".devagent")


def project_key(cwd):
    real = os.path.realpath(cwd)
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:12]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(real))[:40]
    return f"{name or 'project'}-{digest}"


def settings_path(state_dir):
    return os.path.join(state_dir, SETTINGS_FILE)


def chats_path(state_dir, cwd):
    return os.path.join(state_dir, "projects", project_key(cwd), CHATS_FILE)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path, data):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def load_settings(state_dir):
    data = _read_json(settings_path(state_dir))
    if not data:
        return {}
    out = {}
    for key in ("api_key", "base_url", "model"):
        if key in data and isinstance(data[key], str):
            # Keep an explicit empty api_key so a cleared key stays cleared
            # across restarts instead of silently falling back to the env.
            out[key] = data[key].strip()
    for key in PRICE_KEYS:
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and value >= 0:
            out[key] = float(value)
    return out


def save_settings(state_dir, settings):
    clean = {}
    for key in ("api_key", "base_url", "model"):
        value = settings.get(key)
        if not isinstance(value, str):
            continue
        value = value.strip()
        if key == "api_key" or value:
            clean[key] = value
    for key in PRICE_KEYS:
        value = settings.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and value >= 0:
            clean[key] = float(value)
    _write_json(settings_path(state_dir), clean)
    return clean


def load_chats(state_dir, cwd):
    data = _read_json(chats_path(state_dir, cwd))
    return data or {}


def save_chats(state_dir, cwd, data):
    _write_json(chats_path(state_dir, cwd), data)


def apply_saved_settings(state_dir=None):
    """Apply the shared settings store to the llm module.

    Used by both the Web UI and the CLI, so a key/model/base_url entered
    in one works in the other. Saved values win over the environment;
    an explicitly cleared api_key stays cleared.
    """
    from . import llm
    saved = load_settings(state_dir or default_state_dir())
    kwargs = {}
    if "api_key" in saved:
        kwargs["api_key"] = saved["api_key"] or None
    if saved.get("base_url"):
        kwargs["base_url"] = saved["base_url"]
    if saved.get("model"):
        kwargs["model"] = saved["model"]
    if kwargs:
        llm.configure(**kwargs)
    return saved


def sessions_path(state_dir, cwd):
    return os.path.join(state_dir, "projects", project_key(cwd),
                        SESSIONS_FILE)


def load_sessions(state_dir, cwd):
    """CLI sessions for a project: list of session dicts, newest first."""
    data = _read_json(sessions_path(state_dir, cwd))
    sessions = (data or {}).get("sessions")
    if not isinstance(sessions, list):
        return []
    return [s for s in sessions if isinstance(s, dict) and s.get("id")]


def save_sessions(state_dir, cwd, sessions):
    _write_json(sessions_path(state_dir, cwd), {"sessions": sessions})
