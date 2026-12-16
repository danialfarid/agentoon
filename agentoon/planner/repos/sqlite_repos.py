"""SQLite-backed repositories — the ONLY place SQL for the auth/tenancy/audit
store lives. Each takes a live connection; writes happen inside an outer
``db.sqlite.tx(conn)`` block owned by the service/handler.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Sequence

from agentoon.planner._compat import get_current_est
from agentoon.planner.domain.models import (
    Event,
    Grant,
    Membership,
    Project,
    Session,
    User,
)
from agentoon.planner.domain.values import ResourceRef, SubjectRef


def _now() -> str:
    return get_current_est().strftime("%Y-%m-%dT%H:%M:%S.%f")


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex}"


# ----------------------------- users -----------------------------
class SqliteUserRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def _row(self, r) -> User:
        return User(user_id=r["user_id"], email=r["email"], display_name=r["display_name"],
                    password_hash=r["password_hash"], auth_provider=r["auth_provider"],
                    avatar_color=r["avatar_color"], is_active=bool(r["is_active"]),
                    created_est=r["created_est"])

    def get(self, user_id: str) -> User | None:
        r = self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        return self._row(r) if r else None

    def get_by_email(self, email: str) -> User | None:
        r = self.conn.execute("SELECT * FROM users WHERE lower(email)=lower(?)", (email,)).fetchone()
        return self._row(r) if r else None

    def create(self, user_id: str, email: str, display_name: str | None,
               password_hash: str | None, auth_provider: str = "local") -> User:
        u = User(user_id=user_id, email=email, display_name=display_name,
                 password_hash=password_hash, auth_provider=auth_provider, created_est=_now())
        self.conn.execute(
            "INSERT INTO users(user_id,email,display_name,password_hash,auth_provider,is_active,created_est)"
            " VALUES(?,?,?,?,?,1,?)",
            (u.user_id, u.email, u.display_name, u.password_hash, u.auth_provider, u.created_est))
        return u

    def set_active(self, user_id: str, active: bool) -> None:
        self.conn.execute("UPDATE users SET is_active=? WHERE user_id=?", (1 if active else 0, user_id))


# ----------------------------- sessions -----------------------------
class SqliteSessionRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def create(self, s: Session) -> Session:
        self.conn.execute(
            "INSERT INTO sessions(token_hash,user_id,csrf_token,created_est,idle_expires_est,"
            "absolute_expires_est,last_seen_est) VALUES(?,?,?,?,?,?,?)",
            (s.token_hash, s.user_id, s.csrf_token, s.created_est, s.idle_expires_est,
             s.absolute_expires_est, s.last_seen_est))
        return s

    def get(self, token_hash: str) -> Session | None:
        r = self.conn.execute("SELECT * FROM sessions WHERE token_hash=?", (token_hash,)).fetchone()
        if not r:
            return None
        return Session(token_hash=r["token_hash"], user_id=r["user_id"], csrf_token=r["csrf_token"],
                       created_est=r["created_est"], idle_expires_est=r["idle_expires_est"],
                       absolute_expires_est=r["absolute_expires_est"], last_seen_est=r["last_seen_est"])

    def touch(self, token_hash: str, idle_expires_est: str, last_seen_est: str) -> None:
        self.conn.execute("UPDATE sessions SET idle_expires_est=?, last_seen_est=? WHERE token_hash=?",
                          (idle_expires_est, last_seen_est, token_hash))

    def delete(self, token_hash: str) -> None:
        self.conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def delete_all_for_user(self, user_id: str) -> int:
        cur = self.conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return cur.rowcount


# ----------------------------- teams / membership -----------------------------
class SqliteTeamRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def create(self, team_id: str, name: str, created_by: str) -> None:
        self.conn.execute("INSERT INTO teams(team_id,name,created_by,created_est) VALUES(?,?,?,?)",
                          (team_id, name, created_by, _now()))

    def get(self, team_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM teams WHERE team_id=?", (team_id,)).fetchone()
        return dict(r) if r else None


class SqliteMembershipRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def memberships_of(self, user_id: str) -> dict[str, str]:
        rows = self.conn.execute(
            "SELECT team_id, role FROM team_members WHERE user_id=? AND state='active'", (user_id,)).fetchall()
        return {r["team_id"]: r["role"] for r in rows}

    def members_of(self, team_id: str) -> list[Membership]:
        rows = self.conn.execute(
            "SELECT * FROM team_members WHERE team_id=? AND state='active'", (team_id,)).fetchall()
        return [Membership(team_id=r["team_id"], user_id=r["user_id"], role=r["role"],
                           state=r["state"], added_est=r["added_est"]) for r in rows]

    def team_role_of(self, team_id: str, user_id: str) -> str | None:
        r = self.conn.execute(
            "SELECT role FROM team_members WHERE team_id=? AND user_id=? AND state='active'",
            (team_id, user_id)).fetchone()
        return r["role"] if r else None

    def add(self, m: Membership) -> None:
        self.conn.execute(
            "INSERT INTO team_members(team_id,user_id,role,state,added_est) VALUES(?,?,?,'active',?)"
            " ON CONFLICT(team_id,user_id) DO UPDATE SET role=excluded.role, state='active'",
            (m.team_id, m.user_id, m.role, m.added_est or _now()))

    def set_role(self, team_id: str, user_id: str, role: str) -> None:
        self.conn.execute("UPDATE team_members SET role=? WHERE team_id=? AND user_id=?",
                          (role, team_id, user_id))

    def remove(self, team_id: str, user_id: str) -> None:
        self.conn.execute("UPDATE team_members SET state='removed' WHERE team_id=? AND user_id=?",
                          (team_id, user_id))


# ----------------------------- projects -----------------------------
class SqliteProjectRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def _row(self, r) -> Project:
        return Project(project_id=r["project_id"], team_id=r["team_id"], name=r["name"],
                       visibility=r["visibility"], default_member_role=r["default_member_role"],
                       company_edit=bool(r["company_edit"]), state=r["state"],
                       created_by=r["created_by"], created_est=r["created_est"])

    def get(self, project_id: str) -> Project | None:
        r = self.conn.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
        return self._row(r) if r else None

    def create(self, p: Project) -> Project:
        self.conn.execute(
            "INSERT INTO projects(project_id,team_id,name,visibility,default_member_role,company_edit,"
            "state,created_by,created_est) VALUES(?,?,?,?,?,?,?,?,?)",
            (p.project_id, p.team_id, p.name, p.visibility, p.default_member_role,
             1 if p.company_edit else 0, p.state, p.created_by, p.created_est or _now()))
        return p

    def set_visibility(self, project_id: str, visibility: str) -> None:
        # privatizing transactionally clears company_edit (the DB CHECK is the backstop).
        if visibility == "private":
            self.conn.execute("UPDATE projects SET visibility='private', company_edit=0 WHERE project_id=?",
                              (project_id,))
        else:
            self.conn.execute("UPDATE projects SET visibility=? WHERE project_id=?", (visibility, project_id))

    def set_company_edit(self, project_id: str, on: bool) -> None:
        self.conn.execute("UPDATE projects SET company_edit=? WHERE project_id=?",
                          (1 if on else 0, project_id))


# ----------------------------- grants -----------------------------
class SqliteGrantRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def _row(self, r) -> Grant:
        return Grant(grant_id=r["grant_id"], resource_type=r["resource_type"], resource_id=r["resource_id"],
                     subject_type=r["subject_type"], subject_id=r["subject_id"], level=r["level"],
                     state=r["state"], granted_by=r["granted_by"], granted_est=r["granted_est"])

    def grants_for_resource(self, r: ResourceRef) -> list[Grant]:
        rows = self.conn.execute(
            "SELECT * FROM grants WHERE resource_type=? AND resource_id=? AND state='active'",
            (r.type, r.id)).fetchall()
        return [self._row(x) for x in rows]

    def grants_for_subject(self, subjects: Sequence[SubjectRef]) -> list[Grant]:
        out: list[Grant] = []
        for s in subjects:
            rows = self.conn.execute(
                "SELECT * FROM grants WHERE subject_type=? AND subject_id=? AND state='active'",
                (s.type, s.id)).fetchall()
            out.extend(self._row(x) for x in rows)
        return out

    def upsert_grant(self, g: Grant) -> Grant:
        gid = g.grant_id or new_id("grant_")
        self.conn.execute(
            "INSERT INTO grants(grant_id,resource_type,resource_id,subject_type,subject_id,level,"
            "state,granted_by,granted_est) VALUES(?,?,?,?,?,?,'active',?,?)"
            " ON CONFLICT(resource_type,resource_id,subject_type,subject_id)"
            " DO UPDATE SET level=excluded.level, state='active', granted_by=excluded.granted_by,"
            " granted_est=excluded.granted_est",
            (gid, g.resource_type, g.resource_id, g.subject_type, g.subject_id, g.level,
             g.granted_by, g.granted_est or _now()))
        r = self.conn.execute(
            "SELECT * FROM grants WHERE resource_type=? AND resource_id=? AND subject_type=? AND subject_id=?",
            (g.resource_type, g.resource_id, g.subject_type, g.subject_id)).fetchone()
        return self._row(r)

    def revoke_grant(self, grant_id: str) -> None:
        self.conn.execute("UPDATE grants SET state='revoked' WHERE grant_id=?", (grant_id,))

    def revoke_user_grants(self, user_id: str, *, team_id: str) -> list[str]:
        """Offboarding cascade: revoke a user's active grants on projects owned by team_id."""
        rows = self.conn.execute(
            "SELECT grant_id FROM grants WHERE subject_type='user' AND subject_id=? AND state='active'"
            " AND resource_type='project' AND resource_id IN"
            " (SELECT project_id FROM projects WHERE team_id=?)",
            (user_id, team_id)).fetchall()
        ids = [r["grant_id"] for r in rows]
        for gid in ids:
            self.conn.execute("UPDATE grants SET state='revoked' WHERE grant_id=?", (gid,))
        return ids

    def set_grant_state_cas(self, grant_id: str, new_state: str, expected_state: str) -> bool:
        """Compare-and-set for revert: only flip if state still equals the expected value."""
        cur = self.conn.execute("UPDATE grants SET state=? WHERE grant_id=? AND state=?",
                                (new_state, grant_id, expected_state))
        return cur.rowcount == 1


# ----------------------------- audit log (append-only) -----------------------------
class SqliteAuditLog:
    """Append-only. The ONLY write verb is append(); there is no update/delete
    method on this class by design (a test asserts the contract)."""

    def __init__(self, conn) -> None:
        self.conn = conn

    def _next_seq(self, team_id: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO audit_seq(team_id,next_seq) VALUES(?,1)"
            " ON CONFLICT(team_id) DO UPDATE SET next_seq=next_seq+1 RETURNING next_seq",
            (team_id,))
        return int(cur.fetchone()[0])

    def append(self, *, team_id: str, actor_id: str, action_type: str, target_type: str,
               target_id: str, status: str = "committed", target_version_id: str | None = None,
               prev_version_id: str | None = None, summary: str | None = None,
               detail: Any = None, justification: str | None = None,
               reverts_event_id: str | None = None, snapshot_hash: str | None = None) -> Event:
        seq = self._next_seq(team_id)
        event_id = new_id("evt_")
        created = _now()
        detail_json = json.dumps(detail) if detail is not None else None
        self.conn.execute(
            "INSERT INTO events(event_id,seq,team_id,actor_id,status,action_type,target_type,target_id,"
            "target_version_id,prev_version_id,summary,detail_json,justification,reverts_event_id,"
            "snapshot_hash,created_est,hash_schema_version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
            (event_id, seq, team_id, actor_id, status, action_type, target_type, target_id,
             target_version_id, prev_version_id, summary, detail_json, justification,
             reverts_event_id, snapshot_hash, created))
        return Event(event_id=event_id, seq=seq, team_id=team_id, actor_id=actor_id, status=status,
                     action_type=action_type, target_type=target_type, target_id=target_id,
                     target_version_id=target_version_id, prev_version_id=prev_version_id,
                     summary=summary, detail_json=detail_json, justification=justification,
                     reverts_event_id=reverts_event_id, snapshot_hash=snapshot_hash, created_est=created)

    def mark_committed(self, event_id: str, target_version_id: str) -> None:
        # write-ahead intent -> committed (the one allowed status transition; not a content edit).
        self.conn.execute("UPDATE events SET status='committed', target_version_id=? WHERE event_id=?",
                          (target_version_id, event_id))

    def read_for_target(self, team_id: str, target_type: str, target_id: str) -> list[Event]:
        rows = self.conn.execute(
            "SELECT * FROM events WHERE team_id=? AND target_type=? AND target_id=? ORDER BY seq",
            (team_id, target_type, target_id)).fetchall()
        return [self._event(r) for r in rows]

    def get(self, event_id: str) -> Event | None:
        r = self.conn.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        return self._event(r) if r else None

    def _event(self, r) -> Event:
        return Event(event_id=r["event_id"], seq=r["seq"], team_id=r["team_id"], actor_id=r["actor_id"],
                     status=r["status"], action_type=r["action_type"], target_type=r["target_type"],
                     target_id=r["target_id"], target_version_id=r["target_version_id"],
                     prev_version_id=r["prev_version_id"], summary=r["summary"],
                     detail_json=r["detail_json"], justification=r["justification"],
                     reverts_event_id=r["reverts_event_id"], snapshot_hash=r["snapshot_hash"],
                     created_est=r["created_est"])
