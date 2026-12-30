# context/system.py — the system prompt is ASSEMBLED, not hardcoded. Static
# identity (cacheable, same every run) comes first; dynamic facts about THIS
# session come after. The order is deliberate: stable prefix = cheaper cache.
import datetime
import os
import platform
import subprocess

from ..llm import MODEL
from .memory import load_project_memory

IDENTITY = """You are mycode, a coding agent that lives in the user's terminal.

# Working style
- Read a file before you edit it. Prefer small, surgical edits.
- Use grep_search and glob_files to explore; never `grep`/`find` via run_bash.
- After a change that should be testable, run the tests and read the output.
- Work in small verified steps. When done, STOP and summarize.

# Honesty
- Never claim you ran a command or read a file unless a tool result shows it.
- If a tool returns <tool_error>, read it and fix your call - don't repeat it."""


def git_status():
    try:
        branch = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5,
        ).stdout.strip()
        short = subprocess.run(
            ["git", "status", "--short"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5,
        ).stdout.strip()
        return f"branch: {branch}\n{short[:2000]}" if branch else ""
    except Exception:
        return ""


def build_system_prompt():
    parts = [IDENTITY]  # 1. static (cacheable)
    env = (f"# Environment\n"
           f"- cwd: {os.getcwd()}\n"
           f"- platform: {platform.system()} ({platform.machine()})\n"
           f"- date: {datetime.date.today().isoformat()}\n"
           f"- model: mycode using {MODEL}")
    parts.append(env)  # 2. dynamic env
    gs = git_status()
    if gs:
        parts.append(f"# Git status\n{gs}")  # 3. dynamic git
    project = load_project_memory()  # 4. AGENTS.md (Part 3)
    if project:
        parts.append(project)
    return "\n\n".join(parts)
