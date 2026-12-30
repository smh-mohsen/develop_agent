# context/compact.py — when the conversation gets too long, summarize the old
# turns into one message and keep the recent ones verbatim. The summary prompt
# is structured: we tell the model EXACTLY what to preserve, because a vague
# "summarize this" loses the one decision the next turn depends on.
from ..llm import client, MODEL
from .budget import COMPACT_AT, count_messages

SUMMARY_PROMPT = """Summarize the conversation so far so it can continue in a fresh
context. Respond with TEXT ONLY - no tool calls. Preserve, under these headings:
1. Goal - what the user is ultimately trying to do (quote them).
2. Done - what has been accomplished, with file names.
3. Current state - files changed, tests passing/failing, what works now.
4. Decisions - choices made and WHY (this is the part naive summaries lose).
5. Next step - the immediate next action.
Be specific: file paths, function names, error messages. Omit chatter."""

KEEP_RECENT = 6  # keep this many recent messages verbatim


def _safe_cut(history):
    """Pick where the verbatim tail starts without stranding a tool result.

    Taking exactly the last KEEP_RECENT messages can split an assistant
    tool-call message (in `old`) from its `tool` results (in `recent`). OpenAI
    rejects both halves of that split, so move the cut back to include the
    matching assistant message. The tail is therefore at least KEEP_RECENT
    messages, and both summary input and continued history stay valid.
    """
    cut = max(0, len(history) - KEEP_RECENT)
    while cut > 0 and history[cut].get("role") == "tool":
        cut -= 1
    return cut


def compact(messages):
    system, history = messages[0], messages[1:]
    if len(history) <= KEEP_RECENT:
        return messages
    cut = _safe_cut(history)
    if cut <= 0:  # everything is one indivisible recent tool-call block
        return messages
    old, recent = history[:cut], history[cut:]
    # summarize the OLD turns with the structured prompt
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[*old, {"role": "user", "content": SUMMARY_PROMPT}])
    summary = resp.choices[0].message.content or ""
    boundary = {"role": "user", "content":
                "[Earlier conversation was compacted to save context. Summary follows.]\n\n"
                + summary + "\n\n[End of summary. Recent messages continue verbatim.]"}
    return [system, boundary, *recent]  # system + summary + recent tail


def maybe_compact(messages):
    if count_messages(messages) < COMPACT_AT:
        return messages  # common case: do nothing
    print("\x1b[2m … context is full, compacting older turns …\x1b[0m")
    before = count_messages(messages)
    messages = compact(messages)
    after = count_messages(messages)
    print(f"\x1b[2m … compacted {before:,} → {after:,} tokens\x1b[0m")
    return messages


# run_agent(), just before client.chat.completions.create(...):
#     messages = maybe_compact(messages)
