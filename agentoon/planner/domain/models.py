"""Domain entities (pure dataclasses, no persistence detail).

These are what repositories take and return. SQL/Polars never appears here.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class User:
    user_id: str
    email: str
    display_name: str | None = None
    password_hash: str | None = None        # None for SSO-only accounts
    auth_provider: str = "local"
    avatar_color: str | None = None
    is_active: bool = True
    created_est: str = ""


@dataclass(frozen=True)
class ExternalIdentity:
    provider: str            # 'google' | 'saml:<team>' | 'scim:<team>'
    external_id: str         # IdP subject — the stable join key, NEVER email
    user_id: str


@dataclass(frozen=True)
class Session:
    token_hash: str
    user_id: str
    csrf_token: str
    created_est: str
    idle_expires_est: str
    absolute_expires_est: str
    last_seen_est: str | None = None


@dataclass(frozen=True)
class Team:
    team_id: str
    name: str
    created_by: str
    created_est: str = ""


@dataclass(frozen=True)
class Membership:
    team_id: str
    user_id: str
    role: str                # 'admin' | 'editor' | 'viewer'
    state: str = "active"    # 'active' | 'removed'
    added_est: str = ""


@dataclass(frozen=True)
class Project:
    project_id: str
    team_id: str
    name: str
    visibility: str = "team"               # 'company' | 'team' | 'private'
    default_member_role: str = "editor"    # 'editor' | 'viewer'
    company_edit: bool = False             # team-wide EDIT scope; forbidden on private
    state: str = "active"                  # 'active' | 'archived'
    created_by: str = ""
    created_est: str = ""

    def __post_init__(self) -> None:
        # INVARIANT: a private project may carry no broad-edit flag. Enforced in
        # the domain AND by a DB CHECK constraint (defense in depth).
        if self.visibility == "private" and self.company_edit:
            raise ValueError("private project cannot have company_edit set")


@dataclass(frozen=True)
class Grant:
    grant_id: str
    resource_type: str       # 'project' | 'card'  (v1: 'card' rejected at the API)
    resource_id: str
    subject_type: str        # 'user' | 'team'
    subject_id: str
    level: str               # 'VIEW' | 'EDIT' | 'ADMIN'
    state: str = "active"    # 'active' | 'revoked'
    granted_by: str = ""
    granted_est: str = ""


@dataclass(frozen=True)
class Event:
    """One append-only audit record. Card content lives in PlannerItemHistory;
    this row points at it via prev/target version ids."""
    event_id: str
    seq: int
    team_id: str
    actor_id: str
    action_type: str
    target_type: str
    target_id: str
    status: str = "committed"               # 'pending' | 'committed' (write-ahead for card writes)
    target_version_id: str | None = None
    prev_version_id: str | None = None
    summary: str | None = None
    detail_json: str | None = None
    justification: str | None = None
    reverts_event_id: str | None = None
    snapshot_hash: str | None = None
    created_est: str = ""
