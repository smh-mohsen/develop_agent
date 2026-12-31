# tools/paths.py — the project boundary. Every file tool resolves its path
# here first: inside the project root is free, outside needs permission,
# and secrets outside the project (SSH keys etc.) are hard-denied. Sensitive
# files INSIDE the project (.env) stay editable but always ask, every time.
import os

SENSITIVE_NAMES = {".env", ".envrc", "credentials", ".netrc", ".npmrc",
                   ".pypirc", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SENSITIVE_DIRS = {".ssh", ".aws", ".gnupg", ".kube"}


def project_root():
    return os.path.realpath(os.getcwd())


def resolve(path):
    """Absolute, symlink-resolved path (relative = against project root)."""
    raw = os.path.expanduser(str(path))
    if not os.path.isabs(raw):
        raw = os.path.join(project_root(), raw)
    return os.path.realpath(raw)


def is_inside(path, root=None):
    root = root or project_root()
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def is_sensitive(path):
    parts = path.replace("\\", "/").split("/")
    name = parts[-1].lower()
    if name in SENSITIVE_NAMES or name.startswith(".env."):
        return True
    if name.endswith(SENSITIVE_SUFFIXES):
        return True
    return any(p.lower() in SENSITIVE_DIRS for p in parts[:-1])


def is_hard_denied(path):
    """Secrets outside the project: never readable/editable by the agent."""
    if is_inside(path):
        return False
    parts = path.replace("\\", "/").split("/")
    if any(p.lower() in SENSITIVE_DIRS for p in parts):
        return True
    name = parts[-1].lower()
    return name in SENSITIVE_NAMES or name.startswith(".env") \
        or name.endswith(SENSITIVE_SUFFIXES)


def classify_path(path):
    """-> (resolved, inside, sensitive, hard_denied)"""
    resolved = resolve(path)
    return resolved, is_inside(resolved), is_sensitive(resolved), \
        is_hard_denied(resolved)
