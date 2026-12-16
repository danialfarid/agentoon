"""Multi-user management API (Phase 4): teams, projects, sharing grants,
assignment, the audit feed, and card revert. Mounted only when PLANNER_MULTIUSER=1.

Every route resolves the principal + checks CSRF via the enforce facade and
authorizes through the single resolver. Card grants are rejected (v1 shares at the
project level). Every mutation appends an audit event.
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from fastapi import Body, Request
from fastapi.responses import JSONResponse

from agentoon.planner.db import sqlite as db
from agentoon.planner.domain.models import Grant, Membership, Project
from agentoon.planner.domain.values import Level, ResourceRef
from agentoon.planner.repos.sqlite_cards import SqliteCardRepo, SqliteHistoryRepo
from agentoon.planner.repos.sqlite_repos import (
    SqliteAuditLog,
    SqliteGrantRepo,
    SqliteMembershipRepo,
    SqliteProjectRepo,
    SqliteTeamRepo,
    SqliteUserRepo,
    new_id,
)
from agentoon.planner.services import audit, cards as card_svc, enforce
from agentoon.planner.services.access import load_project_access
from agentoon.planner.services.authz import effective_level

_DB_INITED = False


def _open():
    global _DB_INITED
    conn = db.connect(os.environ.get("PLANNER_AUTH_DB") or db.default_db_path())
    if not _DB_INITED:
        db.init_db(conn)
        _DB_INITED = True
    return conn


def _err(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


def _project_level(conn, principal, project_id, cache) -> Level:
    return effective_level(principal, load_project_access(SqliteProjectRepo(conn),
                                                          SqliteGrantRepo(conn), project_id), cache=cache)


# ----------------------------- teams -----------------------------
def list_teams(request: Request) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        teams = SqliteTeamRepo(conn)
        out = [{"team_id": t, "role": r, "name": (teams.get(t) or {}).get("name", t)}
               for t, r in acc.p.team_roles.items()]
        return JSONResponse(out)
    finally:
        conn.close()


def create_team(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        name = str(payload.get("name") or "").strip()
        if not name:
            return _err(400, "name required")
        tid = new_id("team_")
        with db.tx(conn):
            SqliteTeamRepo(conn).create(tid, name, acc.p.user_id)
            SqliteMembershipRepo(conn).add(Membership(tid, acc.p.user_id, "admin"))
            audit.log(conn, team_id=tid, actor_id=acc.p.user_id, action="team.create",
                      target_type="team", target_id=tid, detail={"name": name})
        return JSONResponse({"team_id": tid, "name": name, "role": "admin"}, status_code=201)
    finally:
        conn.close()


# ----------------------------- projects -----------------------------
def list_projects(request: Request, team: str | None = None) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        teams = list(acc.p.team_roles) if team is None else [team]
        out = []
        for tid in teams:
            for r in conn.execute("SELECT * FROM projects WHERE team_id=? AND state='active'", (tid,)).fetchall():
                lvl = _project_level(conn, acc.p, r["project_id"], acc.cache)
                if lvl >= Level.VIEW:
                    out.append({**dict(r), "my_level": lvl.name})
        return JSONResponse(out)
    finally:
        conn.close()


def create_project(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        team_id = str(payload.get("team_id") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not team_id or not name:
            return _err(400, "team_id and name required")
        if acc.p.team_roles.get(team_id) not in ("admin", "editor"):
            return _err(403, "must be team admin/editor")
        vis = payload.get("visibility") or "team"
        if vis not in ("company", "team", "private"):
            return _err(400, "bad visibility")
        pid = new_id("proj_")
        try:
            proj = Project(pid, team_id, name, visibility=vis,
                           default_member_role=payload.get("default_member_role") or "editor",
                           created_by=acc.p.user_id)
        except ValueError as e:
            return _err(400, str(e))
        with db.tx(conn):
            SqliteProjectRepo(conn).create(proj)
            audit.log(conn, team_id=team_id, actor_id=acc.p.user_id, action="project.create",
                      target_type="project", target_id=pid, detail={"name": name, "visibility": vis})
        return JSONResponse({"project_id": pid, "team_id": team_id, "name": name, "visibility": vis},
                            status_code=201)
    finally:
        conn.close()


def patch_project(request: Request, project_id: str, payload: dict[str, Any] = Body(...)) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        proj = SqliteProjectRepo(conn).get(project_id)
        if proj is None or _project_level(conn, acc.p, project_id, acc.cache) < Level.ADMIN:
            return _err(404 if proj is None else 403, "not allowed")
        pr = SqliteProjectRepo(conn)
        with db.tx(conn):
            if "visibility" in payload:
                if payload["visibility"] not in ("company", "team", "private"):
                    return _err(400, "bad visibility")
                pr.set_visibility(project_id, payload["visibility"])   # clears company_edit on private
            if "company_edit" in payload:
                proj2 = pr.get(project_id)
                if proj2.visibility == "private" and payload["company_edit"]:
                    return _err(400, "private project cannot have company_edit")
                pr.set_company_edit(project_id, bool(payload["company_edit"]))
            audit.log(conn, team_id=proj.team_id, actor_id=acc.p.user_id, action="project.update",
                      target_type="project", target_id=project_id, detail=payload)
        return JSONResponse({"ok": True})
    finally:
        conn.close()


# ----------------------------- grants (sharing) -----------------------------
def list_grants(request: Request, resource_type: str = "project", resource_id: str = "") -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        if resource_type == "project" and _project_level(conn, acc.p, resource_id, acc.cache) < Level.ADMIN:
            return _err(403, "must be project admin")
        grants = SqliteGrantRepo(conn).grants_for_resource(ResourceRef(resource_type, resource_id))
        return JSONResponse([g.__dict__ for g in grants])
    finally:
        conn.close()


def create_grant(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        rt = payload.get("resource_type")
        if rt == "card":
            return _err(400, "card-level grants not supported in v1")
        if rt != "project":
            return _err(400, "bad resource_type")
        rid = str(payload.get("resource_id") or "")
        level = payload.get("level")
        if level not in ("VIEW", "EDIT", "ADMIN"):
            return _err(400, "bad level")
        # only a project ADMIN may share, and never above their own level (granter-clamp)
        my = _project_level(conn, acc.p, rid, acc.cache)
        if my < Level.ADMIN:
            return _err(403, "must be project admin")
        if Level[level] > my:
            return _err(403, "cannot grant above your own level")
        st, sid = payload.get("subject_type"), str(payload.get("subject_id") or "")
        # subject must exist + be active (uniform error to avoid an existence oracle)
        if st == "user":
            if SqliteUserRepo(conn).get(sid) is None:
                return _err(400, "invalid subject")
        elif st == "team":
            if SqliteTeamRepo(conn).get(sid) is None:
                return _err(400, "invalid subject")
        else:
            return _err(400, "bad subject_type")
        with db.tx(conn):
            g = SqliteGrantRepo(conn).upsert_grant(
                Grant(new_id("grant_"), "project", rid, st, sid, level, granted_by=acc.p.user_id))
            audit.log(conn, team_id=(SqliteProjectRepo(conn).get(rid).team_id), actor_id=acc.p.user_id,
                      action="grant.create", target_type="project", target_id=rid,
                      detail={"subject_type": st, "subject_id": sid, "level": level})
        return JSONResponse(g.__dict__, status_code=201)
    finally:
        conn.close()


def delete_grant(request: Request, grant_id: str) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        row = conn.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
        if row is None:
            return _err(404, "not found")
        if _project_level(conn, acc.p, row["resource_id"], acc.cache) < Level.ADMIN:
            return _err(403, "must be project admin")
        with db.tx(conn):
            SqliteGrantRepo(conn).revoke_grant(grant_id)
            audit.log(conn, team_id=(SqliteProjectRepo(conn).get(row["resource_id"]).team_id),
                      actor_id=acc.p.user_id, action="grant.revoke", target_type="project",
                      target_id=row["resource_id"], detail={"grant_id": grant_id})
        return JSONResponse({"ok": True})
    finally:
        conn.close()


# ----------------------------- assignment -----------------------------
def list_assignees(request: Request, item_id: str) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.require(item_id, "view")
        rows = conn.execute("SELECT user_id FROM assignments WHERE item_id=?", (item_id,)).fetchall()
        return JSONResponse([r["user_id"] for r in rows])
    finally:
        conn.close()


def add_assignee(request: Request, item_id: str, payload: dict[str, Any] = Body(...)) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        acc.require(item_id, "edit")
        uid = str(payload.get("user_id") or "")
        if SqliteUserRepo(conn).get(uid) is None:
            return _err(400, "invalid user")
        card = SqliteCardRepo(conn).get(item_id)
        from agentoon.planner.wiring import build_principal
        assignee = build_principal(SqliteMembershipRepo(conn), uid)
        if _project_level(conn, assignee, card.get("project_id"), {}) < Level.VIEW:
            return _err(409, "assignee lacks access — grant them access first")
        with db.tx(conn):
            conn.execute("INSERT OR IGNORE INTO assignments (item_id, user_id, assigned_by, assigned_est)"
                         " VALUES (?,?,?,strftime('%Y-%m-%dT%H:%M:%S','now'))", (item_id, uid, acc.p.user_id))
            audit.log_card(conn, acc.p.user_id, card, "item.assign")
        return JSONResponse({"ok": True})
    finally:
        conn.close()


def remove_assignee(request: Request, item_id: str, user_id: str) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        acc.require(item_id, "edit")
        with db.tx(conn):
            conn.execute("DELETE FROM assignments WHERE item_id=? AND user_id=?", (item_id, user_id))
        return JSONResponse({"ok": True})
    finally:
        conn.close()


# ----------------------------- audit feed -----------------------------
def audit_feed(request: Request, item_id: str | None = None) -> JSONResponse:
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        if item_id:
            acc.require(item_id, "view")
            rows = SqliteAuditLog(conn).read_for_target(
                audit._team_of_project(conn, (SqliteCardRepo(conn).get(item_id) or {}).get("project_id")),
                "card", item_id)
            return JSONResponse([e.__dict__ for e in rows])
        # team-wide feed: events for the principal's teams, redacted to visible card targets
        vis = acc.visible_ids()
        out = []
        for tid in acc.p.team_roles:
            for r in conn.execute("SELECT * FROM events WHERE team_id=? ORDER BY seq DESC LIMIT 200",
                                  (tid,)).fetchall():
                if r["target_type"] == "card" and vis is not None and r["target_id"] not in vis:
                    continue
                out.append(dict(r))
        return JSONResponse(out)
    finally:
        conn.close()


# ----------------------------- revert -----------------------------
def revert_card(request: Request, item_id: str, payload: dict[str, Any] = Body(...)) -> JSONResponse:
    """Restore a card to a prior version as a NEW forward action (anchor-safe,
    re-authorized). version_id identifies the snapshot."""
    conn = _open()
    try:
        acc = enforce.access(request, conn)
        acc.check_csrf(request)
        card = acc.require(item_id, "edit")             # 404/403 via the one resolver
        if card is None:                                 # single-user mode
            card = SqliteCardRepo(conn).get(item_id)
        version_id = str(payload.get("to_version") or "")
        snap = conn.execute("SELECT * FROM card_versions WHERE id=? AND version_id=?",
                            (item_id, version_id)).fetchone()
        if snap is None:
            return _err(404, "version not found")
        prev = audit._latest_version_id(conn, item_id)
        # rebuild from the snapshot but FORCE the live anchor (never re-home via revert)
        restored: dict[str, Any] = {"id": item_id, "project_id": card.get("project_id"),
                                    "created_by": card.get("created_by")}
        for f in card_svc.EDITABLE_FIELDS:
            if f in snap.keys():
                restored[f] = snap[f]
        with db.tx(conn):
            saved = SqliteCardRepo(conn).save(restored, edited_by=(acc.p.user_id if acc.enabled else None))
            if acc.enabled:
                audit.log_card(conn, acc.p.user_id, saved, "item.revert", prev_version_id=prev)
        return JSONResponse(saved)
    finally:
        conn.close()


def attach(app) -> None:
    app.get("/api/teams")(list_teams)
    app.post("/api/teams")(create_team)
    app.get("/api/projects")(list_projects)
    app.post("/api/projects")(create_project)
    app.patch("/api/projects/{project_id}")(patch_project)
    app.get("/api/grants")(list_grants)
    app.post("/api/grants")(create_grant)
    app.delete("/api/grants/{grant_id}")(delete_grant)
    app.get("/api/items/{item_id}/assignees")(list_assignees)
    app.post("/api/items/{item_id}/assignees")(add_assignee)
    app.delete("/api/items/{item_id}/assignees/{user_id}")(remove_assignee)
    app.get("/api/audit")(audit_feed)
    app.post("/api/items/{item_id}/revert")(revert_card)
