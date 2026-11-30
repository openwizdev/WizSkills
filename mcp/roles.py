import json
from pathlib import Path
import re

CONTRACT = "openwiz.skills-roles.v1"
ROLES = {"orchestrator", "builder", "reviewer", "helper"}
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class RolesError(ValueError):
    pass


def unique_object(pairs):
    document = {}
    for key, value in pairs:
        if key in document:
            raise RolesError("invalid-roles")
        document[key] = value
    return document


def roles_path(explicit):
    if explicit is not None:
        return Path(explicit)
    project = Path(".openwiz/skills-roles.json")
    try:
        project.lstat()
    except FileNotFoundError:
        return Path(__file__).with_name("roles.v1.json")
    return project


def role_filter(role, explicit):
    try:
        path = roles_path(explicit)
        document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    except (OSError, ValueError, RecursionError) as exc:
        raise RolesError("invalid-roles") from exc
    if (not isinstance(document, dict) or set(document) != {"contract", "roles"}
            or document["contract"] != CONTRACT):
        raise RolesError("invalid-roles")
    scopes = document["roles"]
    if not isinstance(scopes, dict) or scopes.keys() - ROLES:
        raise RolesError("invalid-roles")
    named = set()
    for skills in scopes.values():
        if (not isinstance(skills, list)
                or any(not isinstance(name, str) or not SKILL_NAME.fullmatch(name) for name in skills)
                or len(skills) != len(set(skills))):
            raise RolesError("invalid-roles")
        named.update(skills)

    def select(available):
        if named.difference(available):
            raise RolesError("unknown-skill")
        if role not in scopes:
            raise RolesError("unknown-role")
        return scopes[role]

    return select
