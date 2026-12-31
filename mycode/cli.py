"""Interactive REPL and one-shot CLI for mycode (Weeks 5 + 6 assembled)."""

import argparse
import os
import sys

from . import __version__, llm
from .agent import ALLOWLIST, AgentStopped, run_agent
from .context.budget import (COMPACT_AT, CONTEXT_WINDOW, context_breakdown,
                             context_report)
from .context.compact import compact
from .context.prefetch import project_snapshot
from .context.system import build_system_prompt
from .ui import ask_user

HELP = """Commands:
  /context   show the token budget (system prompt vs. conversation)
  /compact   summarize older turns now (recent turns stay verbatim)
  /help      show this help
  /exit      quit

Anything else is sent to the agent. Read-only tools (read_file, glob_files,
grep_search) run automatically; writes and shell commands ask first, and
dangerous shell commands (rm -rf /, force push, curl | sh, ...) are denied."""


def _reconfigure_stdout():
    # The UI uses box-drawing characters and arrows; make redirected output on
    # Windows UTF-8 instead of failing on a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _print_context(messages):
    print(context_report(messages))
    b = context_breakdown(messages)
    print(f"  system prompt ....... {b['system']:,} tok "
          f"(identity + env + git + AGENTS.md)")
    print(f"  conversation ........ {b['conversation']:,} tok "
          f"({b['messages']} messages)")


def _compact_now(messages):
    before = context_breakdown(messages)["total"]
    new_messages = compact(messages)
    if new_messages is messages:
        print("nothing to compact yet (need more than 6 recent messages)")
        return
    messages[:] = new_messages
    after = context_breakdown(messages)["total"]
    print(f"compacted {before:,} → {after:,} tokens "
          f"(system prompt + summary + recent tail kept)")


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="mycode",
        description="mycode — a coding agent with six tools, permissions, "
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
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv=None):
    _reconfigure_stdout()
    args = _parse_args(argv)

    if not os.path.isdir(args.cwd):
        print(f"mycode: --cwd is not a directory: {args.cwd}", file=sys.stderr)
        return 2
    os.chdir(args.cwd)

    if args.web:
        if args.prompt is not None:
            print("mycode: --web cannot be combined with -p/--prompt",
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
            print(f"mycode: could not start the Web UI on "
                  f"{args.host}:{args.port}: {e}", file=sys.stderr)
            return 2

    if not llm.API_KEY:
        print("mycode: API key is not set.\n"
              "  Set MYCODE_API_KEY (or OPENAI_API_KEY) to your provider key:\n"
              "  PowerShell:  $env:MYCODE_API_KEY = \"sk-...\"\n"
              "  bash/zsh:    export MYCODE_API_KEY=sk-...\n"
              "  Or run `python main.py --web` and enter it in Settings.\n"
              f"Optional: MYCODE_MODEL (default: {llm.DEFAULT_MODEL}) or "
              f"MYCODE_BASE_URL (default: {llm.DEFAULT_BASE_URL}).",
              file=sys.stderr)
        return 2

    messages = [{"role": "system", "content": build_system_prompt()}]
    first_turn = [True]
    memory_loaded = "# Project instructions" in messages[0]["content"]

    def user_content(text):
        # Week 6 pre-fetch: seed the first user turn with the file tree so the
        # model does not burn its first turns on glob.
        if first_turn[0] and not args.no_prefetch:
            first_turn[0] = False
            return (project_snapshot(max_files=max(args.prefetch_files, 0))
                    + "\n\n# User request\n" + text)
        first_turn[0] = False
        return text

    def run_turn(text):
        messages.append({"role": "user", "content": user_content(text)})
        try:
            answer = run_agent(messages, ask_user)
        except (KeyboardInterrupt, AgentStopped):
            print("\n[interrupted]")
            return False
        except Exception as e:  # API/network errors should not kill the REPL
            print(f"\nmycode: model call failed: {type(e).__name__}: {e}",
                  file=sys.stderr)
            return False
        print(f"\n{answer or ''}")
        # Truncated/filtered/empty model answers are failures, and a
        # one-shot run must exit nonzero for them.
        return not str(answer or "").startswith("[error:")

    if args.prompt is not None:
        return 0 if run_turn(args.prompt) else 1

    print(f"mycode {__version__} — type /help for commands, /exit to quit")
    print(f"model: {llm.MODEL} via {llm.BASE_URL}")
    print(f"project: {os.getcwd()}  ·  AGENTS.md: "
          f"{'loaded' if memory_loaded else 'not found'}  ·  "
          f"context window: {CONTEXT_WINDOW:,} tok (auto-compact at {COMPACT_AT:,})")
    print("read-only tools auto-run; edits and shell commands ask first.")

    while True:
        try:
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
            _print_context(messages)
            continue
        if text == "/compact":
            try:
                _compact_now(messages)
            except Exception as e:
                print(f"mycode: compaction failed: {type(e).__name__}: {e}",
                      file=sys.stderr)
            continue
        if text.startswith("/"):
            print(f"unknown command: {text} — type /help")
            continue
        run_turn(text)
        if ALLOWLIST:
            print(f"\x1b[2m(remembered for this session: "
                  f"{', '.join(sorted(ALLOWLIST))})\x1b[0m")
    return 0
