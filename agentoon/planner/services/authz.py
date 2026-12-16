"""The SINGLE authorization implementation. There is exactly one
``effective_level()``; every read/write/list path resolves through it.

Framework-free: raises domain errors (``NotVisible`` / ``Forbidden``) which the
API layer maps to 404 / 403. Imports only the domain vocabulary — never polars,
sqlite3, or fastapi.

Model: three roles, most-permissive-wins, NO deny. A user's level on a project
(and therefore on every card in it, since cards inherit their project) is the
MAX of whatever applies, with one structural rule: **broad sources are
suppressed on private projects.**
"""
from __future__ import annotations

from agentoon.planner.domain.values import (
    Level,
    Principal,
    ProjectAccess,
    REQUIRED,
    ROLE_TO_LEVEL,
)


class AuthzError(Exception):
    """Base for authorization failures."""


class NotVisible(AuthzError):
    """Resource is outside the principal's visible set -> API returns 404."""


class Forbidden(AuthzError):
    """Principal can VIEW but the action needs a higher level -> API returns 403."""


def effective_level(p: Principal, proj: ProjectAccess | None, *, cache: dict | None = None) -> Level:
    """Resolve a principal's effective level on a project.

    FAIL CLOSED: a null / unresolvable project is NONE for everyone (no
    DEFAULT_PROJECT fallback). The per-request ``cache`` is read-only memo keyed
    by (user_id, project_id); mutations must re-resolve fresh, never via cache.
    """
    if proj is None:
        return Level.NONE

    key = (p.user_id, proj.project_id)
    if cache is not None and key in cache:
        return cache[key]

    best = Level.NONE

    # source 1 — owning-team role baseline. ADMIN is a governance role, NEVER clamped.
    role = p.team_roles.get(proj.owning_team_id)
    if role == "admin":
        best = Level.ADMIN
    elif role is not None:
        best = max(best, min(ROLE_TO_LEVEL[role], ROLE_TO_LEVEL[proj.default_member_role]))

    # source 2 — explicit USER grant (the "added to project => EDIT" rule, plus
    # per-user VIEW shares). Valid even on private: an explicit grant is a door.
    ug = proj.user_grant_levels.get(p.user_id)
    if ug is not None:
        best = max(best, ug)

    # source 3 — TEAM grants. A team VIEW share is a door valid even on private;
    # a team EDIT grant is broad edit-scope and is suppressed on private.
    for t in p.team_ids:
        tg = proj.team_grant_levels.get(t)
        if tg is None:
            continue
        if tg <= Level.VIEW:
            best = max(best, Level.VIEW)
        elif not proj.private:
            best = max(best, tg)

    # broad sources — SUPPRESSED on private projects (this is the carve-out that
    # makes "mark private" actually lock a project down).
    if not proj.private:
        if proj.company_edit:
            best = max(best, Level.EDIT)
        if proj.company_visible and best < Level.VIEW:
            best = Level.VIEW

    best = Level(best)
    if cache is not None:
        cache[key] = best
    return best


def card_level(p: Principal, project_id: str | None, *, cache: dict | None, fetch_project) -> Level:
    """Cards inherit their project. ONE place resolves card -> project, then defers."""
    return effective_level(p, fetch_project(project_id) if project_id else None, cache=cache)


def require(p: Principal, action: str, proj: ProjectAccess | None, *, cache: dict | None = None) -> Level:
    """Authorize an action; raise NotVisible (404) / Forbidden (403) as appropriate."""
    lvl = effective_level(p, proj, cache=cache)
    if lvl < Level.VIEW:
        raise NotVisible()
    if lvl < REQUIRED[action]:
        raise Forbidden()
    return lvl


def visible(p: Principal, proj: ProjectAccess | None, *, cache: dict | None = None) -> bool:
    """Visibility is DERIVED, not a separate computation that could drift."""
    return effective_level(p, proj, cache=cache) >= Level.VIEW
