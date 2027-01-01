"""Isolated working copies for general subagents.

A general subagent never edits the main tree directly.  It runs in a
throwaway copy -- a detached ``git worktree`` when the project is a git
repository with a HEAD, otherwise a plain temporary copy -- overlaid
with the current (possibly dirty/untracked) main-tree state.  Only a
successful subagent merges back, file by file, against the baseline
manifest taken when it started:

- a file the subagent changed and the main tree did not is applied
  (checkpoint-snapshotted first, so rollback covers merged files);
- a file both sides changed differently is a conflict: it is reported
  explicitly and never silently overwritten;
- a failed/stopped/timed-out subagent merges nothing.

Dependency/cache directories are excluded from the copy and from merge
detection, so build artifacts a subagent creates there do not come
back.  The copy is size-capped; an oversized project fails the
delegation with a clear error instead of copying unbounded data.
"""

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading

MAX_ISOLATION_FILES = 20_000
MAX_ISOLATION_BYTES = 100_000_000  # 100 MB of file content
EXCLUDED_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache",
                 ".mypy_cache", ".ruff_cache", ".tox", ".nox",
                 "node_modules"}
_MERGE_LOCK = threading.Lock()


class IsolationError(Exception):
    """The isolated copy could not be created; main tree untouched."""


def _entry_equal(a, b):
    if a is None or b is None:
        return a is b
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == "file":
        return (a["sha256"] == b["sha256"]
                and bool(a["mode"] & 0o111) == bool(b["mode"] & 0o111))
    if a["kind"] == "link":
        return a["target"] == b["target"]
    return True  # directories: existence is what matters


def _file_entry(path):
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return {"kind": "file", "sha256": digest.hexdigest(), "size": size,
            "mode": os.lstat(path).st_mode & 0o777}


def _entry_for(root, rel):
    """Manifest entry for one relative path, or None if absent/excluded."""
    parts = rel.split("/")
    if any(p in EXCLUDED_DIRS for p in parts):
        return None
    path = os.path.join(root, *parts)
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if os.path.islink(path):
        return {"kind": "link", "target": os.readlink(path),
                "mode": st.st_mode & 0o777}
    if os.path.isdir(path):
        return {"kind": "dir", "mode": st.st_mode & 0o777}
    if os.path.isfile(path):
        try:
            return _file_entry(path)
        except OSError:
            return None
    return {"kind": "other", "mode": st.st_mode & 0o777}


def _manifest(root, enforce_caps=False):
    """{relative/path: entry} for the whole tree, exclusions applied."""
    entries = {}
    total_bytes = 0
    stack = [""]
    while stack:
        rel_dir = stack.pop()
        abs_dir = os.path.join(root, rel_dir) if rel_dir else root
        try:
            with os.scandir(abs_dir) as it:
                children = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for child in children:
            rel = f"{rel_dir}/{child.name}" if rel_dir else child.name
            if child.name == ".git":
                continue  # dir in the main tree, file in a worktree
            try:
                if child.is_symlink():
                    entries[rel] = {
                        "kind": "link", "target": os.readlink(child.path),
                        "mode": child.stat(follow_symlinks=False).st_mode
                        & 0o777}
                elif child.is_dir(follow_symlinks=False):
                    if child.name in EXCLUDED_DIRS:
                        continue
                    entries[rel] = {
                        "kind": "dir",
                        "mode": child.stat(follow_symlinks=False).st_mode
                        & 0o777}
                    stack.append(rel)
                elif child.is_file(follow_symlinks=False):
                    entry = _file_entry(child.path)
                    entries[rel] = entry
                    total_bytes += entry["size"]
                else:
                    entries[rel] = {"kind": "other", "mode": 0}
            except OSError:
                continue
            if enforce_caps and (len(entries) > MAX_ISOLATION_FILES
                                 or total_bytes > MAX_ISOLATION_BYTES):
                raise IsolationError(
                    "project is too large for an isolated subagent copy "
                    f"(over {MAX_ISOLATION_FILES:,} files or "
                    f"{MAX_ISOLATION_BYTES:,} bytes, excluding "
                    f"{', '.join(sorted(EXCLUDED_DIRS))})")
    return entries


def _remove_path(path):
    """Remove a file/link/empty dir. Raises OSError when it cannot."""
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        os.rmdir(path)  # only when empty; excluded content may remain
    elif os.path.lexists(path):
        os.unlink(path)


def _apply_entry(src_root, dst_root, rel, entry):
    """Make dst_root/rel match ``entry`` (None = absent)."""
    dst = os.path.join(dst_root, *rel.split("/"))
    if entry is None:
        _remove_path(dst)
        return
    if entry["kind"] == "dir":
        if os.path.islink(dst) or (os.path.lexists(dst)
                                   and not os.path.isdir(dst)):
            _remove_path(dst)
        os.makedirs(dst, exist_ok=True)
        return
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.isdir(dst) and not os.path.islink(dst):
        _remove_path(dst)  # raises unless empty: explicit, never forced
    if entry["kind"] == "link":
        if os.path.lexists(dst):
            _remove_path(dst)
        os.symlink(entry["target"], dst)
        return
    if entry["kind"] != "file":
        raise OSError(f"unsupported file type at {rel}")
    src = os.path.join(src_root, *rel.split("/"))
    fd, tmp = tempfile.mkstemp(dir=parent or dst_root,
                               prefix=".devagent-merge-")
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out)
        os.chmod(tmp, entry["mode"])
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _sync_tree(src_root, src_manifest, dst_root):
    """Make dst_root match src_manifest (overlay of the current tree)."""
    dst_manifest = _manifest(dst_root)
    changed = [rel for rel in set(src_manifest) | set(dst_manifest)
               if not _entry_equal(src_manifest.get(rel),
                                   dst_manifest.get(rel))]
    # Removals/type-changes deep-first, then creations shallow-first.
    for rel in sorted(changed, key=lambda r: -r.count("/")):
        if src_manifest.get(rel) is None or (
                dst_manifest.get(rel) is not None
                and dst_manifest[rel]["kind"] != src_manifest[rel]["kind"]):
            _remove_path(os.path.join(dst_root, *rel.split("/")))
    for rel in sorted(changed, key=lambda r: r.count("/")):
        entry = src_manifest.get(rel)
        if entry is not None:
            _apply_entry(src_root, dst_root, rel, entry)


def _git(cwd, *args, timeout=120):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


class Isolation:
    """One general subagent's throwaway tree plus its merge-back."""

    def __init__(self, main_cwd):
        self.main_cwd = os.path.realpath(main_cwd)
        self.kind = "copy"          # or "git worktree"
        self.note = ""
        self._parent = None         # temp dir holding the tree
        self._repo_root = None      # main-side merge root
        self._tree_root = None      # isolated-side merge root
        self.work_root = None       # isolated cwd for the subagent
        self._baseline = {}
        self._cleaned = False
        try:
            self._create()
        except BaseException:
            self.cleanup()
            raise

    # -- creation ------------------------------------------------------

    def _create(self):
        repo_root = self._git_repo_root()
        self._parent = tempfile.mkdtemp(prefix="devagent-subagent-")
        if os.name != "nt":
            os.chmod(self._parent, 0o700)
        tree = os.path.join(self._parent, "tree")
        if repo_root is not None:
            self._repo_root = repo_root
            self._baseline = _manifest(repo_root, enforce_caps=True)
            if self._add_worktree(repo_root, tree):
                self.kind = "git worktree"
            else:
                self.note = "git worktree failed; used a plain copy"
                os.makedirs(tree)
                _sync_tree(repo_root, self._baseline, tree)
            self._tree_root = tree
            rel_cwd = os.path.relpath(self.main_cwd, repo_root)
            self.work_root = (tree if rel_cwd == "."
                              else os.path.join(tree, rel_cwd))
            if self.kind == "git worktree":
                # HEAD is not the working tree: overlay dirty/untracked
                # state so the subagent sees exactly what the user sees.
                _sync_tree(repo_root, self._baseline, tree)
        else:
            self._repo_root = self.main_cwd
            self._baseline = _manifest(self.main_cwd, enforce_caps=True)
            os.makedirs(tree)
            _sync_tree(self.main_cwd, self._baseline, tree)
            self._tree_root = tree
            self.work_root = tree
        os.makedirs(self.work_root, exist_ok=True)

    def _git_repo_root(self):
        try:
            proc = _git(self.main_cwd, "rev-parse", "--show-toplevel",
                        timeout=10)
            if proc.returncode != 0:
                return None
            root = os.path.realpath(proc.stdout.strip())
            if not root or not os.path.isdir(root):
                return None
            head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD",
                        timeout=10)
            if head.returncode != 0:
                return None  # no commits yet: plain copy instead
            return root
        except (OSError, subprocess.TimeoutExpired):
            return None

    def _add_worktree(self, repo_root, tree):
        try:
            proc = _git(repo_root, "worktree", "add", "--detach",
                        "--quiet", tree, "HEAD")
            return proc.returncode == 0 and os.path.isdir(tree)
        except (OSError, subprocess.TimeoutExpired):
            return False

    # -- merge back ------------------------------------------------------

    def merge(self, checkpoint_manager=None, on_checkpoint=None):
        """Apply the subagent's changes to the main tree.

        -> {"merged": [...], "conflicts": [...], "errors": [...]}
        Conflicting files are left exactly as the main tree has them.
        Merges are serialized: two subagents finishing together cannot
        interleave their file writes.
        """
        result = {"merged": [], "conflicts": [], "errors": []}
        with _MERGE_LOCK:
            final = _manifest(self._tree_root)
            changed = sorted(
                rel for rel in set(self._baseline) | set(final)
                if not _entry_equal(self._baseline.get(rel),
                                    final.get(rel)))
            # Deletions/type-changes deep-first so a replaced directory
            # is empty when its replacement file lands, then the rest.
            changed.sort(key=lambda r: (
                0 if final.get(r) is None else 1,
                -r.count("/") if final.get(r) is None else r.count("/"),
                r))
            for rel in changed:
                base, want = self._baseline.get(rel), final.get(rel)
                current = _entry_for(self._repo_root, rel)
                if _entry_equal(current, want):
                    continue  # main already has the subagent's result
                if not _entry_equal(current, base):
                    result["conflicts"].append(rel)
                    continue
                if want is not None and want["kind"] == "other":
                    result["errors"].append(
                        f"{rel}: unsupported file type, not merged")
                    continue
                main_abs = os.path.join(self._repo_root, *rel.split("/"))
                try:
                    if checkpoint_manager is not None and (
                            want is None or want["kind"] in ("file", "link")):
                        if checkpoint_manager.snapshot_before(main_abs) \
                                and on_checkpoint is not None:
                            on_checkpoint()
                    _apply_entry(self._tree_root, self._repo_root, rel, want)
                except OSError as e:
                    result["errors"].append(f"{rel}: {e}")
                    continue
                if not _entry_equal(_entry_for(self._repo_root, rel), want):
                    result["errors"].append(
                        f"{rel}: merged content could not be verified")
                    continue
                # The main agent must re-read merged files before editing.
                try:
                    from .tools.fs import READ_STATE
                    READ_STATE.pop(main_abs, None)
                    READ_STATE.pop(rel, None)
                except Exception:
                    pass
                result["merged"].append(rel)
        return result

    def describe_merge(self, result):
        label = self.kind + (f" ({self.note})" if self.note else "")
        parts = [f"[isolation merge: {label}]"]
        if result["merged"]:
            parts.append("merged into the main tree: "
                         + ", ".join(result["merged"]))
        else:
            parts.append("no file changes to merge")
        if result["conflicts"]:
            parts.append(
                "CONFLICTS not applied (changed in the main tree since "
                "the subagent started; the main-tree version was kept): "
                + ", ".join(result["conflicts"]))
        if result["errors"]:
            parts.append("merge errors: " + "; ".join(result["errors"]))
        return "\n".join(parts)

    # -- cleanup ---------------------------------------------------------

    def cleanup(self):
        """Remove the throwaway tree; safe to call more than once."""
        if self._cleaned:
            return True
        self._cleaned = True
        ok = True
        # A server/watcher the subagent started must not outlive its cwd.
        try:
            from .tools.background import MANAGER
            if self._tree_root:
                MANAGER.stop_in(self._tree_root)
        except Exception:
            pass
        if self.kind == "git worktree" and self._tree_root:
            try:
                proc = _git(self._repo_root, "worktree", "remove",
                            "--force", self._tree_root, timeout=60)
                if proc.returncode != 0:
                    ok = False
            except (OSError, subprocess.TimeoutExpired):
                ok = False
        if self._parent:
            shutil.rmtree(self._parent, ignore_errors=True)
            if os.path.exists(self._parent):
                ok = False
            if self.kind == "git worktree" and self._repo_root:
                try:
                    _git(self._repo_root, "worktree", "prune", timeout=30)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        return ok


def create_isolation(main_cwd):
    """-> Isolation; raises IsolationError with the main tree untouched."""
    try:
        return Isolation(main_cwd)
    except IsolationError:
        raise
    except Exception as e:
        raise IsolationError(f"{type(e).__name__}: {e}") from e
