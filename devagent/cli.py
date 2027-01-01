"""Interactive REPL and one-shot CLI for devagent (Weeks 5 + 6 assembled)."""

import argparse
import atexit
import os
import sys
import time
import uuid

from . import (__version__, images as images_mod, llm, prompt_templates,
               skills as skills_mod, webstore)
from .mcp import McpManager
from .tools.background import MANAGER as BG_MANAGER
from .checkpoints import CheckpointManager, CheckpointStore
from .agent import (ALLOWLIST, AgentStopped, VisionNotSupported,
                    run_agent)
from .usage import add_usage, empty_usage, format_usage
from .context.budget import (COMPACT_AT, CONTEXT_WINDOW, context_breakdown,
                             context_report, exact_record, restore_exact)
from .context.compact import compact
from .context.prefetch import project_snapshot
from .context.system import build_system_prompt
from .context import memory as memory_mod
from .ui import ask_user

HELP = """Commands:
  /context   show the token budget (system prompt vs. conversation)
  /compact   summarize older turns now (recent turns stay verbatim)
  /model [NAME]  show or switch the model of the active provider
  /provider [NAME]  list providers, or switch the active one (saved)
  /usage     show token usage for this session
  /sessions  list saved sessions for this project
  /resume [ID]  resume a saved session (latest if no ID)
  /checkpoints  list this session's file checkpoints (newest first)
  /rollback [N|ID]  restore a checkpoint (default: newest; N = list number)
  /mcp       list MCP servers from .devagent/settings.json and their tools
  /mcp reload  reconnect MCP servers (after editing the settings file)
  /bg        list background processes (servers/watchers)
  /bg output ID  show a background process's recent output
  /bg stop ID    stop a background process
  /memory    show instruction files and memory notes
  /skills    list skills (project .devagent/skills, user ~/.devagent/skills)
  /prompts   list prompt templates; /prompts ID fills one into the next line
  /image PATH  attach an image (png/jpg/webp/gif) to the next message;
               /image lists pending, /image clear drops them
  /help      show this help
  /exit      quit

Anything else is sent to the agent. Read-only tools (read_file, glob_files,
grep_search) run automatically; writes and shell commands ask first, and
dangerous shell commands (rm -rf /, force push, curl | sh, ...) are denied.
Project rules/hooks in .devagent/settings.json apply here too. Before the
first write/edit of each turn a checkpoint snapshots the affected files;
shell changes are not snapshotted. MCP servers configured in the same
file (mcpServers) connect at startup; their tools appear as
mcp__<server>__<tool> and ask before every call unless a project rule
allows them."""


def _reconfigure_stdout():
    # The UI uses box-drawing characters and arrows; make redirected output on
    # Windows UTF-8 instead of failing on a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _print_context(messages, usage=None):
    print(context_report(messages))
    b = context_breakdown(messages)
    if b["total"] is None:
        print("  exact size unknown until the first model call "
              f"({b['messages']} messages)")
    else:
        print(f"  last call input ..... {b['prompt_tokens']:,} tok")
        print(f"  last call output .... {b['completion_tokens']:,} tok")
        print(f"  messages ............ {b['messages']}")
    totals = usage or empty_usage()
    total_in = int(totals.get("prompt_tokens") or 0)
    total_out = int(totals.get("completion_tokens") or 0)
    print(f"  conversation total .. {total_in + total_out:,} tok "
          f"(input {total_in:,} + output {total_out:,}, all turns)")


def _print_checkpoints(store):
    checkpoints = store.list()
    if not checkpoints:
        print("no checkpoints for this session yet "
              "(one is created before the first write/edit of a turn)")
        return
    for index, cp in enumerate(checkpoints, 1):
        when = time.strftime("%Y-%m-%d %H:%M",
                             time.localtime(cp["created_at"]))
        files = ", ".join(
            f["path"] + (" (skipped)" if f["skipped"]
                         else "" if f["existed"] else " (new)")
            for f in cp["files"])
        print(f"{index}. {cp['id']}  {when}  {cp['label']}")
        print(f"   files: {files}")
    print("shell (run_bash) changes are not snapshotted. "
          "Restore with /rollback [N|ID].")


def _rollback(store, selector):
    report = store.rollback(selector or None)
    if report is None:
        print("no such checkpoint — see /checkpoints")
        return False
    print(f"rolled back checkpoint {report['checkpoint_id']}"
          + (f" ({report['label']})" if report["label"] else ""))
    for path in report["restored"]:
        print(f"  restored: {path}")
    for path in report["deleted"]:
        print(f"  deleted (created in that turn): {path}")
    for path in report["unchanged"]:
        print(f"  unchanged: {path}")
    for item in report["skipped"]:
        print(f"  skipped (not restored): {item['path']} — {item['reason']}")
    for item in report["errors"]:
        print(f"  error: {item['path']} — {item['error']}")
    print("note: shell (run_bash) changes are not snapshotted or undone.")
    return not report["errors"]


def _print_mcp(manager):
    status = manager.status()
    if not status:
        print("no MCP servers configured "
              "(add \"mcpServers\" to .devagent/settings.json)")
        return
    for server in status:
        line = (f"{server['name']} [{server['transport']}] "
                f"{server['status']}")
        if server["status"] == "connected":
            line += f" — {server['tool_count']} tool(s)"
        print(line)
        if server.get("error"):
            print(f"   error: {server['error']}")
        for tool in server["tools"]:
            print(f"   {tool}")


def _print_providers(settings):
    providers = settings.get("providers") or []
    if not providers:
        print(f"no saved providers; using environment "
              f"({llm.MODEL} via {llm.BASE_URL}). "
              f"Add providers in the Web UI settings.")
        return
    active_id = settings.get("active_provider_id")
    for provider in providers:
        mark = "*" if provider["id"] == active_id else " "
        key = "key set" if provider["api_key"] else "no key"
        print(f"{mark} {provider['name']}  {provider['model']} via "
              f"{provider['base_url']} ({key})")
    print("switch with /provider NAME")


def _all_prompt_templates(state_dir):
    saved = webstore.load_settings(state_dir)
    return (prompt_templates.builtin_templates()
            + list(saved.get("prompt_templates") or []))


def _print_prompt_templates(state_dir):
    for template in _all_prompt_templates(state_dir):
        kind = "builtin" if template.get("builtin") else "yours"
        print(f"{template['id']}  [{kind}]  {template['title']} — "
              f"{template['description']}")
    print("fill one with /prompts ID; it lands in the next input line, "
          "editable before you send it.")


def _fill_prompt_template(state_dir, selector, input_fn=input):
    """Ask for the template's fields; return filled text or None."""
    templates = _all_prompt_templates(state_dir)
    template = next((t for t in templates if t["id"] == selector), None) \
        or next((t for t in templates
                 if t["title"].lower() == selector.lower()), None)
    if template is None:
        print(f"no such prompt template: {selector} — /prompts lists them")
        return None
    values = {}
    for field in template["fields"]:
        suffix = "" if field.get("required", True) else " (optional)"
        values[field["key"]] = input_fn(
            f"{field['label']}{suffix}: ").strip()
    return prompt_templates.fill_template(template["body"], values)


def _compact_now(messages):
    new_messages = compact(messages)
    if new_messages is messages:
        print("nothing to compact yet (need more than 6 recent messages)")
        return
    messages[:] = new_messages
    print("compacted (system prompt + summary + recent tail kept); "
          "exact size unknown until the next model call")


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="devagent",
        description="devagent — a coding agent with twelve tools, permissions, "
                    "AGENTS.md project memory, automatic compaction, and a "
                    "local Web UI.")
    parser.add_argument("--cwd", default=".", metavar="DIR",
                        help="project directory to work in (default: current directory)")
    parser.add_argument("-p", "--prompt", metavar="TEXT",
                        help="run one request and exit instead of starting the REPL")
    parser.add_argument("--no-prefetch", action="store_true",
                        help="do not pre-load the project file tree into the first turn")
    parser.add_argument("--prefetch-files", type=int, default=40, metavar="N",
                        help="max files listed in the pre-fetched tree (default: 40)")
    parser.add_argument("--web", action="store_true",
                        help="start the local Web UI (opens in your browser)")
    parser.add_argument("--host", default="127.0.0.1", metavar="HOST",
                        help="host for --web (default: 127.0.0.1, local only)")
    parser.add_argument("--port", type=int, default=8765, metavar="PORT",
                        help="port for --web (default: 8765)")
    parser.add_argument("--no-browser", action="store_true",
                        help="with --web, do not open the browser automatically")
    parser.add_argument("--resume", nargs="?", const="", default=None,
                        metavar="ID",
                        help="resume a saved CLI session (latest if no ID)")
    parser.add_argument("--sessions", action="store_true",
                        help="list saved CLI sessions for this project and exit")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv=None):
    _reconfigure_stdout()
    args = _parse_args(argv)

    if not os.path.isdir(args.cwd):
        print(f"devagent: --cwd is not a directory: {args.cwd}", file=sys.stderr)
        return 2
    os.chdir(args.cwd)

    if args.web:
        if args.prompt is not None:
            print("devagent: --web cannot be combined with -p/--prompt",
                  file=sys.stderr)
            return 2
        # The Web UI starts even without a key so the user can enter it (and
        # the model/base URL) in the in-app settings dialog.
        from .webui import run_web
        try:
            return run_web(
                os.getcwd(), host=args.host, port=args.port,
                prefetch=not args.no_prefetch,
                prefetch_files=args.prefetch_files,
                open_browser=not args.no_browser,
            )
        except OSError as e:
            print(f"devagent: could not start the Web UI on "
                  f"{args.host}:{args.port}: {e}", file=sys.stderr)
            return 2

    # Shared settings: key/model/base_url saved by the Web UI (or a
    # previous /model switch) work in the terminal too.
    state_dir = webstore.default_state_dir()
    saved_settings = webstore.apply_saved_settings(state_dir)

    if args.sessions:
        sessions = webstore.load_sessions(state_dir, os.getcwd())
        if not sessions:
            print("no saved sessions for this project")
        for sess in sessions:
            when = time.strftime("%Y-%m-%d %H:%M",
                                 time.localtime(sess.get("updated_at", 0)))
            print(f"{sess['id']}  {when}  {sess.get('title', '')}")
        return 0

    if not llm.API_KEY:
        print("devagent: API key is not set.\n"
              "  Set DEVAGENT_API_KEY (or OPENAI_API_KEY) to your provider key:\n"
              "  PowerShell:  $env:DEVAGENT_API_KEY = \"sk-...\"\n"
              "  bash/zsh:    export DEVAGENT_API_KEY=sk-...\n"
              "  Or run `python main.py --web` and enter it in Settings.\n"
              f"Optional: DEVAGENT_MODEL (default: {llm.DEFAULT_MODEL}) or "
              f"DEVAGENT_BASE_URL (default: {llm.DEFAULT_BASE_URL}).",
              file=sys.stderr)
        return 2

    # MCP servers connect at session start; a broken one is reported and
    # skipped, never fatal. atexit guarantees subprocess cleanup on every
    # return path (one-shot, REPL exit, errors).
    mcp_manager = McpManager(os.getcwd())
    atexit.register(mcp_manager.close)
    atexit.register(BG_MANAGER.stop_all)
    mcp_status = mcp_manager.ensure_current()
    for server in mcp_status:
        if server["status"] == "connected":
            print(f"mcp: {server['name']} connected "
                  f"({server['tool_count']} tool(s))")
        elif server["status"] == "error":
            print(f"mcp: {server['name']} failed: {server['error']}",
                  file=sys.stderr)

    messages = [{"role": "system", "content": build_system_prompt()}]
    session = {"id": uuid.uuid4().hex[:8], "title": "",
               "created_at": time.time(), "updated_at": time.time(),
               "messages": messages, "usage": empty_usage()}
    session_usage = session["usage"]
    if args.resume is not None:
        sessions = webstore.load_sessions(state_dir, os.getcwd())
        chosen = None
        if args.resume:
            chosen = next((x for x in sessions
                           if x["id"].startswith(args.resume)), None)
        elif sessions:
            chosen = sessions[0]
        if chosen is None:
            print("devagent: no saved session to resume", file=sys.stderr)
            return 2
        session = chosen
        messages = session["messages"]
        session_usage = session.setdefault("usage", empty_usage())
        restore_exact(messages, session.get("exact_context"))
        print(f"resumed session {session['id']}: {session.get('title', '')}")
    first_turn = [len(messages) <= 1]
    memory_loaded = any(tag in messages[0]["content"] for tag in
                        ("<project_instructions", "<user_instructions",
                         "<memory_notes"))

    def user_content(text):
        # Week 6 pre-fetch: seed the first user turn with the file tree so the
        # model does not burn its first turns on glob.
        if first_turn[0] and not args.no_prefetch:
            first_turn[0] = False
            return (project_snapshot(max_files=max(args.prefetch_files, 0))
                    + "\n\n# User request\n" + text)
        first_turn[0] = False
        return text

    def persist():
        # Oversized image payloads stay in the live session only.
        session["messages"] = images_mod.stored_messages(messages)
        session["usage"] = session_usage
        session["exact_context"] = exact_record(messages)
        session["updated_at"] = time.time()
        if not session.get("title"):
            first_user = next((images_mod.text_of(m.get("content"))
                               for m in messages
                               if m.get("role") == "user"), "")
            session["title"] = first_user.splitlines()[-1][:60] \
                if first_user else ""
        try:
            sessions = [x for x in webstore.load_sessions(state_dir,
                                                          os.getcwd())
                        if x["id"] != session["id"]]
            sessions.insert(0, session)
            webstore.save_sessions(state_dir, os.getcwd(), sessions[:50])
        except OSError:
            pass  # persistence must never break the REPL

    pending_images = []

    def run_turn(text, images=None):
        content = user_content(text)
        if images:
            content = images_mod.content_parts(content, images)
        messages.append({"role": "user", "content": content})
        streamed = []
        turn_usage = empty_usage()

        def on_text(delta):
            streamed.append(delta)
            print(delta, end="", flush=True)

        def on_event(kind, data):
            if kind == "subagent":
                label = data.get("subagent_type") or ""
                status = data.get("status") or ""
                detail = data.get("detail") or ""
                print(f"\x1b[2m⛓ subagent[{label}] {status}"
                      f"{' · ' + detail if detail else ''}\x1b[0m",
                      flush=True)
            elif kind == "tool_call":
                indent = "  " if data.get("parent_call_id") else ""
                print(f"\n\x1b[2m{indent}⚙ {data.get('name')}…\x1b[0m",
                      flush=True)
            elif kind == "step" and data.get("step", 1) > 1:
                print(f"\x1b[2m(step {data['step']})\x1b[0m", flush=True)
            elif kind == "checkpoint":
                cp = data.get("checkpoint") or {}
                print(f"\x1b[2m(changed files {cp.get('id', '')} — "
                      f"/rollback to undo this turn's file changes)\x1b[0m",
                      flush=True)

        checkpoint_manager = CheckpointManager(
            CheckpointStore(state_dir, os.getcwd(), session["id"]),
            label=text)
        # Read shared settings for every turn so a limit changed in the
        # Web UI applies to the next CLI turn without a restart.
        turn_settings = webstore.load_settings(state_dir)
        print()
        try:
            answer = run_agent(
                messages, ask_user, on_event=on_event,
                on_text=on_text, usage_out=turn_usage,
                checkpoint_manager=checkpoint_manager,
                mcp_manager=mcp_manager,
                max_parallel_subagents=turn_settings[
                    webstore.MAX_PARALLEL_SUBAGENTS_KEY])
        except VisionNotSupported as e:
            print(f"\ndevagent: {e}", file=sys.stderr)
            add_usage(session_usage, turn_usage)
            persist()
            return False
        except (KeyboardInterrupt, AgentStopped):
            print("\n[interrupted]")
            add_usage(session_usage, turn_usage)
            persist()
            return False
        except Exception as e:  # API/network errors should not kill the REPL
            print(f"\ndevagent: model call failed: {type(e).__name__}: {e}",
                  file=sys.stderr)
            add_usage(session_usage, turn_usage)
            persist()
            return False
        if not streamed:
            print(answer or "")
        elif not str(answer or "").startswith("".join(streamed)):
            # Error/truncation note after streamed text.
            print(f"\n{answer or ''}")
        add_usage(session_usage, turn_usage)
        print(f"\x1b[2m({format_usage(turn_usage, saved_settings, 'turn')}; "
              f"{format_usage(session_usage, saved_settings, 'session')})"
              f"\x1b[0m")
        persist()
        # Truncated/filtered/empty model answers are failures, and a
        # one-shot run must exit nonzero for them.
        return not str(answer or "").startswith("[error:")

    if args.prompt is not None:
        return 0 if run_turn(args.prompt) else 1

    print(f"devagent {__version__} — type /help for commands, /exit to quit")
    print(f"model: {llm.MODEL} via {llm.BASE_URL}")
    print(f"project: {os.getcwd()}  ·  AGENTS.md: "
          f"{'loaded' if memory_loaded else 'not found'}  ·  "
          f"context window: {CONTEXT_WINDOW:,} tok (auto-compact at {COMPACT_AT:,})")
    print("read-only tools auto-run; edits and shell commands ask first.")

    pending_prefill = [""]
    while True:
        try:
            if pending_prefill[0]:
                try:
                    import readline
                    readline.set_pre_input_hook(
                        lambda: readline.insert_text(pending_prefill[0]))
                    try:
                        text = input("\n› ").strip()
                    finally:
                        readline.set_pre_input_hook(None)
                except ImportError:
                    print(pending_prefill[0])
                    text = input("\n› ").strip()
                pending_prefill[0] = ""
            else:
                text = input("\n› ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text in ("/exit", "/quit"):
            break
        if text == "/help":
            print(HELP)
            continue
        if text == "/context":
            _print_context(messages, session_usage)
            continue
        if text == "/compact":
            try:
                _compact_now(messages)
            except Exception as e:
                print(f"devagent: compaction failed: {type(e).__name__}: {e}",
                      file=sys.stderr)
            continue
        if text == "/usage":
            print(format_usage(session_usage, saved_settings, "session"))
            continue
        if text == "/model" or text.startswith("/model "):
            name = text[len("/model"):].strip()
            if not name:
                print(f"model: {llm.MODEL} via {llm.BASE_URL}")
            else:
                llm.configure(model=name)
                merged = dict(saved_settings)
                merged["model"] = name
                saved_settings = webstore.save_settings(state_dir, merged)
                print(f"model switched to {name} (saved to shared settings)")
            continue
        if text == "/provider" or text.startswith("/provider "):
            wanted = text[len("/provider"):].strip()
            saved_settings = webstore.load_settings(state_dir)
            if not wanted:
                _print_providers(saved_settings)
            else:
                provider = webstore.find_provider(saved_settings, wanted)
                if provider is None:
                    print(f"no such provider: {wanted} — /provider lists them")
                else:
                    saved_settings = webstore.set_active_provider(
                        state_dir, provider["id"])
                    webstore.apply_saved_settings(state_dir)
                    print(f"provider switched to {provider['name']} "
                          f"({llm.MODEL} via {llm.BASE_URL}, saved)")
            continue
        if text == "/sessions":
            for sess in webstore.load_sessions(state_dir, os.getcwd()):
                when = time.strftime("%Y-%m-%d %H:%M",
                                     time.localtime(sess.get("updated_at", 0)))
                print(f"{sess['id']}  {when}  {sess.get('title', '')}")
            continue
        if text == "/resume" or text.startswith("/resume "):
            wanted = text[len("/resume"):].strip()
            sessions = webstore.load_sessions(state_dir, os.getcwd())
            chosen = next((x for x in sessions
                           if not wanted or x["id"].startswith(wanted)), None)
            if chosen is None:
                print("no saved session to resume")
            else:
                persist()
                session = chosen
                messages = session["messages"]
                session_usage = session.setdefault("usage", empty_usage())
                restore_exact(messages, session.get("exact_context"))
                first_turn[0] = False
                print(f"resumed session {session['id']}: "
                      f"{session.get('title', '')}")
            continue
        if text == "/checkpoints":
            _print_checkpoints(CheckpointStore(state_dir, os.getcwd(),
                                               session["id"]))
            continue
        if text == "/rollback" or text.startswith("/rollback "):
            _rollback(CheckpointStore(state_dir, os.getcwd(), session["id"]),
                      text[len("/rollback"):].strip())
            continue
        if text == "/mcp" or text.startswith("/mcp "):
            if text[len("/mcp"):].strip() == "reload":
                mcp_manager.ensure_current(force=True)
                print("mcp servers reconnected")
            else:
                mcp_manager.ensure_current()
            _print_mcp(mcp_manager)
            continue
        if text == "/bg" or text.startswith("/bg "):
            parts = text.split()
            if len(parts) == 1:
                print(BG_MANAGER.list_text())
            elif len(parts) == 3 and parts[1] == "output":
                print(BG_MANAGER.output_text(parts[2]))
            elif len(parts) == 3 and parts[1] == "stop":
                print(BG_MANAGER.stop(parts[2]))
            else:
                print("usage: /bg | /bg output ID | /bg stop ID")
            continue
        if text == "/memory":
            status = memory_mod.memory_status(os.getcwd())
            print("instruction files:")
            for s in status["instructions"]:
                mark = "loaded" if s["exists"] else "not found"
                print(f"  {s['label']}  ({mark})")
            print(f"memory notes ({status['notes_path']}):")
            if status["notes"]:
                for note in status["notes"]:
                    print(f"  - {note}")
            else:
                print("  (none)")
            continue
        if text == "/skills":
            status = skills_mod.skills_status(os.getcwd())
            if status["skills"]:
                for s in status["skills"]:
                    mark = "" if s["effective"] else "  (shadowed by project skill)"
                    print(f"  {s['name']}  [{s['scope']}]  {s['description']}{mark}")
            else:
                print("no skills — add one in the web settings, or create "
                      ".devagent/skills/<name>/SKILL.md")
            for e in status["errors"]:
                print(f"  ! {e['scope']} skill folder {e['folder']}: {e['error']}")
            continue
        if text == "/prompts" or text.startswith("/prompts "):
            selector = text[len("/prompts"):].strip()
            if not selector:
                _print_prompt_templates(state_dir)
            else:
                filled = _fill_prompt_template(state_dir, selector)
                if filled:
                    pending_prefill[0] = filled
                    print("template filled — edit it in the next line, "
                          "then press Enter to send.")
            continue
        if text == "/image" or text.startswith("/image "):
            arg = text[len("/image"):].strip().strip('"').strip("'")
            if not arg:
                if pending_images:
                    for img in pending_images:
                        print(f"  attached: {img['name']} "
                              f"({img['size']:,} bytes)")
                    print("they go with your next message")
                else:
                    print("no image attached — /image PATH attaches one "
                          "to the next message")
            elif arg == "clear":
                pending_images.clear()
                print("pending images cleared")
            elif len(pending_images) >= images_mod.MAX_IMAGES:
                print(f"max {images_mod.MAX_IMAGES} images per message")
            else:
                try:
                    image = images_mod.load_image_file(
                        os.path.expanduser(arg))
                except ValueError as e:
                    print(f"devagent: {e}")
                else:
                    pending_images.append(image)
                    print(f"attached {image['name']} "
                          f"({image['size']:,} bytes) — "
                          "it goes with your next message")
            continue
        if text.startswith("/"):
            print(f"unknown command: {text} — type /help")
            continue
        images = list(pending_images)
        pending_images.clear()
        run_turn(text, images=images)
        if ALLOWLIST:
            print(f"\x1b[2m(remembered for this session: "
                  f"{', '.join(sorted(ALLOWLIST))})\x1b[0m")
    return 0
