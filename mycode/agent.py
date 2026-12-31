# agent.py — the loop that turns a chatbot into an agent. The model asks for
# tools; we run the safe ones, gate the rest, feed every result back, repeat
# until it stops asking. This is the whole game. (Week 5)
#
# Week 6 wiring: before every model call, maybe_compact(messages) checks the
# context budget and summarizes older turns if needed.
#
# Real Plan/Review mode (mutating tools removed, not just a prompt),
# stop support, history repair on interrupt, finish_reason checks, and
# context-overflow -> compact -> retry once.
import inspect
import json

from .context.budget import calibrate, count_messages
from .context.compact import maybe_compact
from .llm import client, MODEL
from .tools import shell as shell_tool
from .tools.edit import edit_file
from .tools.fs import read_file, write_file
from .tools.permissions import always_key, classify, permission_meta, Decision
from .tools.search import glob_files, grep_search
from .tools.shell import run_bash
from .tools.specs import TOOL_SPECS

MAX_STEPS = 40
ALLOWLIST = set()  # grows as the user says "always allow"
READ_ONLY_TOOLS = {"read_file", "glob_files", "grep_search"}
OVERFLOW_MARKERS = ("context_length", "context length", "maximum context",
                    "too many tokens", "prompt is too long",
                    "context window")


class AgentStopped(Exception):
    """User pressed stop; history is repaired before this propagates."""


TOOLS = {  # name -> python function
    "read_file": read_file, "write_file": write_file, "edit_file": edit_file,
    "run_bash": run_bash, "glob_files": glob_files, "grep_search": grep_search,
}


def clear_allowlist():
    """Forget every remembered 'always allow' choice."""
    ALLOWLIST.clear()


def _specs_for_mode(mode):
    if mode in ("plan", "review"):
        return [s for s in TOOL_SPECS
                if s["function"]["name"] in READ_ONLY_TOOLS]
    return TOOL_SPECS


def _is_overflow(exc):
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(m in text for m in OVERFLOW_MARKERS)


def _call_model(messages, specs):
    return client.chat.completions.create(
        model=MODEL, messages=messages, tools=specs)


def run_agent(messages, ask_user, on_event=None, mode="build",
              stop_event=None):
    """Run the tool loop until the model answers.

    `on_event(kind, data)` is an optional observer used by the Web UI.
    `mode` plan/review removes mutating tools from the model's list.
    `stop_event` (threading.Event) interrupts between steps/tools.
    """
    def emit(kind, **data):
        if on_event is not None:
            on_event(kind, data)

    def stopped():
        return stop_event is not None and stop_event.is_set()

    shell_tool.STOP_EVENT = stop_event
    specs = _specs_for_mode(mode)
    overflow_retried = False
    for step in range(MAX_STEPS):
        if stopped():
            raise AgentStopped("stopped by user")
        before_compact = count_messages(messages)
        compacted = maybe_compact(messages)
        if compacted is not messages:
            emit("compacted", before=before_compact,
                 after=count_messages(compacted))
        messages[:] = compacted
        estimated = count_messages(messages)
        try:
            resp = _call_model(messages, specs)
        except Exception as e:
            if _is_overflow(e) and not overflow_retried:
                overflow_retried = True
                compacted = maybe_compact(messages, force=True)
                messages[:] = compacted
                emit("compacted", before=estimated,
                     after=count_messages(messages))
                resp = _call_model(messages, specs)  # retry exactly once
            else:
                raise
        usage = getattr(resp, "usage", None)
        if usage is not None:
            calibrate(estimated, getattr(usage, "prompt_tokens", None))
        choice = resp.choices[0]
        msg = choice.message
        finish = getattr(choice, "finish_reason", None) or "stop"
        messages.append(msg.model_dump(exclude_none=True))
        if not msg.tool_calls:  # no tools -> it's done (or it failed)
            if finish == "length":
                return ("[error: model response was truncated "
                        "(finish_reason=length)]\n" + (msg.content or ""))
            if finish == "content_filter":
                return "[error: model response was blocked by content filter]"
            if not (msg.content or "").strip():
                return "[error: model returned an empty response]"
            return msg.content
        calls = list(msg.tool_calls)
        for i, call in enumerate(calls):  # honor EVERY call w/ a result
            try:
                if stopped():
                    raise AgentStopped("stopped by user")
                result = dispatch(call, ask_user, on_event, mode=mode)
            except BaseException:
                # Repair history: every remaining call gets an error
                # result, so the next turn does not die with a 400.
                for rest in calls[i:]:
                    messages.append({
                        "role": "tool", "tool_call_id": rest.id,
                        "content": "<tool_error>قطع شد: interrupted by "
                                   "the user</tool_error>"})
                raise
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": result})
    return "[stopped: hit the step limit]"


def dispatch(call, ask_user, on_event=None, mode="build"):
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
    if mode in ("plan", "review") and name not in READ_ONLY_TOOLS:
        return rejected(
            f"<tool_error>{name} is not available in {mode} mode</tool_error>",
            f"{mode} mode is read-only", decision=Decision.DENY, args=args)
    decision, why = classify(name, args, ALLOWLIST)
    meta = permission_meta(name, args)
    emit("tool_call", call_id=call.id, name=name, args=args,
         reason=why, decision=decision, meta=meta)
    if decision == Decision.DENY:
        content = f"<tool_error>denied: {why}</tool_error>"
        emit("tool_result", call_id=call.id, content=content)
        return content
    spec = next(s for s in TOOL_SPECS if s["function"]["name"] == name)
    missing = [r for r in spec["function"]["parameters"]["required"]
               if r not in args]
    if missing:
        return rejected(
            f"<tool_error>bad arguments for {name}: missing {missing}</tool_error>",
            "bad arguments", args=args)
    if decision == Decision.ASK:
        if len(inspect.signature(ask_user).parameters) >= 4:
            choice = ask_user(name, args, why, meta)
        else:
            choice = ask_user(name, args, why)
        if choice == "always":
            key = always_key(name, args)
            if key is None:
                # Never remember sensitive/outside/metachar/interpreter
                # calls, even if the UI offered it by mistake.
                pass
            else:
                ALLOWLIST.add(key)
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
