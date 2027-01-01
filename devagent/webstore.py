"""Small JSON store for shared settings and per-project chat history.

Everything lives under the user's state directory (``~/.devagent`` by default,
or ``DEVAGENT_STATE_DIR``).  Settings may contain API keys, so the file is
written atomically and restricted to the current user on POSIX.  Chat history
is keyed by the absolute project path so each project keeps its own list.

Connection settings hold several named providers (name, base_url, model,
api_key); exactly one is active and drives new turns in both the Web UI and
the CLI.  The legacy single-provider shape (top-level api_key/base_url/model)
is migrated to a provider entry on load, and the active provider is mirrored
back to those top-level keys on save so older readers keep working.
"""

import hashlib
import json
import os
import re
import tempfile
import uuid
from urllib.parse import urlparse

SETTINGS_FILE = "settings.json"
CHATS_FILE = "chats.json"
SESSIONS_FILE = "cli-sessions.json"
PRICE_KEYS = ("price_input_per_1m", "price_output_per_1m")
PROVIDER_FIELDS = ("name", "base_url", "model", "api_key")
MAX_PARALLEL_SUBAGENTS_KEY = "max_parallel_subagents"
DEFAULT_MAX_PARALLEL_SUBAGENTS = 4
MIN_MAX_PARALLEL_SUBAGENTS = 1
MAX_MAX_PARALLEL_SUBAGENTS = 10
PROMPT_TEMPLATES_KEY = "prompt_templates"
VOICE_LANGUAGE_KEY = "voice_language"
DEFAULT_VOICE_LANGUAGE = "fa-IR"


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


# ----------------------------------------------------------------------
# providers
# ----------------------------------------------------------------------

def _clean_str(value):
    return value.strip() if isinstance(value, str) else ""


def provider_name_for(base_url, model=""):
    """A sensible display name for a migrated legacy provider."""
    host = (urlparse(base_url or "").hostname or "").lower()
    known = {"api.openai.com": "OpenAI", "openrouter.ai": "OpenRouter",
             "api.deepseek.com": "DeepSeek"}
    if host in known:
        return known[host]
    label = host
    for prefix in ("api.", "www."):
        if label.startswith(prefix):
            label = label[len(prefix):]
    label = label.split(".")[0] if label else ""
    if label:
        return label[:1].upper() + label[1:]
    return "Default"


def _clean_provider(raw, fallback_id=None):
    if not isinstance(raw, dict):
        return None
    provider = {
        "id": _clean_str(raw.get("id")) or fallback_id or uuid.uuid4().hex[:12],
        "name": _clean_str(raw.get("name")),
        "base_url": _clean_str(raw.get("base_url")).rstrip("/"),
        "model": _clean_str(raw.get("model")),
        # Keep an explicit empty api_key so a cleared key stays cleared
        # across restarts instead of silently falling back to the env.
        "api_key": _clean_str(raw.get("api_key")),
    }
    if not provider["name"]:
        provider["name"] = provider_name_for(provider["base_url"],
                                             provider["model"])
    return provider


def _normalise_providers(data):
    """Return (providers, active_id) from raw settings data.

    Migrates the legacy top-level api_key/base_url/model into one provider
    entry when no providers list exists yet.
    """
    providers = []
    seen_ids = set()
    raw_list = data.get("providers")
    if isinstance(raw_list, list):
        for raw in raw_list:
            provider = _clean_provider(raw)
            if provider is None or provider["id"] in seen_ids:
                continue
            seen_ids.add(provider["id"])
            providers.append(provider)
    if not providers:
        legacy = {key: data[key] for key in ("api_key", "base_url", "model")
                  if isinstance(data.get(key), str)}
        if legacy:
            # Deterministic id so the migrated provider keeps its identity
            # across loads until the new shape is first saved.
            digest = hashlib.sha256(
                (legacy.get("base_url", "") + "\n"
                 + legacy.get("model", "")).encode("utf-8")).hexdigest()[:12]
            providers = [_clean_provider({
                "id": "legacy-" + digest,
                "name": provider_name_for(legacy.get("base_url", ""),
                                          legacy.get("model", "")),
                "base_url": legacy.get("base_url", ""),
                "model": legacy.get("model", ""),
                "api_key": legacy.get("api_key", ""),
            })]
    active_id = _clean_str(data.get("active_provider_id"))
    if active_id not in seen_ids and providers:
        # A migrated legacy provider has a fresh id; it is the active one.
        active_id = providers[0]["id"]
    return providers, active_id or None


def active_provider(settings):
    providers = settings.get("providers") or []
    active_id = settings.get("active_provider_id")
    for provider in providers:
        if provider.get("id") == active_id:
            return provider
    return providers[0] if providers else None


def validate_provider(provider, providers=()):
    """Raise ValueError (Persian, user-facing) if a provider is invalid."""
    name = _clean_str(provider.get("name"))
    if not name:
        raise ValueError("نام ارائه‌دهنده را وارد کنید.")
    if len(name) > 80:
        raise ValueError("نام ارائه‌دهنده خیلی طولانی است.")
    for other in providers:
        if other.get("id") != provider.get("id") \
                and _clean_str(other.get("name")).lower() == name.lower():
            raise ValueError("ارائه‌دهنده‌ای با این نام از قبل هست.")
    base_url = _clean_str(provider.get("base_url")).rstrip("/")
    parsed = urlparse(base_url)
    if (parsed.scheme not in ("http", "https") or not parsed.netloc
            or any(ch.isspace() for ch in base_url)):
        raise ValueError("base_url باید یک آدرس معتبر http(s) باشد.")
    if len(base_url) > 500:
        raise ValueError("base_url خیلی طولانی است.")
    model = _clean_str(provider.get("model"))
    if not model:
        raise ValueError("نام مدل نمی‌تواند خالی باشد.")
    if len(model) > 200 or any(ch.isspace() for ch in model):
        raise ValueError("نام مدل معتبر نیست.")
    api_key = provider.get("api_key") or ""
    if not isinstance(api_key, str):
        raise ValueError("api_key must be a string")
    if any(ord(ch) < 32 for ch in api_key.strip()):
        raise ValueError("کلید API شامل کاراکتر غیرمجاز است.")
    if len(api_key.strip()) > 500:
        raise ValueError("کلید API خیلی طولانی است.")


def validate_max_parallel_subagents(value):
    """Return a valid parallel-subagent limit or raise ValueError."""
    if isinstance(value, bool) or not isinstance(value, int) \
            or not MIN_MAX_PARALLEL_SUBAGENTS <= value \
            <= MAX_MAX_PARALLEL_SUBAGENTS:
        raise ValueError(
            "حداکثر زیرایجنت موازی باید عددی صحیح بین "
            f"{MIN_MAX_PARALLEL_SUBAGENTS} و "
            f"{MAX_MAX_PARALLEL_SUBAGENTS} باشد.")
    return value


def validate_voice_language(value):
    """BCP-47-ish language tag for browser speech recognition."""
    if not isinstance(value, str):
        raise ValueError("زبان ورودی صوتی معتبر نیست.")
    value = value.strip()
    if not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", value):
        raise ValueError("زبان ورودی صوتی معتبر نیست؛ نمونه: fa-IR")
    return value


def _normalise_voice_language(value):
    try:
        return validate_voice_language(value)
    except ValueError:
        return DEFAULT_VOICE_LANGUAGE


def _normalise_max_parallel_subagents(value):
    try:
        return validate_max_parallel_subagents(value)
    except ValueError:
        return DEFAULT_MAX_PARALLEL_SUBAGENTS


def _normalise_prompt_templates(value):
    """User prompt templates from raw settings; broken entries drop out."""
    from . import prompt_templates
    if not isinstance(value, list):
        return []
    out = []
    seen = set()
    for raw in value[:prompt_templates.MAX_USER_TEMPLATES]:
        try:
            template = prompt_templates.validate_user_template(raw)
        except ValueError:
            continue
        if not template["id"]:
            template["id"] = "user-" + uuid.uuid4().hex[:12]
        if template["id"] in seen:
            continue
        seen.add(template["id"])
        out.append(template)
    return out


def load_settings(state_dir):
    data = _read_json(settings_path(state_dir)) or {}
    providers, active_id = _normalise_providers(data)
    out = {}
    if providers:
        out["providers"] = providers
        out["active_provider_id"] = active_id
        active = active_provider(out)
        # Mirror the active provider to the legacy keys for existing
        # readers (usage pricing, older code paths).
        out["api_key"] = active["api_key"]
        if active["base_url"]:
            out["base_url"] = active["base_url"]
        if active["model"]:
            out["model"] = active["model"]
    for key in PRICE_KEYS:
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and value >= 0:
            out[key] = float(value)
    out[MAX_PARALLEL_SUBAGENTS_KEY] = _normalise_max_parallel_subagents(
        data.get(MAX_PARALLEL_SUBAGENTS_KEY))
    out[PROMPT_TEMPLATES_KEY] = _normalise_prompt_templates(
        data.get(PROMPT_TEMPLATES_KEY))
    out[VOICE_LANGUAGE_KEY] = _normalise_voice_language(
        data.get(VOICE_LANGUAGE_KEY))
    return out


def save_settings(state_dir, settings, _apply_legacy=True):
    settings = dict(settings or {})
    if MAX_PARALLEL_SUBAGENTS_KEY in settings:
        max_parallel_subagents = validate_max_parallel_subagents(
            settings[MAX_PARALLEL_SUBAGENTS_KEY])
    else:
        # General settings survive provider/legacy saves that do not
        # mention them.
        max_parallel_subagents = load_settings(state_dir)[
            MAX_PARALLEL_SUBAGENTS_KEY]
    if isinstance(settings.get("providers"), list):
        providers, active_id = _normalise_providers(settings)
        # A caller may pass the full settings dict with a legacy key
        # edited (CLI /model): apply it to the active provider.
        active = active_provider({"providers": providers,
                                  "active_provider_id": active_id})
        if active is not None and _apply_legacy:
            for key in ("api_key", "base_url", "model"):
                value = settings.get(key)
                if isinstance(value, str) and value.strip() != active[key]:
                    active[key] = value.strip().rstrip("/") \
                        if key == "base_url" else value.strip()
    else:
        # Legacy-shaped save (single api_key/base_url/model): update the
        # active provider in place so other providers are not lost.
        existing = load_settings(state_dir)
        providers = [dict(p) for p in existing.get("providers") or []]
        active_id = existing.get("active_provider_id")
        legacy = {key: settings[key]
                  for key in ("api_key", "base_url", "model")
                  if isinstance(settings.get(key), str)}
        if legacy:
            active = active_provider({"providers": providers,
                                      "active_provider_id": active_id})
            if active is None:
                active = _clean_provider({
                    "name": provider_name_for(legacy.get("base_url", "")),
                    "base_url": "", "model": "", "api_key": ""})
                providers.append(active)
                active_id = active["id"]
            for key, value in legacy.items():
                active[key] = value.strip().rstrip("/") \
                    if key == "base_url" else value.strip()
    clean = {}
    if providers:
        clean["providers"] = providers
        clean["active_provider_id"] = active_id
        active = active_provider(clean)
        clean["api_key"] = active["api_key"]
        if active["base_url"]:
            clean["base_url"] = active["base_url"]
        if active["model"]:
            clean["model"] = active["model"]
    for key in PRICE_KEYS:
        value = settings.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and value >= 0:
            clean[key] = float(value)
    clean[MAX_PARALLEL_SUBAGENTS_KEY] = max_parallel_subagents
    if VOICE_LANGUAGE_KEY in settings:
        clean[VOICE_LANGUAGE_KEY] = validate_voice_language(
            settings[VOICE_LANGUAGE_KEY])
    else:
        clean[VOICE_LANGUAGE_KEY] = load_settings(state_dir)[
            VOICE_LANGUAGE_KEY]
    if PROMPT_TEMPLATES_KEY in settings:
        from . import prompt_templates
        templates = prompt_templates.validate_user_templates(
            settings[PROMPT_TEMPLATES_KEY])
        for template in templates:
            if not template["id"]:
                template["id"] = "user-" + uuid.uuid4().hex[:12]
        clean[PROMPT_TEMPLATES_KEY] = templates
    else:
        clean[PROMPT_TEMPLATES_KEY] = load_settings(state_dir)[
            PROMPT_TEMPLATES_KEY]
    _write_json(settings_path(state_dir), clean)
    return load_settings(state_dir)


def upsert_provider(state_dir, data, clear_api_key=False):
    """Create or update one provider; returns the saved settings dict.

    A blank api_key on update keeps the stored key; clear_api_key removes
    it explicitly.  A newly created provider does not become active unless
    ``make_active`` is set in ``data`` (or it is the first provider).
    """
    if not isinstance(data, dict):
        raise ValueError("مشخصات ارائه‌دهنده معتبر نیست.")
    settings = load_settings(state_dir)
    providers = [dict(p) for p in settings.get("providers") or []]
    provider_id = _clean_str(data.get("id"))
    existing = next((p for p in providers if p["id"] == provider_id), None) \
        if provider_id else None
    if provider_id and existing is None:
        raise ValueError("ارائه‌دهنده پیدا نشد.")
    provider = dict(existing) if existing else {
        "id": uuid.uuid4().hex[:12], "name": "", "base_url": "",
        "model": "", "api_key": ""}
    for field in ("name", "base_url", "model"):
        if field in data:
            if not isinstance(data[field], str):
                raise ValueError(f"{field} must be a string")
            provider[field] = data[field].strip()
    provider["base_url"] = provider["base_url"].rstrip("/")
    if clear_api_key:
        provider["api_key"] = ""
    elif "api_key" in data and data["api_key"] is not None:
        if not isinstance(data["api_key"], str):
            raise ValueError("api_key must be a string")
        if data["api_key"].strip():
            provider["api_key"] = data["api_key"].strip()
    validate_provider(provider, providers)
    if existing is None:
        providers.append(provider)
    else:
        providers[providers.index(existing)] = provider
    active_id = settings.get("active_provider_id")
    if not providers or active_id not in {p["id"] for p in providers}:
        active_id = providers[0]["id"]
    if data.get("make_active") or existing is None and len(providers) == 1:
        active_id = provider["id"]
    merged = {**settings, "providers": providers,
              "active_provider_id": active_id}
    return save_settings(state_dir, merged, _apply_legacy=False)


def delete_provider(state_dir, provider_id):
    settings = load_settings(state_dir)
    providers = [dict(p) for p in settings.get("providers") or []]
    target = next((p for p in providers if p["id"] == provider_id), None)
    if target is None:
        raise ValueError("ارائه‌دهنده پیدا نشد.")
    if settings.get("active_provider_id") == provider_id:
        raise ValueError(
            "ارائه‌دهندهٔ فعال را نمی‌شود حذف کرد؛ اول ارائه‌دهندهٔ دیگری "
            "را فعال کنید.")
    providers = [p for p in providers if p["id"] != provider_id]
    merged = {**settings, "providers": providers}
    return save_settings(state_dir, merged, _apply_legacy=False)


def set_active_provider(state_dir, provider_id):
    settings = load_settings(state_dir)
    providers = settings.get("providers") or []
    if not any(p["id"] == provider_id for p in providers):
        raise ValueError("ارائه‌دهنده پیدا نشد.")
    merged = {**settings, "active_provider_id": provider_id}
    return save_settings(state_dir, merged, _apply_legacy=False)


def set_max_parallel_subagents(state_dir, value):
    """Validate and save the parallel-subagent limit; return settings."""
    value = validate_max_parallel_subagents(value)
    settings = load_settings(state_dir)
    settings[MAX_PARALLEL_SUBAGENTS_KEY] = value
    return save_settings(state_dir, settings, _apply_legacy=False)


def set_general_settings(state_dir, max_parallel_subagents=None,
                         voice_language=None):
    """Save general settings fields that were provided."""
    settings = load_settings(state_dir)
    if max_parallel_subagents is not None:
        settings[MAX_PARALLEL_SUBAGENTS_KEY] = \
            validate_max_parallel_subagents(max_parallel_subagents)
    if voice_language is not None:
        settings[VOICE_LANGUAGE_KEY] = validate_voice_language(
            voice_language)
    return save_settings(state_dir, settings, _apply_legacy=False)


def save_prompt_templates(state_dir, templates):
    """Replace the user prompt templates; return saved settings."""
    settings = load_settings(state_dir)
    settings[PROMPT_TEMPLATES_KEY] = templates
    return save_settings(state_dir, settings, _apply_legacy=False)


def upsert_prompt_template(state_dir, raw):
    from . import prompt_templates
    template = prompt_templates.validate_user_template(raw)
    settings = load_settings(state_dir)
    templates = [dict(t) for t in settings[PROMPT_TEMPLATES_KEY]]
    if template["id"]:
        index = next((i for i, t in enumerate(templates)
                      if t["id"] == template["id"]), None)
        if index is None:
            raise ValueError("قالب پیدا نشد.")
        templates[index] = template
    else:
        template["id"] = "user-" + uuid.uuid4().hex[:12]
        templates.append(template)
    settings[PROMPT_TEMPLATES_KEY] = templates
    return save_settings(state_dir, settings, _apply_legacy=False)


def delete_prompt_template(state_dir, template_id):
    settings = load_settings(state_dir)
    templates = settings[PROMPT_TEMPLATES_KEY]
    if not any(t["id"] == template_id for t in templates):
        raise ValueError("قالب پیدا نشد.")
    settings[PROMPT_TEMPLATES_KEY] = [
        t for t in templates if t["id"] != template_id]
    return save_settings(state_dir, settings, _apply_legacy=False)


def find_provider(settings, selector):
    """Find a provider by id or case-insensitive name."""
    selector = _clean_str(selector)
    providers = settings.get("providers") or []
    for provider in providers:
        if provider["id"] == selector:
            return provider
    for provider in providers:
        if provider["name"].lower() == selector.lower():
            return provider
    return None


def apply_saved_settings(state_dir=None):
    """Apply the active provider to the llm module.

    Used by both the Web UI and the CLI, so providers entered in one work
    in the other. Saved values win over the environment; an explicitly
    cleared api_key stays cleared.
    """
    from . import llm
    saved = load_settings(state_dir or default_state_dir())
    active = active_provider(saved)
    if active is not None:
        kwargs = {"api_key": active["api_key"] or None}
        if active["base_url"]:
            kwargs["base_url"] = active["base_url"]
        if active["model"]:
            kwargs["model"] = active["model"]
        llm.configure(**kwargs)
    return saved


def load_chats(state_dir, cwd):
    data = _read_json(chats_path(state_dir, cwd))
    return data or {}


def save_chats(state_dir, cwd, data):
    _write_json(chats_path(state_dir, cwd), data)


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
