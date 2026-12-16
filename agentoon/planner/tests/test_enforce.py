"""Phase 3 enforcement + cross-user leak harness. Drives the Access facade
directly (no HTTP) plus one session-gate check."""
from __future__ import annotations

import os


from agentoon.planner.db import sqlite as db
from agentoon.planner.domain.models import Membership, Project
from agentoon.planner.domain.values import Level, Principal
from agentoon.planner.repos.sqlite_cards import SqliteCardRepo
from agentoon.planner.repos.sqlite_repos import (
    SqliteMembershipRepo,
    SqliteProjectRepo,
    SqliteTeamRepo,
    SqliteUserRepo,
)
from agentoon.planner.services import enforce
from agentoon.planner.services.enforce import AccessError


def _world():
    conn = db.connect(":memory:")
    db.init_db(conn)
    u = SqliteUserRepo(conn)
    u.create("dan", "dan@x.com", "Dan", None)
    u.create("eve", "eve@x.com", "Eve", None)
    t = SqliteTeamRepo(conn)
    t.create("t1", "T1", "dan")
    t.create("t2", "T2", "eve")
    m = SqliteMembershipRepo(conn)
    m.add(Membership("t1", "dan", "admin"))
    m.add(Membership("t2", "eve", "admin"))
    p = SqliteProjectRepo(conn)
    p.create(Project("p1", "t1", "P1", visibility="team", created_by="dan"))
    p.create(Project("p2", "t2", "P2", visibility="team", created_by="eve"))
    p.create(Project("pub", "t1", "Pub", visibility="company", created_by="dan"))
    c = SqliteCardRepo(conn)
    c.insert_raw({"id": "c1", "project_id": "p1", "title": "C1", "status": "backlog",
                  "impact": 3, "effort": 2, "depends_on": "c2"})   # cross-tenant dep
    c.insert_raw({"id": "c2", "project_id": "p2", "title": "C2", "status": "backlog", "impact": 4, "effort": 1})
    c.insert_raw({"id": "c3", "project_id": "pub", "title": "C3", "status": "backlog", "impact": 2, "effort": 2})
    return conn


def _acc(conn, uid, roles, **ctx):
    return enforce.Access(conn, Principal(user_id=uid, team_roles=roles, **ctx))


def test_list_only_shows_visible_cards():
    conn = _world()
    dan = _acc(conn, "dan", {"t1": "admin"})
    ids = {r["id"] for r in dan.list_rows([])}
    assert ids == {"c1", "c3"}            # p1 (admin) + pub (company); NOT c2 (t2)
    eve = _acc(conn, "eve", {"t2": "admin"})
    assert {r["id"] for r in eve.list_rows([])} == {"c2", "c3"}


def test_cross_tenant_dependency_is_redacted():
    conn = _world()
    dan = _acc(conn, "dan", {"t1": "admin"})
    c1 = next(r for r in dan.list_rows([]) if r["id"] == "c1")
    assert c1["depends_on_ids"] == []     # c2 hidden from dan
    assert c1.get("hidden_deps") == 1
    assert c1["depends_on"] is None       # raw field scrubbed too


def test_list_annotates_permissions():
    conn = _world()
    dan = _acc(conn, "dan", {"t1": "admin"})
    c1 = next(r for r in dan.list_rows([]) if r["id"] == "c1")
    assert c1["my_level"] == "ADMIN" and c1["can_edit"] and c1["can_admin"]
    # a viewer-by-company on pub can see but not edit
    out = _acc(conn, "stranger", {})
    c3 = next(r for r in out.list_rows([]) if r["id"] == "c3")
    assert c3["my_level"] == "VIEW" and not c3["can_edit"]


def test_require_404_for_invisible_403_for_underpermitted():
    conn = _world()
    dan = _acc(conn, "dan", {"t1": "admin"})
    try:
        dan.require("c2", "view")                  # invisible -> 404
        assert False
    except AccessError as e:
        assert e.status == 404
    # company viewer on pub can view but not edit -> 403
    out = _acc(conn, "stranger", {})
    try:
        out.require("c3", "edit")
        assert False
    except AccessError as e:
        assert e.status == 403
    assert out.require("c3", "view")["id"] == "c3"  # view ok


def test_create_stamps_project_from_ctx_and_requires_edit():
    conn = _world()
    dan = _acc(conn, "dan", {"t1": "admin"}, active_project_id="p1")
    with db.tx(conn):
        made = dan.upsert({"title": "new", "status": "backlog", "id": "ATTACKER-CHOSEN"})
    assert made["project_id"] == "p1" and made["created_by"] == "dan"
    assert made["id"] != "ATTACKER-CHOSEN" and made["id"].startswith("p1:")   # server-minted
    # eve cannot create in p1 (not a member; team-visibility) -> 403
    eve = _acc(conn, "eve", {"t2": "admin"}, active_project_id="p1")
    try:
        with db.tx(conn):
            eve.upsert({"title": "x"})
        assert False
    except AccessError as e:
        assert e.status == 403


def test_update_authorizes_against_existing_project():
    conn = _world()
    eve = _acc(conn, "eve", {"t2": "admin"})
    try:
        with db.tx(conn):
            eve.upsert({"id": "c1", "title": "hijack"})    # c1 is in t1's p1
        assert False
    except AccessError as e:
        assert e.status == 404                          # not even visible


def test_disabled_access_is_passthrough():
    conn = _world()
    acc = enforce.Access(conn, None)                          # single-user mode
    assert {r["id"] for r in acc.list_rows([])} == {"c1", "c2", "c3"}   # all, unfiltered
    assert acc.require("c2", "view") is None                  # no-op
    c1 = next(r for r in acc.list_rows([]) if r["id"] == "c1")
    assert "can_edit" not in c1                               # no annotations in single-user


def test_session_gate_401_when_multiuser_on():
    conn = _world()

    class FakeReq:
        cookies: dict = {}
        headers: dict = {}

    os.environ["PLANNER_MULTIUSER"] = "1"
    try:
        try:
            enforce.access(FakeReq(), conn)                   # no session cookie
            assert False
        except AccessError as e:
            assert e.status == 401
    finally:
        os.environ.pop("PLANNER_MULTIUSER", None)
