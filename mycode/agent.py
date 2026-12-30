# agent.py — the loop that turns a chatbot into an agent. The model asks for
# tools; we run the safe ones, gate the rest, feed every result back, repeat
# until it stops asking. This is the whole game. (Week 5)
#
# Week 6 wiring: before every model call, maybe_compact(messages) checks the
# context budget and summarizes older turns if needed.
import json

from .context.budget import count_messages
from .context.compact import maybe_compact
from .llm import client, MODEL
from .tools.edit import edit_file
from .tools.fs import read_file, write_file
from .tools.permissions import classify, Decision
from .tools.search import glob_files, grep_search
from .tools.shell import run_bash
from .tools.specs import TOOL_SPECS

MAX_STEPS = 40
ALLOWLIST = set()  # grows as the user says "always allow"

TOOLS = {  # name -> python function
    "read_file": read_file, "write_file": write_file, "edit_file": edit_file,
    "run_bash": run_bash, "glob_files": glob_files, "grep_search": grep_search,
}


def clear_allowlist():
    """Forget every remembered 'always allow' choice."""
    ALLOWLIST.clear()


def run_agent(messages, ask_user, on_event=None):
    """Run the tool loop until the model answers.

    `on_event(kind, data)` is an optional observer used by the Web UI. It is
    purely additive: the CLI/tests call run_agent(messages, ask_user) as before.
    """
    def emit(kind, **data):
        if on_event is not None:
            on_event(kind, data)

    for step in range(MAX_STEPS):
        # When compaction returns a new list, update the caller's list in place
        # so the REPL keeps the compacted history for the next turn too.
        before_compact = count_messages(messages)
        compacted = maybe_compact(messages)
        if compacted is not messages:
            emit("compacted", before=before_compact, after=count_messages(compacted))
        messages[:] = compacted
        resp = client.chat.completions.create(
            model=MODEL, messages=messages, tools=TOOL_SPECS)
        msg = resp.choices[0].message
        messages.append(msg.model_dump(exclude_none=True))
        if not msg.tool_calls:  # no tools -> it's done
            return msg.content
        for call in msg.tool_calls:  # honor EVERY call w/ a result
            result = dispatch(call, ask_user, on_event)  # (the API requires it)
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": result})
    return "[stopped: hit the step limit]"


def dispatch(call, ask_user, on_event=None):
    def emit(kind, **data):
        if on_event is not None:
            on_event(kind, data)

    name = call.function.name

    def rejected(content, reason, decision="error", args=None):
        emit("tool_call", call_id=call.id, name=name, args=args,
             reason=reason, decision=decision)
        emit("tool_result", call_id=call.id, content=content)
        return content

    try:
        args = json.loads(call.function.arguments or "{}")
    except json.JSONDecodeError as e:
        return rejected(f"<tool_error>bad arguments: {e}</tool_error>",
                        "bad arguments")
    if not isinstance(args, dict):
        return rejected("<tool_error>bad arguments: expected a JSON object</tool_error>",
                        "bad arguments")
    if name not in TOOLS:
        return rejected(f"<tool_error>unknown tool: {name}</tool_error>",
                        "unknown tool", args=args)
    decision, why = classify(name, args, ALLOWLIST)
    emit("tool_call", call_id=call.id, name=name, args=args,
         reason=why, decision=decision)
    if decision == Decision.DENY:
        content = f"<tool_error>denied: {why}</tool_error>"
        emit("tool_result", call_id=call.id, content=content)
        return content
    if decision == Decision.ASK:
        choice = ask_user(name, args, why)  # blocks for a human
        if choice == "always":
            if name == "run_bash":
                parts = str(args.get("command", "")).split()
                if parts:
                    ALLOWLIST.add(f"run_bash:{parts[0]}")
            else:
                ALLOWLIST.add(name)
        elif choice != "yes":
            content = "<tool_error>the user denied this action</tool_error>"
            emit("tool_result", call_id=call.id, content=content)
            return content
    try:
        content = TOOLS[name](**args)  # finally: run it
    except TypeError as e:
        content = f"<tool_error>bad arguments for {name}: {e}</tool_error>"
    except Exception as e:  # a tool failure is data for the model, not a crash
        content = f"<tool_error>{type(e).__name__}: {e}</tool_error>"
    emit("tool_result", call_id=call.id, content=content)
    return content
