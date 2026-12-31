# AGENTS.md — devagent project rules (this file is loaded automatically)

## Project
`devagent` is a small Python 3.10+ coding agent assembled from AI Engineering
Weeks 5 and 6. Week 5 lives in `devagent/tools/` plus `devagent/agent.py`; Week 6
lives in `devagent/context/`. The CLI is `devagent/cli.py`.

## Commands
- test: `python -m pytest -q` (must pass before claiming a change works)
- demo bug check: `python examples/buggy_repo/verify.py` (fails until the demo bug is fixed)
- CLI smoke check: `python main.py --version`

## Hard rules
- Read a file before editing it. Use `edit_file` for small changes; do not
  rewrite whole files just to change a few lines.
- Run `python -m pytest -q` after changing agent, tool, or context behavior,
  and include the real result in your summary.
- Keep tools in `devagent/tools/`, Week 6 context logic in `devagent/context/`,
  and loop/permission dispatch in `devagent/agent.py`.
- Do not weaken the read-before-edit gate, the six edit guards, or the
  dangerous-command denylist to make a test pass.
