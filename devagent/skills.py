# skills.py — on-demand instruction packs ("skills").
#
# A skill is a folder with a SKILL.md: YAML-ish frontmatter (name,
# description) plus a body of standing instructions for one kind of
# task. Skills live in the project (.devagent/skills/<name>/SKILL.md)
# and for the user (~/.devagent/skills/<name>/SKILL.md); the project
# one wins on a name clash. Only names + descriptions enter the system
# prompt; the agent loads the full body with the skill tool when a
# task matches, so a large skill costs no tokens until it is needed.
#
# Loading a skill needs no permission: it only reads a local
# instruction file the user placed (or cloned) -- but that is exactly
# the risk. A cloned repo can ship project skills whose instructions
# the agent will follow, like AGENTS.md. Review .devagent/skills/ in
# a repo you did not write before running the agent there. A project
# rule (Skill / Skill(<name>)) can still ask or deny loading.
import os
import re
import tempfile

from .context.memory import find_repo_root

SKILLS_DIR = os.path.join(".devagent", "skills")
SKILL_FILE = "SKILL.md"
MAX_SKILLS = 100            # listed in the prompt / settings
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 500
MAX_BODY_CHARS = 30_000     # loaded body cap (truncation is marked)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class SkillError(ValueError):
    """A skill file or save request is not usable as-is."""


def validate_name(name):
    text = str(name or "").strip()
    if not NAME_RE.match(text):
        raise SkillError(
            "skill name must be lowercase letters, digits, '-' or '_', "
            f"starting with a letter or digit (max {MAX_NAME_CHARS} chars)")
    return text


def _clean_description(description):
    text = " ".join(str(description or "").split())
    if not text:
        raise SkillError("skill description must not be empty")
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise SkillError(
            f"skill description is longer than {MAX_DESCRIPTION_CHARS} chars")
    return text


def _clean_body(body):
    text = str(body or "").strip()
    if not text:
        raise SkillError("skill body must not be empty")
    if len(text) > MAX_BODY_CHARS:
        raise SkillError(f"skill body is longer than {MAX_BODY_CHARS} chars")
    return text


def skills_root(scope, project_dir=".", home=None):
    """Folder holding skill folders for one scope."""
    if scope == "project":
        return os.path.join(find_repo_root(project_dir), SKILLS_DIR)
    if scope == "user":
        return os.path.join(home or os.path.expanduser("~"), SKILLS_DIR)
    raise SkillError("skill scope must be 'project' or 'user'")


def skill_path(scope, name, project_dir=".", home=None):
    return os.path.join(skills_root(scope, project_dir, home),
                        validate_name(name), SKILL_FILE)


def parse_skill_text(text, fallback_name=""):
    """SKILL.md text -> {name, description, body}. Raises SkillError."""
    raw = str(text or "")
    name, description, body = "", "", raw.strip()
    if raw.startswith("---"):
        lines = raw.splitlines()
        end = next((i for i in range(1, len(lines))
                    if lines[i].strip() == "---"), None)
        if end is None:
            raise SkillError("frontmatter is not closed with ---")
        for line in lines[1:end]:
            key, sep, value = line.partition(":")
            if not sep:
                continue
            value = value.strip().strip("\"'")
            if key.strip() == "name":
                name = value
            elif key.strip() == "description":
                description = value
        body = "\n".join(lines[end + 1:]).strip()
    if not body:
        raise SkillError("skill body must not be empty")
    # A hand-written body may exceed the load cap; load_skill truncates
    # it with a marker instead of the skill vanishing from discovery.
    return {"name": validate_name(name or fallback_name),
            "description": _clean_description(description),
            "body": body}


def render_skill_text(name, description, body):
    return (f"---\nname: {validate_name(name)}\n"
            f"description: {_clean_description(description)}\n---\n\n"
            f"{_clean_body(body)}\n")


def _discover_scope(scope, project_dir, home):
    """(skills, errors) for one scope; bad folders are reported, not fatal."""
    root = skills_root(scope, project_dir, home)
    skills, errors = [], []
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return skills, errors
    for entry in entries:
        folder = os.path.join(root, entry)
        path = os.path.join(folder, SKILL_FILE)
        if not os.path.isdir(folder) or not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                parsed = parse_skill_text(f.read(), fallback_name=entry)
        except (OSError, SkillError) as e:
            errors.append({"scope": scope, "folder": entry,
                           "error": str(e)})
            continue
        skills.append({**parsed, "scope": scope, "folder": entry,
                       "path": path, "effective": True})
    return skills, errors


def discover_skills(project_dir=".", home=None):
    """All skills: {skills, errors}. Project wins a name clash; the
    shadowed user skill stays listed (effective=False) so the settings
    page can show and edit it."""
    project, errors = _discover_scope("project", project_dir, home)
    user, user_errors = _discover_scope("user", project_dir, home)
    errors.extend(user_errors)
    taken = {s["name"] for s in project}
    for s in user:
        s["effective"] = s["name"] not in taken
    skills = sorted(project + user,
                    key=lambda s: (s["name"], s["scope"] != "project"))
    return {"skills": skills[:MAX_SKILLS], "errors": errors}


def effective_skills(project_dir=".", home=None):
    return [s for s in discover_skills(project_dir, home)["skills"]
            if s["effective"]]


def skills_prompt(project_dir=".", home=None):
    """Names + descriptions for the system prompt ('' when none)."""
    found = effective_skills(project_dir, home)
    if not found:
        return ""
    lines = [f"- {s['name']} ({s['scope']}): {s['description']}"
             for s in found]
    return ("# Skills\n"
            "Specialized instruction packs are available. When a task "
            "matches a skill's description, load it with the skill tool "
            "BEFORE acting and follow its instructions for that task. "
            "Only names and descriptions are listed here; the body "
            "costs no tokens until loaded.\n" + "\n".join(lines))


def load_skill(name, project_dir=".", home=None):
    """The skill tool: full body of one effective skill, delimited."""
    wanted = validate_name(name)
    for s in effective_skills(project_dir, home):
        if s["name"] == wanted:
            body = s["body"]
            if len(body) > MAX_BODY_CHARS:
                body = (body[:MAX_BODY_CHARS].rstrip()
                        + f"\n[truncated: {len(body)} chars, "
                          f"showing first {MAX_BODY_CHARS}]")
            folder = os.path.dirname(s["path"])
            return (f'<skill name="{s["name"]}" scope="{s["scope"]}">\n'
                    f"Follow these instructions for this task. Skill "
                    f"folder: {folder} (read referenced files from "
                    f"there when the instructions name them).\n\n"
                    f"{body}\n</skill>")
    available = ", ".join(s["name"]
                          for s in effective_skills(project_dir, home))
    raise SkillError(
        f"no skill named '{wanted}'"
        + (f"; available: {available}" if available else
           "; no skills are installed"))


def skills_status(project_dir=".", home=None):
    """Payload for the settings page / CLI (bodies included)."""
    found = discover_skills(project_dir, home)
    return {
        "skills": [{k: s[k] for k in
                    ("name", "description", "body", "scope", "folder",
                     "effective")}
                   for s in found["skills"]],
        "errors": found["errors"],
        "project_dir": ".devagent/skills",
        "user_dir": "~/.devagent/skills",
    }


def save_skill(scope, name, description, body, project_dir=".", home=None,
               original_name=None, original_scope=None):
    """Create/replace one skill folder; a rename/scope move removes the
    original. Returns the saved skill dict."""
    name = validate_name(name)
    text = render_skill_text(name, description, body)
    path = skill_path(scope, name, project_dir, home)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path),
                               prefix=".skill-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if original_name and (validate_name(original_name) != name
                          or (original_scope or scope) != scope):
        delete_skill(original_scope or scope, original_name,
                     project_dir, home)
    return {"name": name, "scope": scope,
            "description": _clean_description(description)}


def delete_skill(scope, name, project_dir=".", home=None):
    """Remove one skill. Extra files in the folder are kept: only
    SKILL.md goes, and the folder only when it becomes empty."""
    path = skill_path(scope, name, project_dir, home)
    if not os.path.isfile(path):
        raise SkillError(f"no {scope} skill named '{validate_name(name)}'")
    os.unlink(path)
    try:
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass  # folder still holds other files; leave them alone
