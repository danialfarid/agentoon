"""Default-tenant bootstrap / Phase-2 tenancy backfill helpers.

Shared by the register endpoint (claim flow) and the backfill CLI. These
functions do NOT open their own transaction — the caller owns the tx boundary.
"""
from __future__ import annotations

import re
import uuid

from agentoon.planner.domain.models import Membership, Project
from agentoon.planner.repos.sqlite_repos import (
    SqliteMembershipRepo,
    SqliteProjectRepo,
    SqliteTeamRepo,
    SqliteUserRepo,
)
from agentoon.planner.services import auth as auth_svc

DEFAULT_TEAM = "default"
DEFAULT_PROJECT = "default"


def slugify(email: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", email.split("@")[0].lower()).strip("-") or "user"


def ensure_admin_user(conn, email: str, password: str | None = None) -> str:
    """Create the admin user, or claim an existing passwordless one by setting
    its password. Returns the user_id."""
    users = SqliteUserRepo(conn)
    u = users.get_by_email(email)
    if u:
        if password and not u.password_hash:
            conn.execute("UPDATE users SET password_hash=? WHERE user_id=?",
                         (auth_svc.hash_password(password), u.user_id))
        return u.user_id
    uid = slugify(email)
    if users.get(uid):
        uid = f"{uid}-{uuid.uuid4().hex[:6]}"
    users.create(uid, email, None, auth_svc.hash_password(password) if password else None)
    return uid


def ensure_default_tenant(conn, admin_user_id: str) -> None:
    """Idempotently ensure the default team + project + admin membership exist."""
    teams = SqliteTeamRepo(conn)
    projects = SqliteProjectRepo(conn)
    members = SqliteMembershipRepo(conn)
    if not teams.get(DEFAULT_TEAM):
        teams.create(DEFAULT_TEAM, "Default", admin_user_id)
    if not projects.get(DEFAULT_PROJECT):
        projects.create(Project(DEFAULT_PROJECT, DEFAULT_TEAM, "Default",
                                visibility="company", created_by=admin_user_id))
    members.add(Membership(DEFAULT_TEAM, admin_user_id, "admin"))   # upsert


def stamp_cards_default(conn, admin_user_id: str) -> tuple[int, int]:
    """Anchor existing cards to the default project + owner (Phase-2 backfill)."""
    p = conn.execute("UPDATE cards SET project_id=? WHERE project_id IS NULL", (DEFAULT_PROJECT,))
    c = conn.execute("UPDATE cards SET created_by=? WHERE created_by IS NULL", (admin_user_id,))
    return p.rowcount, c.rowcount


def backfill_default_tenant(conn, *, email: str, password: str | None = None) -> dict:
    from agentoon.planner.db import sqlite as db
    with db.tx(conn):
        uid = ensure_admin_user(conn, email, password)
        ensure_default_tenant(conn, uid)
        proj_n, owner_n = stamp_cards_default(conn, uid)
    return {"admin": uid, "project_stamped": proj_n, "created_by_stamped": owner_n}
