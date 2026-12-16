"""Domain value objects for the multi-user permission model.

Pure: imports nothing from polars / sqlite3 / fastapi. This is the vocabulary
the single authorization function (``agentoon.planner.services.authz``) speaks.

The product's three roles map directly onto an ordered level lattice; "comment"
is a VIEW-level capability, not its own level (see ``REQUIRED``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Literal


class Level(IntEnum):
    """Ordered access lattice. Compare by rank; resolution is ``max`` over sources."""
    NONE = 0
    VIEW = 1
    EDIT = 2
    ADMIN = 3


# team role -> baseline level on the team's projects
ROLE_TO_LEVEL: dict[str, Level] = {
    "viewer": Level.VIEW,
    "editor": Level.EDIT,
    "admin": Level.ADMIN,
}

ROLES: tuple[str, ...] = ("admin", "editor", "viewer")


class Visibility(str, Enum):
    """Who gets the *default* (non-explicit) access to a project."""
    COMPANY = "company"   # any logged-in user gets VIEW+comment
    TEAM = "team"         # only owning-team members + explicit grantees
    PRIVATE = "private"   # only explicitly added members/teams; broad sources suppressed


# action -> minimum level required. "comment" deliberately needs only VIEW.
REQUIRED: dict[str, Level] = {
    "view": Level.VIEW,
    "comment": Level.VIEW,
    "edit": Level.EDIT,
    "create": Level.EDIT,
    "delete": Level.EDIT,     # delete is a soft status flip; still EDIT-class
    "share": Level.ADMIN,
    "manage": Level.ADMIN,
}


@dataclass(frozen=True)
class ResourceRef:
    type: Literal["project", "card"]
    id: str


@dataclass(frozen=True)
class SubjectRef:
    type: Literal["user", "team"]
    id: str


@dataclass(frozen=True)
class Principal:
    """Built per-request from the session + LIVE membership. NEVER from the body.

    ``team_roles`` contains only ACTIVE memberships, so a removed member's role
    simply isn't here and resolution falls through to NONE for team-scoped work.
    """
    user_id: str
    team_roles: dict[str, str] = field(default_factory=dict)   # {team_id: 'admin'|'editor'|'viewer'}
    active_team_id: str | None = None
    active_project_id: str | None = None

    @property
    def team_ids(self) -> frozenset[str]:
        return frozenset(self.team_roles)


@dataclass(frozen=True)
class ProjectAccess:
    """Everything the resolver needs about one project, fetched once per project.

    ``user_grant_levels`` / ``team_grant_levels`` are the resolved best level a
    given user-subject / team-subject grant confers (raw grant rows collapsed to
    a max per subject). "Add person to project" is a user grant at EDIT; "share
    read with team B" is a team grant at VIEW; "team-wide edit" is ``company_edit``.
    """
    project_id: str
    owning_team_id: str
    private: bool
    company_edit: bool
    company_visible: bool
    default_member_role: str                       # 'editor' | 'viewer'
    user_grant_levels: dict[str, Level] = field(default_factory=dict)
    team_grant_levels: dict[str, Level] = field(default_factory=dict)
