"""Small JSON store for Web UI settings and per-project chat history.

Everything lives under the user's state directory (``~/.mycode`` by default,
or ``MYCODE_STATE_DIR``).  Settings may contain an API key, so the file is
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


def default_state_dir():
    override = os.environ.get("MYCODE_STATE_DIR")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".mycode")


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
    _write_json(settings_path(state_dir), clean)
    return clean


def load_chats(state_dir, cwd):
    data = _read_json(chats_path(state_dir, cwd))
    return data or {}


def save_chats(state_dir, cwd, data):
    _write_json(chats_path(state_dir, cwd), data)
