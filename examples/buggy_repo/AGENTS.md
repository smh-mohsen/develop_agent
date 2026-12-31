# AGENTS.md — demo project rules (loaded automatically by devagent)

## Project
Small Python utility with one known bug: `parse_duration("1h30m")` returns 31
instead of 5400 seconds (it adds the numbers and ignores the units).
`utils.py` is the only source file.

## Commands
- verify: `python verify.py` (must pass before claiming the fix works)
- reproduce: `python -c "import utils; print(utils.parse_duration('1h30m'))"`

## Hard rules
- Find the function with grep_search, then read_file it before editing.
- Fix bugs with edit_file (a surgical edit); do not rewrite the whole file with write_file.
- Run `python verify.py` after the edit and include its real output in your summary.
