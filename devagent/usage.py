"""Token usage accounting and optional cost estimation.

Usage comes from the provider's own `usage` report; nothing is invented.
Cost is computed only when the user configured prices in the shared
settings (`price_input_per_1m` / `price_output_per_1m`, in whatever
currency unit they entered); otherwise only tokens are shown.
"""


def empty_usage():
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def add_usage(total, usage):
    if not usage:
        return total
    for key in total:
        total[key] += int(usage.get(key) or 0)
    return total


def estimate_cost(usage, settings):
    """Return cost in the user's configured unit, or None if unpriced."""
    try:
        price_in = float(settings.get("price_input_per_1m"))
        price_out = float(settings.get("price_output_per_1m"))
    except (TypeError, ValueError, AttributeError):
        return None
    return (usage.get("prompt_tokens", 0) / 1_000_000 * price_in
            + usage.get("completion_tokens", 0) / 1_000_000 * price_out)


def format_usage(usage, settings=None, label="usage"):
    if not usage or not usage.get("total_tokens"):
        return f"{label}: no provider usage reported"
    text = (f"{label}: {usage['total_tokens']:,} tokens "
            f"(in {usage['prompt_tokens']:,} / "
            f"out {usage['completion_tokens']:,})")
    cost = estimate_cost(usage, settings or {})
    if cost is not None:
        text += f" · cost ≈ {cost:.4f}"
    return text
