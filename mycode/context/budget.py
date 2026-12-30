# context/budget.py — you can't manage what you don't measure. A cheap token
# estimate (~4 chars/token) is enough to decide WHEN to compact. Counting the
# system prompt separately shows how much budget is fixed overhead vs history.


def estimate_tokens(text):
    return len(str(text)) // 4  # good enough for a budget decision


def count_messages(messages):
    return sum(estimate_tokens(m.get("content") or "") for m in messages)


CONTEXT_WINDOW = 128_000
RESERVE_FOR_REPLY = 8_000  # leave room for the model to answer
COMPACT_AT = CONTEXT_WINDOW - RESERVE_FOR_REPLY - 20_000  # trigger threshold


def context_report(messages):
    total = count_messages(messages)
    pct = 100 * total / CONTEXT_WINDOW
    bar = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
    status = "OK" if total < COMPACT_AT else "COMPACT SOON"
    return (f"context: {total:,} / {CONTEXT_WINDOW:,} tokens {bar} {pct:.0f}%"
            f" [{status}]")


def context_breakdown(messages):
    """Split the estimate into fixed system prompt vs. conversation history.

    Used by the `/context` command in the CLI. The system prompt is messages[0].
    """
    system = count_messages(messages[:1])
    conversation = count_messages(messages[1:])
    return {
        "system": system,
        "conversation": conversation,
        "total": system + conversation,
        "messages": max(len(messages) - 1, 0),
    }
