# AGENTS.md — mycode project rules (this file is loaded automatically)

## Project
`mycode` is a small Python 3.10+ coding agent assembled from AI Engineering
Weeks 5 and 6. Week 5 lives in `mycode/tools/` plus `mycode/agent.py`; Week 6
lives in `mycode/context/`. The CLI is `mycode/cli.py`.

## Commands
- test: `python -m pytest -q` (must pass before claiming a change works)
- demo bug check: `python examples/buggy_repo/verify.py` (fails until the demo bug is fixed)
- CLI smoke check: `python main.py --version`

## Hard rules
- Read a file before editing it. Use `edit_file` for small changes; do not
  rewrite whole files just to change a few lines.
- Run `python -m pytest -q` after changing agent, tool, or context behavior,
  and include the real result in your summary.
- Keep tools in `mycode/tools/`, Week 6 context logic in `mycode/context/`,
  and loop/permission dispatch in `mycode/agent.py`.
- Do not weaken the read-before-edit gate, the six edit guards, or the
  dangerous-command denylist to make a test pass.
