# tools/specs.py — the six tools, as the model sees them. A tool spec is a
# contract: name, one paragraph of WHEN-to-use, and a strict schema.
def spec(name, description, props, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": props,
                       "required": required, "additionalProperties": False}}}


TOOL_SPECS = [
    spec("read_file",
         "Read a file. Returns numbered lines. Use before any edit.",
         {"path": {"type": "string"},
          "offset": {"type": "integer", "description": "1-based start line"},
          "limit": {"type": "integer", "description": "max lines, default 2000"}},
         ["path"]),
    spec("write_file",
         "Create or fully overwrite a file. For small changes prefer edit_file.",
         {"path": {"type": "string"}, "content": {"type": "string"}},
         ["path", "content"]),
    spec("edit_file",
         "Replace an exact string in a file. old_string must appear EXACTLY "
         "once (include surrounding lines to disambiguate). Read the file first.",
         {"path": {"type": "string"}, "old_string": {"type": "string"},
          "new_string": {"type": "string"}},
         ["path", "old_string", "new_string"]),
    spec("run_bash",
         "Run a shell command in the project directory and return its output. "
         "Describe WHY in `reason`. Prefer read_file/grep_search over cat/grep.",
         {"command": {"type": "string"}, "reason": {"type": "string"},
          "timeout_s": {"type": "integer", "description": "default 120, max 600"}},
         ["command", "reason"]),
    spec("glob_files",
         "Find files by pattern, e.g. '**/*.py'. Newest first. Max 100 results.",
         {"pattern": {"type": "string"}}, ["pattern"]),
    spec("grep_search",
         "Search file contents with a regex. Returns matching lines with "
         "file:line refs. Use this instead of running grep in run_bash.",
         {"pattern": {"type": "string"},
          "glob": {"type": "string", "description": "limit to files, e.g. '*.py'"}},
         ["pattern"]),
]
