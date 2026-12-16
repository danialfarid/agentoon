"""Phase-2 tenancy backfill: seeds the default tenant, anchors cards, and the
resolver then behaves correctly on the default (company-visible) project."""
from __future__ import annotations

from agentoon.planner.db import sqlite as db
from agentoon.planner.repos.sqlite_cards import SqliteCardRepo
from agentoon.planner.repos.sqlite_repos import SqliteMembershipRepo, SqliteProjectRepo, SqliteUserRepo
from agentoon.planner.services.access import load_project_access
from agentoon.planner.services.authz import effective_level
from agentoon.planner.services.bootstrap import DEFAULT_PROJECT, backfill_default_tenant
from agentoon.planner.domain.values import Level
from agentoon.planner.wiring import build_principal


def _fresh_with_cards(n=3):
    conn = db.connect(":memory:")
    db.init_db(conn)
    repo = SqliteCardRepo(conn)
    for i in range(n):
        repo.insert_raw({"id": f"c{i}", "title": f"C{i}", "status": "backlog"})
    return conn


def test_backfill_seeds_tenant_and_anchors_cards():
    conn = _fresh_with_cards(3)
    res = backfill_default_tenant(conn, email="dan@acme.com")
    assert res["project_stamped"] == 3
    # default tenant exists
    assert SqliteProjectRepo(conn).get(DEFAULT_PROJECT) is not None
    assert SqliteMembershipRepo(conn).team_role_of("default", res["admin"]) == "admin"
    # every card anchored
    assert conn.execute("SELECT COUNT(*) FROM cards WHERE project_id IS NULL").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM cards WHERE project_id='default'").fetchone()[0] == 3
    assert SqliteUserRepo(conn).get_by_email("dan@acme.com") is not None


def test_backfill_idempotent():
    conn = _fresh_with_cards(2)
    backfill_default_tenant(conn, email="dan@acme.com")
    again = backfill_default_tenant(conn, email="dan@acme.com")    # no crash, no dup
    assert again["project_stamped"] == 0                            # nothing left to stamp
    assert conn.execute("SELECT COUNT(*) FROM teams WHERE team_id='default'").fetchone()[0] == 1


def test_resolver_after_backfill():
    conn = _fresh_with_cards(1)
    res = backfill_default_tenant(conn, email="dan@acme.com")
    acc = load_project_access(SqliteProjectRepo(conn), _grant_repo(conn), "default")
    # admin sees ADMIN
    members = SqliteMembershipRepo(conn)
    assert effective_level(build_principal(members, res["admin"]), acc) is Level.ADMIN
    # an outsider gets VIEW on the company-visible default project
    assert effective_level(build_principal(members, "stranger"), acc) is Level.VIEW


def _grant_repo(conn):
    from agentoon.planner.repos.sqlite_repos import SqliteGrantRepo
    return SqliteGrantRepo(conn)
