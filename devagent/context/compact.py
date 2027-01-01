# context/compact.py — when the conversation gets too long, summarize the old
# turns into one message and keep the recent ones verbatim. The summary prompt
# is structured: we tell the model EXACTLY what to preserve, because a vague
# "summarize this" loses the one decision the next turn depends on.
import copy

from ..images import strip_images
from ..llm import client, MODEL
from .budget import COMPACT_AT, count_context, count_messages

SUMMARY_PROMPT = """Summarize the conversation so far so it can continue in a fresh
context. Respond with TEXT ONLY - no tool calls. Preserve, under these headings:
1. Goal - what the user is ultimately trying to do (quote them).
2. Done - what has been accomplished, with file names.
3. Current state - files changed, tests passing/failing, what works now.
4. Decisions - choices made and WHY (this is the part naive summaries lose).
5. Next step - the immediate next action.
Be specific: file paths, function names, error messages. Omit chatter."""

KEEP_RECENT = 6  # minimum recent messages kept verbatim
KEEP_TAIL_TOKENS = 8_000  # verbatim tail budget, by tokens not count
_failures = 0  # circuit breaker: stop hammering a failing summarizer


def _safe_cut(history):
    """Pick where the verbatim tail starts without stranding a tool result.

    Taking exactly the last KEEP_RECENT messages can split an assistant
    tool-call message (in `old`) from its `tool` results (in `recent`). OpenAI
    rejects both halves of that split, so move the cut back to include the
    matching assistant message. The tail is therefore at least KEEP_RECENT
    messages, and both summary input and continued history stay valid.
    """
    # Tail by tokens: walk back until the budget is spent, but always
    # keep at least the last message; then un-strand tool results.
    cut = len(history)
    spent = 0
    while cut > 0 and len(history) - cut < KEEP_RECENT:
        spent += count_messages([history[cut - 1]])
        cut -= 1
        if spent >= KEEP_TAIL_TOKENS:
            break
    cut = min(cut, max(0, len(history) - 1))
    while cut > 0 and history[cut].get("role") == "tool":
        cut -= 1
    return cut


def compact(messages, force=False):
    system, history = messages[0], messages[1:]
    if len(history) <= 1 or (not force and len(history) <= KEEP_RECENT
                             and count_messages(messages) < COMPACT_AT):
        return messages
    cut = _safe_cut(history)
    if cut <= 0:  # everything is one indivisible recent tool-call block
        return messages
    old, recent = history[:cut], history[cut:]
    # Image payloads never reach the summarizer and do not survive
    # compaction: each becomes a note so the summary can mention it.
    old = copy.deepcopy(old)
    dropped_images = strip_images(
        old, note="[image attached by the user; omitted in compaction]")
    # summarize the OLD turns with the structured prompt
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[*old, {"role": "user", "content": SUMMARY_PROMPT}])
    summary = (resp.choices[0].message.content or "").strip()
    if not summary:
        # An empty summary must never replace real history.
        raise ValueError("compaction returned an empty summary")
    note = (f"\n\n[{dropped_images} attached image(s) were dropped "
            "by compaction; only their description in the summary "
            "remains.]" if dropped_images else "")
    boundary = {"role": "user", "content":
                "[Earlier conversation was compacted to save context. Summary follows.]\n\n"
                + summary + note
                + "\n\n[End of summary. Recent messages continue verbatim.]"}
    return [system, boundary, *recent]  # system + summary + recent tail


def maybe_compact(messages, force=False):
    global _failures
    if not force and count_context(messages) < COMPACT_AT:
        return messages  # common case: do nothing
    if _failures >= 2 and not force:
        return messages  # circuit breaker: summarizer keeps failing
    print("\x1b[2m … context is full, compacting older turns …\x1b[0m")
    before = count_messages(messages)
    try:
        compacted = compact(messages, force=force)
    except Exception:
        _failures += 1
        raise
    if compacted is messages or (not force and count_messages(compacted) >= before):
        _failures += 1  # no progress: do not loop compacting every step
        return messages
    _failures = 0
    after = count_messages(compacted)
    print(f"\x1b[2m … compacted {before:,} → {after:,} tokens\x1b[0m")
    return compacted


# run_agent(), just before client.chat.completions.create(...):
#     messages = maybe_compact(messages)
