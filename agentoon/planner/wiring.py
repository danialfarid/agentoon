"""Composition root — the ONLY module that picks concrete repository
implementations. Swapping SQLite -> Postgres later means adding pg_* repos and
one branch here; nothing above this line changes.
"""
from __future__ import annotations

from dataclasses import dataclass

from agentoon.planner.db import sqlite as db
from agentoon.planner.domain.values import Principal
from agentoon.planner.repos.sqlite_repos import (
    SqliteAuditLog,
    SqliteGrantRepo,
    SqliteMembershipRepo,
    SqliteProjectRepo,
    SqliteSessionRepo,
    SqliteTeamRepo,
    SqliteUserRepo,
)


@dataclass
class Repos:
    conn: object
    users: object
    sessions: object
    teams: object
    members: object
    projects: object
    grants: object
    audit: object


def build_repos(db_path=None, *, init: bool = True) -> Repos:
    conn = db.connect(db_path)
    if init:
        db.init_db(conn)
    return Repos(
        conn=conn,
        users=SqliteUserRepo(conn),
        sessions=SqliteSessionRepo(conn),
        teams=SqliteTeamRepo(conn),
        members=SqliteMembershipRepo(conn),
        projects=SqliteProjectRepo(conn),
        grants=SqliteGrantRepo(conn),
        audit=SqliteAuditLog(conn),
    )


def build_principal(membership_repo, user_id: str, *, active_team_id: str | None = None,
                    active_project_id: str | None = None) -> Principal:
    """Build a Principal from LIVE membership — never from request body."""
    return Principal(
        user_id=user_id,
        team_roles=membership_repo.memberships_of(user_id),
        active_team_id=active_team_id,
        active_project_id=active_project_id,
    )
