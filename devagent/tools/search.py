# tools/search.py — glob_files and grep_search.
#
# Glob semantics are the standard ones: '*' and '?' never cross '/', a '**'
# segment crosses directories and also matches zero directories (so
# '**/*.py' includes root-level files and 'src/**/*.py' includes files
# directly in src/).  '[...]' character classes (with '[!...]' negation)
# and '{a,b}' brace alternation are supported; dotfiles are matched like
# any other file.  For grep_search, a file pattern without '/' matches the
# basename at any depth (so the default '*' and '*.py' search everywhere),
# while a pattern with '/' is matched against the full relative path
# (so 'src/*.py' means exactly that directory).
#
# Files are enumerated with ripgrep when it is on PATH and with an internal
# walk otherwise; both paths respect .gitignore (root and nested, including
# negation, directory-only and anchored patterns), skip noise directories
# and symlinks, and never return sensitive files or anything outside the
# project root.  Content search likewise prefers ripgrep (whose regex
# engine cannot backtrack catastrophically); the internal matcher runs in a
# child process under a deadline, so a pathological pattern is killed and
# partial results are returned instead of hanging a threaded server.
#
# Newest-first ordering and hard caps are not niceties: they are
# context-budget policy.
import base64
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

try:
    from .paths import SENSITIVE_DIRS, is_sensitive, project_root
except ImportError:  # executed as a script by the internal grep worker
    sys.path.insert(0, os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    from devagent.tools.paths import SENSITIVE_DIRS, is_sensitive, project_root

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
GLOB_LIMIT = 100
GREP_LIMIT = 250
GREP_TIMEOUT_S = 10.0
_LIST_TIMEOUT_S = 30.0
_RG_BATCH_FILES = 64
_TIMEOUT_NOTE = "… [search timed out — partial results; narrow your pattern]"
_LIMIT_NOTE = "… [250-hit limit] narrow your pattern"


# --------------------------------------------------------------------------
# Glob translation
# --------------------------------------------------------------------------

def _translate_segment(segment):
    """Regex for one path segment: '*'/'?'/'[...]' never match '/'."""
    out = []
    i = 0
    while i < len(segment):
        ch = segment[i]
        if ch == "*":
            out.append("[^/]*")
            while i < len(segment) and segment[i] == "*":
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "\\" and i + 1 < len(segment):
            out.append(re.escape(segment[i + 1]))
            i += 2
        elif ch == "[":
            parsed = _parse_class(segment, i)
            if parsed is None:
                out.append(re.escape(ch))
                i += 1
            else:
                out.append(parsed[0])
                i = parsed[1]
        else:
            out.append(re.escape(ch))
            i += 1
    return "".join(out)


def _parse_class(segment, start):
    """Parse '[...]' at segment[start]; -> (regex, next_index) or None."""
    i = start + 1
    negated = i < len(segment) and segment[i] == "!"
    if negated:
        i += 1
    chars = []
    if i < len(segment) and segment[i] == "]":  # ']' first is a literal
        chars.append("]")
        i += 1
    while i < len(segment) and segment[i] != "]":
        if segment[i] == "\\" and i + 1 < len(segment):
            chars.append(segment[i + 1])
            i += 2
        else:
            chars.append(segment[i])
            i += 1
    if i >= len(segment) or not chars:
        return None
    if negated:
        if "/" not in chars:
            chars.append("/")  # a negated class must still not cross '/'
    else:
        chars = [c for c in chars if c != "/"]
        if not chars:
            return "(?!)", i + 1  # class could only match '/': never
    body = []
    for pos, c in enumerate(chars):
        if c == "-" and 0 < pos < len(chars) - 1:
            body.append("-")  # range, e.g. a-z
        else:
            body.append(re.escape(c))
    return "[" + ("^" if negated else "") + "".join(body) + "]", i + 1


def _translate_glob(pattern):
    """Regex matching a whole relative path for a '/'-separated pattern."""
    segments = [s for s in pattern.split("/") if s not in ("", ".")]
    collapsed = []
    for seg in segments:  # 'a/**/**/b' is just 'a/**/b'
        if seg == "**" and collapsed and collapsed[-1] == "**":
            continue
        collapsed.append(seg)
    segments = collapsed
    out = []
    need_sep = False
    for idx, seg in enumerate(segments):
        if seg == "**":
            if len(segments) == 1:
                out.append(".*")
                need_sep = False
            elif idx == 0:
                out.append("(?:[^/]+/)*")  # zero or more directories
                need_sep = False
            elif idx == len(segments) - 1:
                out.append("/.*")  # everything under the preceding dir
                need_sep = False
            else:
                out.append("(?:/[^/]+)*")  # zero or more directories
                need_sep = True
        else:
            if need_sep:
                out.append("/")
            out.append(_translate_segment(seg))
            need_sep = True
    return "".join(out)


def _expand_braces(pattern, limit=256):
    """Expand '{a,b}' alternation (nesting allowed); literal if malformed
    or if expansion would explode past the limit."""
    start = None
    depth = 0
    in_class = False
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
        elif ch == "[":
            in_class = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                inner = pattern[start + 1:i]
                alternatives = _split_alternatives(inner)
                if alternatives is None:  # no top-level comma: literal
                    return [pattern]
                expanded = []
                for alt in alternatives:
                    for rest in _expand_braces(
                            pattern[:start] + alt + pattern[i + 1:], limit):
                        expanded.append(rest)
                        if len(expanded) > limit:
                            return [pattern]
                return expanded
        i += 1
    return [pattern]


def _split_alternatives(inner):
    parts = []
    depth = 0
    in_class = False
    last = 0
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
        elif ch == "[":
            in_class = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(inner[last:i])
            last = i + 1
        i += 1
    if not parts:
        return None
    parts.append(inner[last:])
    return parts


def _compile_glob(pattern, basename_if_no_slash=False):
    """-> list of (regex, match_basename_only).  Patterns that are absolute
    or escape the project ('..' segment) compile to nothing: no matches,
    never a leak outside the root."""
    if not isinstance(pattern, str) or not pattern:
        return []
    compiled = []
    for expanded in _expand_braces(pattern):
        pat = expanded
        while pat.startswith("./"):
            pat = pat[2:]
        if not pat or pat.startswith("/"):
            continue
        if pat.endswith("/") and len(pat) > 1:
            pat = pat.rstrip("/") + "/**"  # 'src/' means everything in src/
        segments = [s for s in pat.split("/") if s not in ("", ".")]
        if not segments or ".." in segments:
            continue
        pat = "/".join(segments)
        basename_only = basename_if_no_slash and "/" not in pat
        try:
            if basename_only:
                regex = re.compile(_translate_segment(pat))
            else:
                regex = re.compile(_translate_glob(pat))
        except re.error:
            continue  # e.g. a reversed range '[z-a]': matches nothing
        compiled.append((regex, basename_only))
    return compiled


def _matches(compiled, rel):
    for regex, basename_only in compiled:
        target = rel.rsplit("/", 1)[-1] if basename_only else rel
        if regex.fullmatch(target):
            return True
    return False


# --------------------------------------------------------------------------
# .gitignore (internal walk)
# --------------------------------------------------------------------------

class _IgnoreRule:
    __slots__ = ("base", "negated", "dir_only", "anchored", "regex")

    def __init__(self, base, negated, dir_only, anchored, regex):
        self.base = base          # dir containing the .gitignore, '' = root
        self.negated = negated
        self.dir_only = dir_only
        self.anchored = anchored
        self.regex = regex


def _parse_gitignore(text, base):
    rules = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        line = re.sub(r"(?<!\\) +$", "", line)  # trailing spaces ignored
        if not line or line.startswith("#"):
            continue
        negated = False
        if line.startswith("\\#") or line.startswith("\\!"):
            line = line[1:]
        elif line.startswith("!"):
            negated = True
            line = line[1:]
        if not line:
            continue
        dir_only = line.endswith("/")
        if dir_only:
            line = line.rstrip("/")
        if not line:
            continue
        anchored = "/" in line
        if line.startswith("/"):
            line = line.lstrip("/")
            if not line:
                continue
        try:
            if anchored:
                regex = re.compile(_translate_glob(line))
            else:
                regex = re.compile(_translate_segment(line))
        except re.error:
            continue  # a malformed rule must not break the whole search
        rules.append(_IgnoreRule(base, negated, dir_only, anchored, regex))
    return rules


def _is_ignored(rules, rel, is_dir):
    """Last matching rule wins, as in git.  Directory exclusion prunes the
    walk, so a file under an excluded directory cannot be re-included by a
    later negation — again as in git."""
    for rule in reversed(rules):
        if rule.dir_only and not is_dir:
            continue
        if rule.base:
            if not rel.startswith(rule.base + "/"):
                continue
            sub = rel[len(rule.base) + 1:]
        else:
            sub = rel
        target = sub if rule.anchored else sub.rsplit("/", 1)[-1]
        if rule.regex.fullmatch(target):
            return not rule.negated
    return False


def _load_gitignore(root, rel_dir):
    path = os.path.join(root, rel_dir, ".gitignore") if rel_dir \
        else os.path.join(root, ".gitignore")
    if os.path.islink(path):
        return []  # never follow a link out of the project for rules
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return _parse_gitignore(f.read(), rel_dir)
    except OSError:
        return []


def _walk_internal(root):
    """All project files as forward-slash relative paths, honoring
    .gitignore at every level, skipping noise/sensitive directories and
    symlinks (a symlinked dir or file can escape the project)."""
    found = []
    stack = [("", ())]
    while stack:
        rel_dir, parent_rules = stack.pop()
        rules = parent_rules + tuple(_load_gitignore(root, rel_dir))
        abs_dir = os.path.join(root, rel_dir) if rel_dir else root
        try:
            with os.scandir(abs_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name in SKIP_DIRS or entry.name in SENSITIVE_DIRS:
                        continue
                    if _is_ignored(rules, rel, is_dir=True):
                        continue
                    stack.append((rel, rules))
                elif entry.is_file(follow_symlinks=False):
                    if is_sensitive(rel) or _is_ignored(rules, rel, False):
                        continue
                    found.append(rel)
            except OSError:
                continue
    return found


# --------------------------------------------------------------------------
# File enumeration (ripgrep preferred, internal walk otherwise)
# --------------------------------------------------------------------------

def _is_safe_rel(root, rel, dir_cache):
    """Belt-and-braces filter applied to either enumeration path: inside
    the project, no noise/sensitive directory, not a sensitive file, and
    no symlinked component."""
    if not rel or rel.startswith("/") or ".." in rel.split("/"):
        return False
    parts = rel.split("/")
    if any(p in SKIP_DIRS or p in SENSITIVE_DIRS for p in parts[:-1]):
        return False
    if is_sensitive(rel):
        return False
    prefix = ""
    for part in parts:
        prefix = f"{prefix}/{part}" if prefix else part
        cached = dir_cache.get(prefix)
        if cached is None:
            cached = os.path.islink(os.path.join(root, prefix))
            dir_cache[prefix] = cached
        if cached:
            return False
    return os.path.isfile(os.path.join(root, rel))


def _list_files_rg(rg, root):
    """File list from ripgrep, or None to fall back to the internal walk.
    Flags align ripgrep with the internal walk: hidden files included,
    .gitignore respected (root and nested, even without a .git dir), but
    .ignore/.rgignore, global excludes, .git/info/exclude and parent-dir
    rules are off so both paths mean the same thing.  The user's glob is
    deliberately not passed to ripgrep: a whitelist -g would override
    .gitignore.  Noise directories are excluded with blacklist globs and
    again by the post-filter."""
    cmd = [rg, "--files", "--null", "--hidden", "--no-require-git",
           "--no-ignore-dot", "--no-ignore-exclude", "--no-ignore-global",
           "--no-ignore-parent", "--color=never"]
    for name in sorted(SKIP_DIRS | SENSITIVE_DIRS):
        cmd += ["-g", f"!**/{name}/**"]
    try:
        proc = subprocess.run(cmd, cwd=root, capture_output=True,
                              timeout=_LIST_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode not in (0, 1):  # 1 = no files
        return None
    text = proc.stdout.decode("utf-8", errors="surrogateescape")
    paths = [p[2:] if p.startswith("./") else p
             for p in text.split("\0") if p]
    if os.sep != "/":  # relative paths are forward-slash on every OS
        paths = [p.replace(os.sep, "/") for p in paths]
    return paths


def _list_files(root):
    rg = shutil.which("rg")
    listed = _list_files_rg(rg, root) if rg else None
    if listed is None:
        listed = _walk_internal(root)
    cache = {}
    return sorted({rel for rel in listed if _is_safe_rel(root, rel, cache)})


def glob_files(pattern):
    root = project_root()
    compiled = _compile_glob(pattern)
    if not compiled:
        return "(no matches)"
    hits = []
    for rel in _list_files(root):
        if _matches(compiled, rel):
            try:
                mtime = os.path.getmtime(os.path.join(root, rel))
            except OSError:
                continue  # vanished between listing and stat
            hits.append((rel, mtime))
    hits.sort(key=lambda item: (-item[1], item[0]))  # newest first: the
    shown = [rel for rel, _ in hits[:GLOB_LIMIT]]     # file you touched
    note = f"\n… {len(hits) - GLOB_LIMIT} more (narrow the pattern)" \
        if len(hits) > GLOB_LIMIT else ""             # last matters most
    return "\n".join(shown) + note if shown else "(no matches)"


# --------------------------------------------------------------------------
# Content search
# --------------------------------------------------------------------------

def _format_match(rel, lineno, text):
    return f"{rel}:{lineno}: {text.rstrip()[:200]}"


def _grep_inprocess(root, pattern, files, deadline, emit):
    """Search files in this process, emitting formatted matches per file.
    The deadline is checked between files and every 128 lines; a single
    pathological line can still block inside re, which is why the normal
    internal path runs this in a child process that can be killed.
    -> (timed_out, truncated)"""
    rx = re.compile(pattern)
    total = 0
    for rel in files:
        if time.monotonic() >= deadline:
            return True, False
        batch = []
        try:
            with open(os.path.join(root, rel), encoding="utf-8",
                      errors="replace") as f:
                for lineno, line in enumerate(f, 1):
                    if lineno % 128 == 0 and time.monotonic() >= deadline:
                        if batch:
                            emit(batch)
                        return True, False
                    if rx.search(line):
                        batch.append(_format_match(rel, lineno, line))
                        if total + len(batch) >= GREP_LIMIT:
                            emit(batch[:GREP_LIMIT - total])
                            return False, True
        except OSError:
            continue
        if batch:
            emit(batch)
            total += len(batch)
    return False, False


def _stream_process(cmd, cwd, input_bytes, deadline, on_line):
    """Run cmd, feeding input_bytes to stdin and each stdout line to
    on_line (return False to stop early).  Kills the child at the
    deadline.  Reader/writer threads keep pipes from deadlocking and make
    the deadline enforceable from any thread (no signals).
    -> (returncode, stderr_text, timed_out)"""
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    lines = queue.Queue()
    stderr_chunks = []

    def read_stdout():
        try:
            for line in proc.stdout:
                lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)

    def read_stderr():
        kept = 0
        try:
            while True:  # always drain, keep only the first chunk of it
                chunk = proc.stderr.read1(8192)
                if not chunk:
                    break
                if kept < 65536:
                    stderr_chunks.append(chunk)
                    kept += len(chunk)
        except (OSError, ValueError):
            pass

    def write_stdin():
        try:
            if input_bytes:
                proc.stdin.write(input_bytes)
            proc.stdin.close()
        except (OSError, ValueError):
            pass

    threads = [threading.Thread(target=fn, daemon=True)
               for fn in (read_stdout, read_stderr, write_stdin)]
    for thread in threads:
        thread.start()
    timed_out = False
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                proc.kill()
                break
            try:
                line = lines.get(timeout=remaining)
            except queue.Empty:
                timed_out = True
                proc.kill()
                break
            if line is None:
                break
            if on_line(line) is False:
                proc.kill()
                break
    finally:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    return proc.returncode, b"".join(stderr_chunks).decode(
        "utf-8", errors="replace"), timed_out


def _worker_main():
    """Child-process entry point for the internal matcher: one JSON job on
    stdin, JSON batches of formatted matches on stdout."""
    job = json.load(sys.stdin)
    deadline = time.monotonic() + job["budget"]

    def emit(batch):
        sys.stdout.write(json.dumps({"matches": batch}) + "\n")
        sys.stdout.flush()

    timed_out, truncated = _grep_inprocess(
        job["root"], job["pattern"], job["files"], deadline, emit)
    sys.stdout.write(json.dumps(
        {"done": True, "timed_out": timed_out, "truncated": truncated}) + "\n")
    sys.stdout.flush()


def _grep_internal(root, pattern, files, budget):
    """Internal content search in a killable child process (this file run
    as a script, so no package import path is assumed).  Falls back to
    in-process matching only if the child cannot be started at all.
    -> (matches, timed_out, truncated)"""
    out = []
    state = {"done": False, "timed_out": False, "truncated": False}

    def on_line(line):
        try:
            message = json.loads(line)
        except ValueError:
            return True
        if message.get("matches"):
            out.extend(message["matches"])
        if message.get("done"):
            state.update(done=True, timed_out=message["timed_out"],
                         truncated=message["truncated"])
        return True

    script = os.path.abspath(__file__)
    if script.endswith(".pyc"):
        script = script[:-1]
    if sys.executable and os.path.isfile(script):
        job = json.dumps({"root": root, "pattern": pattern, "files": files,
                          "budget": budget}).encode("utf-8")
        try:
            # The child enforces the budget itself between lines; the
            # parent deadline (budget + grace for startup) is what kills
            # it when a single line backtracks catastrophically.
            _, _, killed = _stream_process(
                [sys.executable, script], root, job,
                time.monotonic() + budget + 1.0, on_line)
            if state["done"]:
                return out, state["timed_out"], state["truncated"]
            if killed:
                return out, True, len(out) >= GREP_LIMIT
            if out:
                return out, True, len(out) >= GREP_LIMIT  # died mid-search
        except OSError:
            out = []
    timed_out, truncated = _grep_inprocess(
        root, pattern, files, time.monotonic() + budget, out.extend)
    return out, timed_out, truncated


def _rg_text(value, errors="surrogateescape"):
    """A ripgrep JSON text/bytes field as a string.  Paths keep
    surrogateescape so they round-trip to the candidate list; matched
    line text uses 'replace', like the internal matcher's file reading."""
    if not isinstance(value, dict):
        return ""
    if "text" in value:
        return value["text"]
    if "bytes" in value:
        return base64.b64decode(value["bytes"]).decode(
            "utf-8", errors=errors)
    return ""


def _grep_rg(rg, root, pattern, files, budget):
    """Content search via ripgrep over the already-filtered candidate
    files (explicit paths, so ignore rules are not re-decided here).
    Returns None when ripgrep cannot compile the pattern (look-around,
    backreferences, \\n, ...), so the caller uses the internal matcher
    with full Python regex syntax.  -> (matches, timed_out, truncated)"""
    deadline = time.monotonic() + budget
    try:
        probe = subprocess.run(
            [rg, "--color=never", "-e", pattern, "--", os.devnull],
            cwd=root, capture_output=True,
            timeout=max(0.1, deadline - time.monotonic()))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if probe.returncode == 2:  # regex ripgrep cannot express
        return None
    order = {rel: idx for idx, rel in enumerate(files)}
    out = []
    for start in range(0, len(files), _RG_BATCH_FILES):
        if time.monotonic() >= deadline:
            return out, True, False
        batch = files[start:start + _RG_BATCH_FILES]
        found = []  # (candidate order, line number, formatted)

        def on_line(line, found=found):
            try:
                event = json.loads(line)
            except ValueError:
                return True
            if event.get("type") != "match":
                return True
            data = event["data"]
            rel = _rg_text(data["path"])
            if rel.startswith("./"):
                rel = rel[2:]
            if os.sep != "/":
                rel = rel.replace(os.sep, "/")
            if rel not in order:
                return True  # never report outside the candidate set
            found.append((order[rel], data["line_number"], _format_match(
                rel, data["line_number"],
                _rg_text(data["lines"], errors="replace"))))
            return True

        cmd = [rg, "--json", "--text", "--sort", "path",
               f"--max-count={GREP_LIMIT}", "--color=never",
               "-e", pattern, "--"] + ["./" + rel for rel in batch]
        try:
            returncode, _, timed_out = _stream_process(
                cmd, root, None, deadline, on_line)
        except OSError:
            return None if not out else (out, True, False)
        if returncode == 2 and not found and not timed_out:
            # e.g. a ripgrep too old for these flags, or every file in the
            # batch unreadable: let the internal matcher decide instead of
            # silently reporting no matches.
            return None
        found.sort(key=lambda item: (item[0], item[1]))
        for _, _, formatted in found:
            if len(out) >= GREP_LIMIT:
                return out, False, True
            out.append(formatted)
        if len(out) >= GREP_LIMIT:
            return out, False, True
        if timed_out:
            return out, True, False
    return out, False, False


def grep_search(pattern, glob="*"):
    try:
        re.compile(pattern)
    except (re.error, TypeError) as e:
        return f"<tool_error>invalid regex: {e}</tool_error>"
    root = project_root()
    compiled = _compile_glob(glob, basename_if_no_slash=True)
    if not compiled:
        return "(no matches)"
    files = [rel for rel in _list_files(root) if _matches(compiled, rel)]
    if not files:
        return "(no matches)"
    budget = GREP_TIMEOUT_S
    result = None
    rg = shutil.which("rg")
    if rg:
        result = _grep_rg(rg, root, pattern, files, budget)
    if result is None:
        result = _grep_internal(root, pattern, files, budget)
    out, timed_out, truncated = result
    if truncated:
        out = out[:GREP_LIMIT] + [_LIMIT_NOTE]
    elif timed_out:
        out = out + [_TIMEOUT_NOTE]
    return "\n".join(out) if out else "(no matches)"


if __name__ == "__main__":
    _worker_main()
