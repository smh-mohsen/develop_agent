# context/budget.py — you can't manage what you don't measure. A cheap token
# estimate (~4 chars/token) is enough to decide WHEN to compact. Counting the
# system prompt separately shows how much budget is fixed overhead vs history.
# The tool definitions ride along on every model call too, so they are
# counted as their own segment; leaving them out undercounts the real
# prompt by roughly the size of the whole tool contract.
import json

from ..tools.specs import TOOL_SPECS


def estimate_tokens(text):
    return len(str(text)) // 4  # good enough for a budget decision


# Calibration: provider-reported prompt tokens vs our estimate, learned
# from real calls so the compaction trigger tracks the actual tokenizer.
_calibration = 1.0


def calibrate(estimated, actual):
    """Learn chars->tokens factor from one provider usage report."""
    global _calibration
    if estimated and actual and estimated > 0 and actual > 0:
        # `estimated` already includes the current calibration factor;
        # compare against the raw estimate so repeated reports converge
        # on the provider's real chars->tokens ratio instead of its root.
        ratio = actual / (estimated / _calibration)
        if 0.25 <= ratio <= 4.0:  # ignore wild outliers
            _calibration = 0.5 * _calibration + 0.5 * ratio
    return _calibration


def reset_calibration():
    global _calibration
    _calibration = 1.0


def count_messages(messages):
    total = 0
    for m in messages:
        total += estimate_tokens(m.get("content") or "")
        # Tool-call arguments are real context too: a 400k-char write_file
        # argument must not count as zero tokens.
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            total += estimate_tokens(fn.get("name") or "")
            total += estimate_tokens(fn.get("arguments") or "")
    return int(total * _calibration)


def count_tools(specs=None):
    """Estimated tokens of the tool definitions sent with every call."""
    if specs is None:
        specs = TOOL_SPECS
    return int(estimate_tokens(json.dumps(specs)) * _calibration)


def count_context(messages, specs=None):
    """Everything the provider sees: messages plus tool definitions."""
    return count_messages(messages) + count_tools(specs)


CONTEXT_WINDOW = 128_000
RESERVE_FOR_REPLY = 8_000  # leave room for the model to answer
COMPACT_AT = CONTEXT_WINDOW - RESERVE_FOR_REPLY - 20_000  # trigger threshold


def context_report(messages):
    total = count_context(messages)
    pct = 100 * total / CONTEXT_WINDOW
    bar = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
    status = "OK" if total < COMPACT_AT else "COMPACT SOON"
    return (f"context: {total:,} / {CONTEXT_WINDOW:,} tokens {bar} {pct:.0f}%"
            f" [{status}]")


def context_breakdown(messages, specs=None):
    """Split the estimate into system prompt, tool definitions, history.

    Used by the `/context` command in the CLI and the web header bar.
    The system prompt is messages[0]; tool definitions are sent with
    every model call, so the total matches what the provider charges.
    """
    system = count_messages(messages[:1])
    tools = count_tools(specs)
    conversation = count_messages(messages[1:])
    return {
        "system": system,
        "tools": tools,
        "conversation": conversation,
        "total": system + tools + conversation,
        "messages": max(len(messages) - 1, 0),
    }
