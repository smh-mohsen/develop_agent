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
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from . import mcp as mcp_module
from . import project_settings
from .context.budget import (calibrate, count_context, count_messages,
                             record_exact_usage)
from .context.compact import maybe_compact
from .context.system import build_system_prompt
from .images import messages_have_images, strip_images
from .isolation import IsolationError, create_isolation
from .llm import client, MODEL
from .tools import shell as shell_tool
from .tools.edit import edit_file
from .tools.fs import read_file, write_file
from .tools.paths import override_active, project_root, project_root_override
from .tools.permissions import always_key, classify, permission_meta, Decision
from .tools.search import glob_files, grep_search
from .tools.background import (background_list, background_output,
                               background_stop)
from .tools.shell import run_bash
from .tools.web import web_fetch, web_search, WebError
from .context.memory import append_note, find_repo_root, memory_path
from .skills import load_skill
from .tools.specs import TOOL_SPECS

MAX_STEPS = 40
# Subagents (task tool): fresh-context delegates, one level deep only.
DEFAULT_MAX_CONCURRENT_SUBAGENTS = 4
MAX_CONCURRENT_SUBAGENTS = DEFAULT_MAX_CONCURRENT_SUBAGENTS  # legacy alias
MAX_SUBAGENT_STEPS = 20
SUBAGENT_TIMEOUT_S = 600
MAX_SUBAGENT_TIMEOUT_S = 1800
MAX_SUBAGENT_REPORT_CHARS = 30_000
# Permission prompts are serialized across parallel subagents (and the
# main agent): one question on screen at a time, in web and CLI alike.
_ASK_LOCK = threading.Lock()
_USAGE_LOCK = threading.Lock()
ALLOWLIST = set()  # grows as the user says "always allow"
# web_fetch/web_search are read-only (they change nothing locally), so
# plan/review keep them -- but they still ask permission by default,
# because a URL/query leaves the machine (see permissions.py).
READ_ONLY_TOOLS = {"read_file", "glob_files", "grep_search",
                   "background_list", "background_output",
                   "web_fetch", "web_search", "skill",
                   # task stays in plan/review, but dispatch only lets
                   # explore (read-only) subagents run there.
                   "task"}
OVERFLOW_MARKERS = ("context_length", "context length", "maximum context",
                    "too many tokens", "prompt is too long",
                    "context window")


class AgentStopped(Exception):
    """User pressed stop; history is repaired before this propagates."""


class VisionNotSupported(Exception):
    """The provider/model rejected image input.

    Image payloads are stripped from history (replaced by a note) before
    this propagates, so the user's message stays and later turns do not
    keep failing on the same image.
    """


VISION_MARKERS = ("image_url", "image input", "vision", "multimodal",
                  "does not support image", "unsupported content type",
                  "content parts", "invalid content type")


def _is_vision_error(exc):
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(m in text for m in VISION_MARKERS)


TOOLS = {  # name -> python function
    "read_file": read_file, "write_file": write_file, "edit_file": edit_file,
    "run_bash": run_bash, "glob_files": glob_files, "grep_search": grep_search,
    "background_list": background_list,
    "background_output": background_output,
    "background_stop": background_stop,
    "web_fetch": web_fetch, "web_search": web_search,
    # project_root() is the isolated copy inside a general subagent,
    # so a remembered note merges back like any other file change.
    "remember": lambda note: append_note(note, project_dir=project_root()),
    # project_root() is the isolated copy inside a general subagent,
    # which carries the project's .devagent/skills with it.
    "skill": lambda name: load_skill(name, project_dir=project_root()),
}


def clear_allowlist():
    """Forget every remembered 'always allow' choice."""
    ALLOWLIST.clear()


def _specs_for_mode(mode, mcp_manager=None, depth=0):
    if mode in ("plan", "review"):
        # MCP tools are excluded too: their effects are unknown, so they
        # count as mutating.
        specs = [s for s in TOOL_SPECS
                 if s["function"]["name"] in READ_ONLY_TOOLS]
    else:
        specs = list(TOOL_SPECS)
        if mcp_manager is not None:
            specs.extend(mcp_manager.specs())
    if depth > 0:
        # No nesting: a subagent never sees the task tool.
        specs = [s for s in specs if s["function"]["name"] != "task"]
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
              checkpoint_manager=None, mcp_manager=None,
              max_parallel_subagents=DEFAULT_MAX_CONCURRENT_SUBAGENTS,
              _depth=0, _max_steps=None, _deadline=None):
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
    mode only. `max_parallel_subagents` bounds concurrent task calls in
    this turn (callers read it from shared settings for every turn).
    """
    if isinstance(max_parallel_subagents, bool) \
            or not isinstance(max_parallel_subagents, int) \
            or not 1 <= max_parallel_subagents <= 10:
        raise ValueError(
            "max_parallel_subagents must be an integer from 1 to 10")
    def emit(kind, **data):
        if on_event is not None:
            on_event(kind, data)

    def stopped():
        return stop_event is not None and stop_event.is_set()

    def timed_out():
        return _deadline is not None and time.monotonic() >= _deadline

    if _depth == 0:
        shell_tool.STOP_EVENT = stop_event
    if mcp_manager is not None:
        # Pick up settings edits (new/removed servers) without a restart;
        # a failed server contributes no tools and never blocks the turn.
        try:
            mcp_manager.ensure_current()
        except Exception:
            pass
    specs = _specs_for_mode(mode, mcp_manager, depth=_depth)
    overflow_retried = False
    try:
        for step in range(_max_steps or MAX_STEPS):
            if stopped():
                raise AgentStopped("stopped by user")
            if timed_out():
                raise AgentStopped("subagent timed out")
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
                if _is_vision_error(e) and messages_have_images(messages):
                    strip_images(
                        messages,
                        note="[image attached by the user; the current "
                             "model does not support image input]")
                    raise VisionNotSupported(
                        "the current model/provider does not support "
                        f"image input ({type(e).__name__}: {e}). "
                        "Your message was kept; switch to a vision "
                        "model to ask about the image.") from e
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
                    with _USAGE_LOCK:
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
            results = [None] * len(calls)

            def run_one(i, call):
                if stopped():
                    raise AgentStopped("stopped by user")
                if timed_out():
                    raise AgentStopped("subagent timed out")
                return dispatch(
                    call, ask_user, on_event, mode=mode,
                    checkpoint_manager=checkpoint_manager,
                    mcp_manager=mcp_manager, depth=_depth,
                    stop_event=stop_event, usage_out=usage_out)

            # Several task calls in one turn run concurrently (bounded);
            # other calls run on this thread meanwhile. Results land in
            # call order regardless of completion order.
            task_idx = [i for i, c in enumerate(calls)
                        if c.function.name == "task" and _depth == 0]
            pool = None
            futures = {}
            try:
                if len(task_idx) > 1:
                    pool = ThreadPoolExecutor(
                        max_workers=min(max_parallel_subagents,
                                        len(task_idx)),
                        thread_name_prefix="devagent-subagent")
                    futures = {i: pool.submit(run_one, i, calls[i])
                               for i in task_idx}
                for i, call in enumerate(calls):
                    if i not in futures:
                        results[i] = run_one(i, call)
                for i, fut in futures.items():
                    results[i] = fut.result()
            except BaseException:
                if pool is not None:
                    pool.shutdown(wait=True, cancel_futures=True)
                # Repair history: every call without a result gets an
                # error result, so the next turn does not die with 400.
                for i, call in enumerate(calls):
                    messages.append({
                        "role": "tool", "tool_call_id": call.id,
                        "content": results[i] if results[i] is not None else
                        "<tool_error>قطع شد: interrupted by "
                        "the user</tool_error>"})
                raise
            finally:
                if pool is not None:
                    pool.shutdown(wait=True)
            for i, call in enumerate(calls):  # honor EVERY call w/ a result
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": results[i]})
        return "[stopped: hit the step limit]"
    finally:
        if _depth == 0 and shell_tool.STOP_EVENT is stop_event:
            shell_tool.STOP_EVENT = None
        if checkpoint_manager is not None and _depth == 0:
            # Snapshot after-content so this turn's change view
            # never includes later turns' edits.
            checkpoint_manager.finalize()

def dispatch(call, ask_user, on_event=None, mode="build",
             checkpoint_manager=None, settings=None, mcp_manager=None,
             depth=0, stop_event=None, usage_out=None):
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
    if name == "task" and depth > 0:
        return rejected(
            "<tool_error>subagents cannot delegate further</tool_error>",
            "no nested subagents", decision=Decision.DENY, args=args)
    if mode in ("plan", "review") and name == "task" \
            and args.get("subagent_type") != "explore":
        return rejected(
            f"<tool_error>only explore subagents run in {mode} mode"
            "</tool_error>",
            f"{mode} mode is read-only", decision=Decision.DENY, args=args)
    if mode in ("plan", "review") and name not in READ_ONLY_TOOLS:
        # MCP tools land here too: unknown effects count as mutating.
        return rejected(
            f"<tool_error>{name} is not available in {mode} mode</tool_error>",
            f"{mode} mode is read-only", decision=Decision.DENY, args=args)
    if name not in TOOLS and name != "task" \
            and not mcp_module.is_mcp_tool(name):
        return rejected(f"<tool_error>unknown tool: {name}</tool_error>",
                        "unknown tool", args=args)
    project_dir = project_root()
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
    meta["call_id"] = call.id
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
        # One prompt at a time, even with parallel subagents asking.
        with _ASK_LOCK:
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
    if checkpoint_manager is not None and not override_active() \
            and name in ("write_file", "edit_file", "remember"):
        # Snapshot before the first mutation of this file in the turn.
        # Inside an isolated subagent copy there is nothing to snapshot:
        # the merge snapshots each main-tree file before applying it.
        target = (memory_path(find_repo_root(project_dir))
                  if name == "remember"
                  else args.get("path", ""))
        if checkpoint_manager.snapshot_before(target):
            emit("checkpoint", checkpoint=checkpoint_manager.summary())
    try:
        if name == "task":
            content = _run_subagent(
                call, args, ask_user, on_event, mode=mode,
                checkpoint_manager=checkpoint_manager,
                mcp_manager=mcp_manager, stop_event=stop_event,
                usage_out=usage_out)
        elif mcp_module.is_mcp_tool(name):
            # MCP mutations are not checkpoint-snapshotted (like shell).
            if mcp_manager is None:
                raise mcp_module.McpError(
                    f"MCP tool '{name}' is not available "
                    "(no MCP servers are connected in this session)")
            content = mcp_manager.call(name, args)
        else:
            content = TOOLS[name](**args)  # finally: run it
    except AgentStopped:
        raise  # user stop inside a subagent stops the whole turn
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


def _run_subagent(call, args, ask_user, on_event, mode="build",
                  checkpoint_manager=None, mcp_manager=None,
                  stop_event=None, usage_out=None):
    """Run one delegated task with fresh context; return its report.

    Same tools, permissions, hooks and rules as the parent. explore
    runs in plan mode (read-only tools only, no MCP) in the main tree;
    general runs in build mode inside an isolated copy (git worktree
    or temp copy, see isolation.py) and merges back file by file only
    on success -- conflicts are reported, never overwritten, merged
    files land in the parent's changed-files record, and a failed
    subagent leaves the main tree untouched. The subagent never sees
    the task tool. Its exact provider usage is merged into the
    parent's usage_out. Failures come back as a tool error, never as
    a crashed turn -- except a user stop, which propagates.
    """
    def emit(kind, **data):
        if on_event is not None:
            on_event(kind, data)

    task = str(args.get("task") or "").strip()
    sub_type = args.get("subagent_type")
    if not task:
        return "<tool_error>bad arguments for task: empty task</tool_error>"
    if sub_type not in ("explore", "general"):
        return ("<tool_error>bad arguments for task: subagent_type must "
                "be explore or general</tool_error>")
    try:
        timeout = int(args.get("timeout_s") or SUBAGENT_TIMEOUT_S)
    except (TypeError, ValueError):
        timeout = SUBAGENT_TIMEOUT_S
    timeout = max(1, min(timeout, MAX_SUBAGENT_TIMEOUT_S))

    main_cwd = os.getcwd()
    isolation = None
    if sub_type == "general":
        try:
            isolation = create_isolation(main_cwd)
        except IsolationError as e:
            emit("subagent", call_id=call.id, subagent_type=sub_type,
                 task=task, status="error", detail=str(e)[:200])
            return (f"<tool_error>subagent (general) could not start "
                    f"in an isolated copy: {e}. The main tree was not "
                    f"touched.</tool_error>")
    emit("subagent", call_id=call.id, subagent_type=sub_type, task=task,
         status="running",
         isolation=isolation.kind if isolation else None,
         isolation_root=isolation.work_root if isolation else None)
    instruction = (
        "\n\n# Subagent assignment\n"
        "You are a subagent working on one delegated task. You cannot "
        "see the parent conversation and you cannot delegate further. "
        + ("You are read-only: investigate and report; do not try to "
           "change anything. " if sub_type == "explore" else
           "You may edit files and run commands; every action still "
           "passes the user's permission gate. You are working in an "
           "isolated copy of the project: your changes merge back to "
           "the main tree file by file only if you finish "
           "successfully, and a file that also changed in the main "
           "tree meanwhile conflicts and is not overwritten. Stay "
           "within the files your assignment gives you; do not touch "
           "files assigned to other parallel subagents. ")
        + "Finish with a self-contained final report: what you found or "
          "changed (files, evidence), how you verified it, and anything "
          "left uncertain. The report is the only thing the parent sees.")
    prompt = build_system_prompt(
        root=isolation.work_root if isolation else None,
        memory_start=main_cwd)
    messages = [
        {"role": "system", "content": prompt + instruction},
        {"role": "user", "content": task},
    ]
    sub_usage = {}
    discarded = ("; its isolated changes were discarded"
                 if isolation is not None else "")

    def sub_event(kind, data):
        data = dict(data or {})
        if kind in ("tool_call", "tool_result"):
            # Namespace inner call ids: model-generated ids can collide
            # across parallel subagents.
            data["call_id"] = f"{call.id}:{data.get('call_id')}"
            data["parent_call_id"] = call.id
            data["subagent_type"] = sub_type
            emit(kind, **data)
            if kind == "tool_call":
                emit("subagent", call_id=call.id, subagent_type=sub_type,
                     task=task, status="running",
                     detail=data.get("name") or "")
        elif kind in ("checkpoint", "hook"):
            emit(kind, **data)
        # text_delta / step / usage stay inside: the parent chat shows
        # the subagent card, not its token stream.

    def run_sub():
        return run_agent(
            messages, ask_user, on_event=sub_event,
            mode="plan" if sub_type == "explore" else "build",
            stop_event=stop_event, usage_out=sub_usage,
            checkpoint_manager=checkpoint_manager,
            mcp_manager=mcp_manager, _depth=1,
            _max_steps=MAX_SUBAGENT_STEPS,
            _deadline=time.monotonic() + timeout)

    try:
        try:
            if isolation is not None:
                with project_root_override(isolation.work_root):
                    report = run_sub()
            else:
                report = run_sub()
        except AgentStopped:
            _merge_usage(usage_out, sub_usage)
            emit("subagent", call_id=call.id, subagent_type=sub_type,
                 task=task, status="error", detail="stopped")
            if stop_event is not None and stop_event.is_set():
                raise  # user pressed stop: the whole turn stops
            return (f"<tool_error>subagent ({sub_type}) timed out after "
                    f"{timeout}s{discarded}</tool_error>")
        except Exception as e:  # model/network failure is data, not a crash
            _merge_usage(usage_out, sub_usage)
            emit("subagent", call_id=call.id, subagent_type=sub_type,
                 task=task, status="error",
                 detail=f"{type(e).__name__}: {e}")
            return (f"<tool_error>subagent ({sub_type}) failed: "
                    f"{type(e).__name__}: {e}{discarded}</tool_error>")
        _merge_usage(usage_out, sub_usage)
        if not isinstance(report, str) or report.startswith(
                ("[error:", "[stopped:")):
            emit("subagent", call_id=call.id, subagent_type=sub_type,
                 task=task, status="error", detail=str(report)[:200])
            return (f"<tool_error>subagent ({sub_type}): {report}"
                    f"{discarded}</tool_error>")
        if len(report) > MAX_SUBAGENT_REPORT_CHARS:
            report = (report[:MAX_SUBAGENT_REPORT_CHARS]
                      + "\n… [report truncated]")
        merge_note = ""
        merge_problem = False
        if isolation is not None:
            def announce_checkpoint():
                if checkpoint_manager is not None:
                    emit("checkpoint",
                         checkpoint=checkpoint_manager.summary())
            try:
                merged = isolation.merge(
                    checkpoint_manager=checkpoint_manager,
                    on_checkpoint=announce_checkpoint)
                merge_note = "\n" + isolation.describe_merge(merged)
                merge_problem = bool(merged["conflicts"]
                                     or merged["errors"])
            except Exception as e:  # merge failure is explicit, not silent
                merge_note = (f"\n[isolation merge failed: "
                              f"{type(e).__name__}: {e}]")
                merge_problem = True
        emit("subagent", call_id=call.id, subagent_type=sub_type,
             task=task, status="error" if merge_problem else "done",
             detail="merge conflict/error" if merge_problem else "",
             usage=dict(sub_usage))
        return f"[subagent {sub_type} report]\n{report}{merge_note}"
    finally:
        if isolation is not None:
            isolation.cleanup()

def _merge_usage(usage_out, sub_usage):
    if usage_out is None or not sub_usage:
        return
    with _USAGE_LOCK:
        for k, v in sub_usage.items():
            usage_out[k] = usage_out.get(k, 0) + v
