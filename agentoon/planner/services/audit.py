"""Audit logging helpers — append an immutable event for every mutation. Card
events point at the card's latest version snapshot; non-card events carry their
before/after inline.
"""
from __future__ import annotations

from typing import Any

from agentoon.planner.repos.sqlite_repos import SqliteAuditLog


def _team_of_project(conn, project_id: str | None) -> str:
    if not project_id:
        return "default"
    r = conn.execute("SELECT team_id FROM projects WHERE project_id=?", (project_id,)).fetchone()
    return r["team_id"] if r else "default"


def _latest_version_id(conn, card_id: str) -> str | None:
    r = conn.execute("SELECT version_id FROM card_versions WHERE id=? ORDER BY vseq DESC LIMIT 1",
                     (card_id,)).fetchone()
    return r["version_id"] if r else None


def log_card(conn, actor_id: str, card: dict[str, Any], action: str, *,
             prev_version_id: str | None = None, reverts_event_id: str | None = None) -> None:
    SqliteAuditLog(conn).append(
        team_id=_team_of_project(conn, card.get("project_id")),
        actor_id=actor_id, action_type=action, target_type="card", target_id=card["id"],
        target_version_id=_latest_version_id(conn, card["id"]), prev_version_id=prev_version_id,
        reverts_event_id=reverts_event_id, summary=card.get("title"))


def log(conn, *, team_id: str, actor_id: str, action: str, target_type: str, target_id: str,
        detail: Any = None, justification: str | None = None) -> None:
    SqliteAuditLog(conn).append(
        team_id=team_id, actor_id=actor_id, action_type=action, target_type=target_type,
        target_id=target_id, detail=detail, justification=justification)
