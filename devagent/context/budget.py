# context/budget.py — you can't manage what you don't measure.
#
# The displayed budget must behave like the real context: it only grows
# while messages are appended, and it drops only on compaction/reset.
# Three mechanisms keep it honest and stable:
#   1. The raw estimator weights non-ASCII (e.g. Persian) characters
#      near one token each instead of 4 chars/token, so the raw number
#      starts close to the provider's tokenizer.
#   2. The DISPLAYED size is exact only: last provider prompt_tokens
#      plus that call's completion_tokens (what the next call
#      carries). Before the first call, or when usage is missing, it
#      is unknown (dash) — never an estimate dressed as a fact.
#   3. The estimator/calibration remain internal, only to decide when
#      to compact. Nothing estimated is displayed as the budget.
import hashlib
import json

from ..images import IMAGE_TOKEN_ESTIMATE, is_image_part, text_of
from ..tools.specs import TOOL_SPECS


def estimate_tokens(text):
    """Rough token count: ASCII ~4 chars/token, non-ASCII ~0.8/char.

    Persian/Arabic script tokenizes far denser than English in common
    BPE vocabularies; counting it at 4 chars/token undercounts badly
    and forces calibration to swing the displayed numbers around.
    """
    s = str(text)
    non_ascii = sum(1 for ch in s if ord(ch) > 127)
    ascii_chars = len(s) - non_ascii
    return int(ascii_chars / 4 + non_ascii * 0.8)


# Calibration: provider-reported prompt tokens vs our raw estimate,
# learned gently so segment numbers never visibly jump between turns.
_calibration = 1.0
_CALIBRATION_WEIGHT = 0.15
_CALIBRATION_MIN = 0.7
_CALIBRATION_MAX = 1.4

# Per-conversation anchor + last displayed breakdown, keyed by the
# identity of the messages list (web session / CLI REPL keep one list
# per conversation). A fingerprint of the anchored prefix detects
# compaction/reset, which legitimately lets the total drop.
_exact = {}


def _fingerprint(messages):
    # System prompt excluded: it is rebuilt on load, and that must not
    # invalidate the exact record persisted with the chat.
    h = hashlib.sha256()
    for m in messages[1:] if messages and messages[0].get("role") == "system" else messages:
        h.update(str(m.get("role") or "").encode())
        h.update(b"\0")
        content = m.get("content")
        if isinstance(content, list):
            # Multimodal: hash text and a digest of each image payload,
            # never the raw base64 into the fingerprint string.
            for part in content:
                if is_image_part(part):
                    url = str((part.get("image_url") or {}).get("url") or "")
                    h.update(b"image:")
                    h.update(hashlib.sha256(url.encode()).digest())
                elif isinstance(part, dict):
                    h.update(str(part.get("text") or "").encode())
                h.update(b"\0")
        else:
            h.update(str(content or "").encode())
            h.update(b"\0")
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            h.update(str(fn.get("name") or "").encode())
            h.update(str(fn.get("arguments") or "").encode())
            h.update(b"\0")
    return h.hexdigest()


def calibrate(estimated, actual, messages=None, specs=None):
    """Learn from one provider usage report (internal estimate only).

    `estimated` is the (calibrated) count_context() from just before
    the call; `actual` is the provider's prompt_tokens for that call.
    This only tunes the internal compaction trigger; the displayed
    budget comes from record_exact_usage(), never from here.
    """
    global _calibration
    if estimated and actual and estimated > 0 and actual > 0:
        raw = estimated / _calibration
        ratio = actual / raw
        if 0.25 <= ratio <= 4.0:  # ignore wild outliers
            target = min(max(ratio, _CALIBRATION_MIN), _CALIBRATION_MAX)
            _calibration += _CALIBRATION_WEIGHT * (target - _calibration)
    return _calibration


def reset_calibration():
    global _calibration
    _calibration = 1.0
    _exact.clear()


def _raw_messages(messages):
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            # Image payloads are not text tokens; count a fixed internal
            # estimate per image instead of the base64 length.
            total += estimate_tokens(text_of(content))
            total += IMAGE_TOKEN_ESTIMATE * sum(
                1 for p in content if is_image_part(p))
        else:
            total += estimate_tokens(content or "")
        # Tool-call arguments are real context too: a 400k-char write_file
        # argument must not count as zero tokens.
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            total += estimate_tokens(fn.get("name") or "")
            total += estimate_tokens(fn.get("arguments") or "")
    return total


def _raw_tools(specs=None):
    if specs is None:
        specs = TOOL_SPECS
    return estimate_tokens(json.dumps(specs))


def _raw_context(messages, specs=None):
    return _raw_messages(messages) + _raw_tools(specs)


def count_messages(messages):
    return int(_raw_messages(messages) * _calibration)


def count_tools(specs=None):
    """Estimated tokens of the tool definitions sent with every call."""
    return int(_raw_tools(specs) * _calibration)


def count_context(messages, specs=None):
    """Internal estimate of everything the provider sees.

    Used only for the compaction trigger. The displayed budget is
    exact provider usage (see context_breakdown), never this number.
    """
    return count_messages(messages) + count_tools(specs)


CONTEXT_WINDOW = 128_000
RESERVE_FOR_REPLY = 8_000  # leave room for the model to answer
COMPACT_AT = CONTEXT_WINDOW - RESERVE_FOR_REPLY - 20_000  # trigger threshold


def record_exact_usage(messages, prompt_tokens, completion_tokens):
    """Remember the exact size after a model call.

    Displayed context = prompt_tokens + completion_tokens of the most
    recent call: exactly what the next call carries. Missing usage
    clears the record so the UI shows unknown, not an estimate.
    """
    if prompt_tokens is None or completion_tokens is None:
        _exact.pop(id(messages), None)
        return
    _exact[id(messages)] = {
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "count": len(messages),
        "fingerprint": _fingerprint(messages),
    }


def exact_record(messages):
    """Persistable copy of the exact record, or None."""
    exact = _exact.get(id(messages))
    return dict(exact) if exact is not None else None


def restore_exact(messages, record):
    """Restore a persisted exact record for this conversation."""
    if (isinstance(record, dict)
            and isinstance(record.get("prompt_tokens"), int)
            and isinstance(record.get("completion_tokens"), int)
            and isinstance(record.get("count"), int)
            and isinstance(record.get("fingerprint"), str)):
        _exact[id(messages)] = dict(record)
    else:
        _exact.pop(id(messages), None)


def context_report(messages):
    b = context_breakdown(messages)
    if b["total"] is None:
        return (f"context: — / {CONTEXT_WINDOW:,} tokens "
                f"(exact size unknown until the first model call)")
    total = b["total"]
    pct = 100 * total / CONTEXT_WINDOW
    bar = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
    status = "OK" if total < COMPACT_AT else "COMPACT SOON"
    return (f"context: {total:,} / {CONTEXT_WINDOW:,} tokens {bar} {pct:.0f}%"
            f" [{status}]")


def context_breakdown(messages, specs=None):
    """Exact displayed context size from provider usage.

    total = last call's prompt_tokens + completion_tokens. Before the
    first call, after compaction/reset (history rewritten), or when
    the provider reported no usage, total is None (shown as a dash).
    No estimated segment split is presented as exact.
    """
    exact = _exact.get(id(messages))
    if exact is not None and (
            len(messages) < exact["count"]
            or _fingerprint(messages[:exact["count"]])
            != exact["fingerprint"]):
        del _exact[id(messages)]
        exact = None
    if exact is None:
        return {"total": None, "prompt_tokens": None,
                "completion_tokens": None,
                "messages": max(len(messages) - 1, 0)}
    return {
        "total": exact["prompt_tokens"] + exact["completion_tokens"],
        "prompt_tokens": exact["prompt_tokens"],
        "completion_tokens": exact["completion_tokens"],
        "messages": max(len(messages) - 1, 0),
    }
