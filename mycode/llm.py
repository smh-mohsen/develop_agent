"""Shared LLM client and model configuration (GapGPT, OpenAI-compatible).

Both the agent loop and compaction call the model, so they share one client.
GapGPT exposes an OpenAI-compatible endpoint, so the raw OpenAI SDK works by
changing only base_url and the API key.

Environment variables:
- GAPGPT_API_KEY    key from https://gapgpt.app/platform-v2/tokens (required
                    before a real session; OPENAI_API_KEY is accepted as a
                    fallback)
- MYCODE_MODEL      model id (default: gpt-4o-mini)
- GAPGPT_BASE_URL   endpoint (default: https://api.gapgpt.ir/v1; alternatives:
                    https://api.gapgpt.app/v1, https://api.gapapi.com/v1)
- OPENAI_BASE_URL   legacy fallback for GAPGPT_BASE_URL
"""

import os
import sys
import threading

from openai import OpenAI

DEFAULT_BASE_URL = "https://api.gapgpt.ir/v1"
DEFAULT_MODEL = "gpt-4o-mini"


def resolve_config(env=None):
    """Return (api_key, base_url, model) from environment variables."""
    env = os.environ if env is None else env
    api_key = env.get("GAPGPT_API_KEY") or env.get("OPENAI_API_KEY")
    base_url = (env.get("GAPGPT_BASE_URL")
                or env.get("OPENAI_BASE_URL")
                or DEFAULT_BASE_URL)
    model = env.get("MYCODE_MODEL") or DEFAULT_MODEL
    return api_key, base_url, model


API_KEY, BASE_URL, MODEL = resolve_config()

# Keep import side-effect free when no key is configured (for example while
# running tests or `--help`). The CLI checks API_KEY before a session.
client = OpenAI(api_key=API_KEY or "not-set", base_url=BASE_URL)

_config_lock = threading.RLock()
_UNSET = object()


def mask_api_key(key):
    """Return a non-secret hint for the configured key (never the full key)."""
    if not key:
        return ""
    key = str(key)
    if len(key) <= 4:
        return "…" + key[-1:]
    return "…" + key[-4:]


def _sync_consumers():
    """Update modules that imported client/MODEL by value at import time."""
    for name in ("mycode.agent", "mycode.context.compact",
                 "mycode.context.system"):
        mod = sys.modules.get(name)
        if mod is None:
            continue
        if hasattr(mod, "client"):
            mod.client = client
        if hasattr(mod, "MODEL"):
            mod.MODEL = MODEL


def configure(api_key=_UNSET, base_url=_UNSET, model=_UNSET):
    """Apply runtime configuration and rebuild the shared OpenAI client.

    Omitted arguments keep their current value; passing ``api_key=None``
    explicitly clears the key.  The Web UI calls this when settings are saved,
    so agent/compaction/system prompt all use the new endpoint at once.
    """
    global API_KEY, BASE_URL, MODEL, client
    with _config_lock:
        if api_key is not _UNSET:
            API_KEY = api_key
        if base_url is not _UNSET:
            BASE_URL = base_url
        if model is not _UNSET:
            MODEL = model
        client = OpenAI(api_key=API_KEY or "not-set", base_url=BASE_URL)
        _sync_consumers()
        return client
