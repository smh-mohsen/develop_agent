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
import os
from types import SimpleNamespace

from . import mcp as mcp_module
from . import project_settings
from .context.budget import (calibrate, count_context, count_messages,
                             record_exact_usage)
from .context.compact import maybe_compact
from .llm import client, MODEL
from .tools import shell as shell_tool
from .tools.edit import edit_file
from .tools.fs import read_file, write_file
from .tools.permissions import always_key, classify, permission_meta, Decision
from .tools.search import glob_files, grep_search
from .tools.background import (background_list, background_output,
                               background_stop)
from .tools.shell import run_bash
from .tools.web import web_fetch, web_search, WebError
from .tools.specs import TOOL_SPECS

MAX_STEPS = 40
ALLOWLIST = set()  # grows as the user says "always allow"
# web_fetch/web_search are read-only (they change nothing locally), so
# plan/review keep them -- but they still ask permission by default,
# because a URL/query leaves the machine (see permissions.py).
READ_ONLY_TOOLS = {"read_file", "glob_files", "grep_search",
                   "background_list", "background_output",
                   "web_fetch", "web_search"}
OVERFLOW_MARKERS = ("context_length", "context length", "maximum context",
                    "too many tokens", "prompt is too long",
                    "context window")


class AgentStopped(Exception):
    """User pressed stop; history is repaired before this propagates."""


TOOLS = {  # name -> python function
    "read_file": read_file, "write_file": write_file, "edit_file": edit_file,
    "run_bash": run_bash, "glob_files": glob_files, "grep_search": grep_search,
    "background_list": background_list,
    "background_output": background_output,
    "background_stop": background_stop,
    "web_fetch": web_fetch, "web_search": web_search,
}


def clear_allowlist():
    """Forget every remembered 'always allow' choice."""
    ALLOWLIST.clear()


def _specs_for_mode(mode, mcp_manager=None):
    if mode in ("plan", "review"):
        # MCP tools are excluded too: their effects are unknown, so they
        # count as mutating.
        return [s for s in TOOL_SPECS
                if s["function"]["name"] in READ_ONLY_TOOLS]
    specs = list(TOOL_SPECS)
    if mcp_manager is not None:
        specs.extend(mcp_manager.specs())
    return specs


def _is_overflow(exc):
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(m in text for m in OVERFLOW_MARKERS)


def _usage_dict(usage):
    if usage is None:
        return None
    def get(name):
        v = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
        return int(v) if isinstance(v, (int, float)) else None
    prompt, completion = get("prompt_tokens"), get("completion_tokens")
    total = get("total_tokens")
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    if prompt is None and completion is None and total is None:
        return None
    return {"prompt_tokens": prompt or 0,
            "completion_tokens": completion or 0,
            "total_tokens": total or 0}


def _normalize(resp):
    choice = resp.choices[0]
    msg = choice.message
    calls = [SimpleNamespace(
        id=c.id, type="function",
        function=SimpleNamespace(name=c.function.name,
                                 arguments=c.function.arguments or ""))
        for c in (msg.tool_calls or [])]
    return {"content": msg.content, "tool_calls": calls,
            "finish_reason": getattr(choice, "finish_reason", None) or "stop",
            "usage": _usage_dict(getattr(resp, "usage", None))}


def _call_model(messages, specs):
    return _normalize(client.chat.completions.create(
        model=MODEL, messages=messages, tools=specs))


def _call_model_streaming(messages, specs, emit, on_text):
    """Stream tokens; assemble content + tool-call deltas.

    Raises before any delta if the provider rejects streaming, so the
    caller can fall back to a plain call. Once deltas flow, errors
    propagate (retrying would duplicate output).
    """
    try:
        stream = client.chat.completions.create(
            model=MODEL, messages=messages, tools=specs, stream=True,
            stream_options={"include_usage": True})
    except Exception:
        raise _StreamingRejected()
    content_parts, calls, finish, usage = [], {}, None, None
    saw_delta = False
    try:
        for chunk in stream:
            if getattr(chunk, "usage", None) is not None:
                usage = _usage_dict(chunk.usage)
            if not getattr(chunk, "choices", None):
                continue
            choice = chunk.choices[0]
            if getattr(choice, "finish_reason", None):
                finish = choice.finish_reason
            delta = getattr(choice, "delta", None)
            if delta is None:
                continue
            text = getattr(delta, "content", None)
            if text:
                saw_delta = True
                content_parts.append(text)
                emit("text_delta", text=text)
                if on_text is not None:
                    on_text(text)
            for tc in getattr(delta, "tool_calls", None) or []:
                saw_delta = True
                entry = calls.setdefault(
                    tc.index if getattr(tc, "index", None) is not None else len(calls),
                    {"id": None, "name": "", "arguments": ""})
                if getattr(tc, "id", None):
                    entry["id"] = tc.id
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        entry["name"] += fn.name
                    if getattr(fn, "arguments", None):
                        entry["arguments"] += fn.arguments
    except Exception:
        if saw_delta:
            raise
        raise _StreamingRejected()
    tool_calls = [SimpleNamespace(
        id=e["id"] or f"call_{i}", type="function",
        function=SimpleNamespace(name=e["name"], arguments=e["arguments"]))
        for i, e in sorted(calls.items())]
    return {"content": "".join(content_parts) or None,
            "tool_calls": tool_calls,
            "finish_reason": finish or "stop", "usage": usage}


class _StreamingRejected(Exception):
    pass


def run_agent(messages, ask_user, on_event=None, mode="build",
              stop_event=None, on_text=None, stream=False, usage_out=None,
              checkpoint_manager=None, mcp_manager=None):
    """Run the tool loop until the model answers.

    `on_event(kind, data)` is an optional observer used by the Web UI.
    `mode` plan/review removes mutating tools from the model's list.
    `stop_event` (threading.Event) interrupts between steps/tools.
    With `stream=True` (or `on_text`), model tokens stream via
    on_text / "text_delta" events; a provider that rejects streaming
    falls back to a plain call. `usage_out`, if given, accumulates
    prompt/completion/total tokens for the turn. `checkpoint_manager`, if
    given, snapshots each file before its first write/edit of this turn
    (see checkpoints.py); project rules/hooks are loaded fresh from
    .devagent/settings.json for every tool call. `mcp_manager`, if given,
    is synced with the settings file at turn start (connecting any newly
    configured MCP servers) and its tools join the model's list in build
    mode only.
    """
    def emit(kind, **data):
        if on_event is not None:
            on_event(kind, data)

    def stopped():
        return stop_event is not None and stop_event.is_set()

    shell_tool.STOP_EVENT = stop_event
    if mcp_manager is not None:
        # Pick up settings edits (new/removed servers) without a restart;
        # a failed server contributes no tools and never blocks the turn.
        try:
            mcp_manager.ensure_current()
        except Exception:
            pass
    specs = _specs_for_mode(mode, mcp_manager)
    overflow_retried = False
    try:
        for step in range(MAX_STEPS):
            if stopped():
                raise AgentStopped("stopped by user")
            before_compact = count_messages(messages)
            compacted = maybe_compact(messages)
            if compacted is not messages:
                emit("compacted", before=before_compact,
                     after=count_messages(compacted))
            messages[:] = compacted
            estimated = count_context(messages, specs)
            if step > 0:
                emit("step", step=step + 1)
            def call_model():
                if stream or on_text is not None:
                    try:
                        resp = _call_model_streaming(messages, specs, emit,
                                                     on_text)
                    except _StreamingRejected:
                        return _call_model(messages, specs)
                    if not (resp["content"] or "").strip() \
                            and not resp["tool_calls"]:
                        # Some providers/models stream only reasoning or
                        # nothing at all; a plain call often works. Retry
                        # once non-streaming (reasoning is never surfaced
                        # as the answer) and merge both usages.
                        plain = _call_model(messages, specs)
                        # Anchor/calibration need the last call's prompt
                        # size, not the merged two-call usage total.
                        plain["last_prompt_tokens"] = (
                            plain["usage"]["prompt_tokens"]
                            if plain["usage"] else None)
                        plain["last_completion_tokens"] = (
                            plain["usage"]["completion_tokens"]
                            if plain["usage"] else None)
                        if resp["usage"] and plain["usage"]:
                            plain["usage"] = {
                                k: resp["usage"][k] + plain["usage"][k]
                                for k in plain["usage"]}
                        elif resp["usage"]:
                            plain["usage"] = resp["usage"]
                        return plain
                    return resp
                return _call_model(messages, specs)
            try:
                resp = call_model()
            except Exception as e:
                if _is_overflow(e) and not overflow_retried:
                    overflow_retried = True
                    compacted = maybe_compact(messages, force=True)
                    messages[:] = compacted
                    emit("compacted", before=estimated,
                         after=count_messages(messages))
                    resp = call_model()  # retry exactly once
                else:
                    raise
            usage = resp["usage"]
            if usage is not None:
                last_prompt = (resp.get("last_prompt_tokens")
                               if resp.get("last_prompt_tokens") is not None
                               else usage["prompt_tokens"] or None)
                last_completion = (resp.get("last_completion_tokens")
                                   if resp.get("last_completion_tokens")
                                   is not None
                                   else usage["completion_tokens"])
                calibrate(estimated, last_prompt,
                          messages=messages, specs=specs)
                record_exact_usage(messages, last_prompt, last_completion)
                if usage_out is not None:
                    for k, v in usage.items():
                        usage_out[k] = usage_out.get(k, 0) + v
                emit("usage", **usage)
            else:
                # No usage from the provider: exact size is unknown.
                record_exact_usage(messages, None, None)
            finish = resp["finish_reason"]
            content = resp["content"]
            entry = {"role": "assistant"}
            if content is not None:
                entry["content"] = content
            if resp["tool_calls"]:
                entry["tool_calls"] = [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.function.name,
                                  "arguments": c.function.arguments}}
                    for c in resp["tool_calls"]]
            if content is None and not resp["tool_calls"]:
                entry["content"] = ""
            messages.append(entry)
            if not resp["tool_calls"]:  # no tools -> it's done (or it failed)
                if finish == "length":
                    return ("[error: model response was truncated "
                            "(finish_reason=length)]\n" + (content or ""))
                if finish == "content_filter":
                    return "[error: model response was blocked by content filter]"
                if not (content or "").strip():
                    return ("[error: model returned an empty response "
                            f"(finish_reason={finish})]")
                return content
            calls = list(resp["tool_calls"])
            for i, call in enumerate(calls):  # honor EVERY call w/ a result
                try:
                    if stopped():
                        raise AgentStopped("stopped by user")
                    result = dispatch(call, ask_user, on_event, mode=mode,
                                      checkpoint_manager=checkpoint_manager,
                                      mcp_manager=mcp_manager)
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
    finally:
        if checkpoint_manager is not None:
            # Snapshot after-content so this turn's change view
            # never includes later turns' edits.
            checkpoint_manager.finalize()

def dispatch(call, ask_user, on_event=None, mode="build",
             checkpoint_manager=None, settings=None, mcp_manager=None):
    """Gate and run one tool call.

    Project rules/hooks come from .devagent/settings.json, reloaded for
    every call (``settings`` may inject a dict in tests).  Order: classify
    (hard protections > deny/ask rules > sensitive/outside ask > allow
    rules > defaults) -> user prompt when asked -> pre_tool hooks (nonzero
    blocks) -> checkpoint snapshot for write/edit -> tool -> post_tool
    hooks (output appended to the result the model sees).
    """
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
    if mode in ("plan", "review") and name not in READ_ONLY_TOOLS:
        # MCP tools land here too: unknown effects count as mutating.
        return rejected(
            f"<tool_error>{name} is not available in {mode} mode</tool_error>",
            f"{mode} mode is read-only", decision=Decision.DENY, args=args)
    if name not in TOOLS and not mcp_module.is_mcp_tool(name):
        return rejected(f"<tool_error>unknown tool: {name}</tool_error>",
                        "unknown tool", args=args)
    project_dir = os.getcwd()
    settings_error = None
    if settings is None:
        try:
            settings = project_settings.load_settings(project_dir)
        except project_settings.ProjectSettingsError as e:
            settings, settings_error = project_settings.empty_settings(), str(e)
    rules = project_settings.rules_of(settings)
    decision, why = classify(name, args, ALLOWLIST, rules=rules,
                             settings_error=settings_error)
    meta = permission_meta(name, args, rules=rules)
    emit("tool_call", call_id=call.id, name=name, args=args,
         reason=why, decision=decision, meta=meta)
    if decision == Decision.DENY:
        content = f"<tool_error>denied: {why}</tool_error>"
        emit("tool_result", call_id=call.id, content=content)
        return content
    if mcp_module.is_mcp_tool(name):
        required = mcp_manager.required_args(name) \
            if mcp_manager is not None else []
    else:
        spec = next(s for s in TOOL_SPECS if s["function"]["name"] == name)
        required = spec["function"]["parameters"]["required"]
    missing = [r for r in required if r not in args]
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
    if settings_error is None:
        block_reason = project_settings.run_pre_hooks(
            settings, name, args, project_dir)
        if block_reason:
            content = (f"<tool_error>blocked by pre_tool hook: "
                       f"{block_reason}</tool_error>")
            emit("hook", phase="pre_tool", name=name, blocked=True,
                 output=block_reason)
            emit("tool_result", call_id=call.id, content=content)
            return content
    if checkpoint_manager is not None and name in ("write_file", "edit_file"):
        # Snapshot before the first mutation of this file in the turn.
        if checkpoint_manager.snapshot_before(args.get("path", "")):
            emit("checkpoint", checkpoint=checkpoint_manager.summary())
    try:
        if mcp_module.is_mcp_tool(name):
            # MCP mutations are not checkpoint-snapshotted (like shell).
            if mcp_manager is None:
                raise mcp_module.McpError(
                    f"MCP tool '{name}' is not available "
                    "(no MCP servers are connected in this session)")
            content = mcp_manager.call(name, args)
        else:
            content = TOOLS[name](**args)  # finally: run it
    except WebError as e:
        content = f"<tool_error>{e}</tool_error>"
    except mcp_module.McpError as e:
        content = f"<tool_error>{e}</tool_error>"
    except TypeError as e:
        content = f"<tool_error>bad arguments for {name}: {e}</tool_error>"
    except Exception as e:  # a tool failure is data for the model, not a crash
        content = f"<tool_error>{type(e).__name__}: {e}</tool_error>"
    if settings_error is None:
        hook_output = project_settings.run_post_hooks(
            settings, name, args, project_dir, content)
        if hook_output:
            emit("hook", phase="post_tool", name=name, blocked=False,
                 output=hook_output)
            content = f"{content}\n{hook_output}"
    emit("tool_result", call_id=call.id, content=content)
    return content
