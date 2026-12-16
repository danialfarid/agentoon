"""Integration tests against real SQLite repos: the resolver fed by
load_project_access, offboarding revocation, the append-only audit log + per-team
monotonic seq, grant compare-and-set, and the private/company_edit DB invariant.
"""
from __future__ import annotations

import sqlite3

from agentoon.planner.db import sqlite as db
from agentoon.planner.domain.models import Grant, Membership, Project
from agentoon.planner.repos.sqlite_repos import (
    SqliteAuditLog,
    SqliteGrantRepo,
    SqliteMembershipRepo,
    SqliteProjectRepo,
    SqliteTeamRepo,
    SqliteUserRepo,
)
from agentoon.planner.services.access import load_project_access
from agentoon.planner.services.authz import effective_level
from agentoon.planner.wiring import build_principal
from agentoon.planner.domain.values import Level


def _fresh():
    conn = db.connect(":memory:")
    db.init_db(conn)
    return conn


def _seed_company(conn):
    users = SqliteUserRepo(conn)
    teams = SqliteTeamRepo(conn)
    members = SqliteMembershipRepo(conn)
    projects = SqliteProjectRepo(conn)
    users.create("dan", "dan@acme.com", "Dan", None)
    users.create("eve", "eve@acme.com", "Eve", None)
    teams.create("t1", "Core", "dan")
    members.add(Membership("t1", "dan", "admin"))
    projects.create(Project("p1", "t1", "Roadmap", visibility="team", created_by="dan"))
    return users, teams, members, projects


def test_loader_plus_resolver_team_admin_is_admin():
    conn = _fresh()
    _, _, members, projects = _seed_company(conn)
    grants = SqliteGrantRepo(conn)
    acc = load_project_access(projects, grants, "p1")
    p = build_principal(members, "dan", active_project_id="p1")
    assert effective_level(p, acc) is Level.ADMIN


def test_added_member_gets_edit_and_outsider_none_on_team_project():
    conn = _fresh()
    users, _, members, projects = _seed_company(conn)
    grants = SqliteGrantRepo(conn)
    # add eve to the project => user grant at EDIT
    grants.upsert_grant(Grant("", "project", "p1", "user", "eve", "EDIT", granted_by="dan"))
    acc = load_project_access(projects, grants, "p1")
    assert effective_level(build_principal(members, "eve"), acc) is Level.EDIT
    # frank is on no team and has no grant -> NONE on a team-visibility project
    users.create("frank", "frank@acme.com", "Frank", None)
    assert effective_level(build_principal(members, "frank"), acc) is Level.NONE


def test_member_removal_revokes_grants_and_access():
    conn = _fresh()
    users, _, members, projects = _seed_company(conn)
    grants = SqliteGrantRepo(conn)
    users.create("gail", "gail@acme.com", "Gail", None)
    members.add(Membership("t1", "gail", "viewer"))
    grants.upsert_grant(Grant("", "project", "p1", "user", "gail", "EDIT", granted_by="dan"))
    acc = load_project_access(projects, grants, "p1")
    assert effective_level(build_principal(members, "gail"), acc) is Level.EDIT
    # offboard gail: remove membership + cascade-revoke her grants
    members.remove("t1", "gail")
    revoked = grants.revoke_user_grants("gail", team_id="t1")
    assert len(revoked) == 1
    acc2 = load_project_access(projects, grants, "p1")
    assert effective_level(build_principal(members, "gail"), acc2) is Level.NONE


def test_company_then_private_drops_broad_access():
    conn = _fresh()
    users, _, members, projects = _seed_company(conn)
    grants = SqliteGrantRepo(conn)
    projects.create(Project("p2", "t1", "Open", visibility="company", company_edit=True, created_by="dan"))
    users.create("out", "out@acme.com", "Out", None)
    acc = load_project_access(projects, grants, "p2")
    assert effective_level(build_principal(members, "out"), acc) is Level.EDIT   # company_edit
    # privatize -> clears company_edit, suppresses broad sources
    projects.set_visibility("p2", "private")
    acc2 = load_project_access(projects, grants, "p2")
    assert effective_level(build_principal(members, "out"), acc2) is Level.NONE
    # an explicitly added user still has EDIT on the now-private project
    grants.upsert_grant(Grant("", "project", "p2", "user", "out", "EDIT", granted_by="dan"))
    acc3 = load_project_access(projects, grants, "p2")
    assert effective_level(build_principal(members, "out"), acc3) is Level.EDIT


def test_private_company_edit_db_invariant_rejected():
    conn = _fresh()
    SqliteUserRepo(conn).create("dan", "dan@acme.com", "Dan", None)
    SqliteTeamRepo(conn).create("t1", "Core", "dan")
    projects = SqliteProjectRepo(conn)
    raised = False
    try:
        # bypass the domain guard by writing directly: the DB CHECK must reject it
        conn.execute("INSERT INTO projects(project_id,team_id,name,visibility,default_member_role,"
                     "company_edit,state,created_by,created_est) VALUES"
                     "('px','t1','x','private','editor',1,'active','dan','now')")
        raised = False
    except sqlite3.IntegrityError:
        raised = True
    assert raised, "DB CHECK must forbid private + company_edit"


def test_audit_append_only_and_monotonic_seq():
    conn = _fresh()
    SqliteUserRepo(conn).create("dan", "dan@acme.com", "Dan", None)
    SqliteTeamRepo(conn).create("t1", "Core", "dan")
    SqliteTeamRepo(conn).create("t2", "Other", "dan")
    audit = SqliteAuditLog(conn)
    e1 = audit.append(team_id="t1", actor_id="dan", action_type="grant.create",
                      target_type="project", target_id="p1", summary="shared")
    e2 = audit.append(team_id="t1", actor_id="dan", action_type="grant.revoke",
                      target_type="project", target_id="p1")
    e3 = audit.append(team_id="t2", actor_id="dan", action_type="member.add",
                      target_type="team_member", target_id="eve")
    assert (e1.seq, e2.seq, e3.seq) == (1, 2, 1)   # per-team gap-free
    # append-only contract: no destructive verbs on the audit log
    assert not hasattr(audit, "delete") and not hasattr(audit, "update")
    rows = audit.read_for_target("t1", "project", "p1")
    assert [r.seq for r in rows] == [1, 2]


def test_grant_compare_and_set():
    conn = _fresh()
    SqliteUserRepo(conn).create("dan", "dan@acme.com", "Dan", None)
    SqliteTeamRepo(conn).create("t1", "Core", "dan")
    SqliteProjectRepo(conn).create(Project("p1", "t1", "R", created_by="dan"))
    grants = SqliteGrantRepo(conn)
    g = grants.upsert_grant(Grant("", "project", "p1", "user", "dan", "EDIT", granted_by="dan"))
    grants.revoke_grant(g.grant_id)
    # CAS un-revoke succeeds only when current state matches expectation
    assert grants.set_grant_state_cas(g.grant_id, "active", "revoked") is True
    assert grants.set_grant_state_cas(g.grant_id, "revoked", "revoked") is False  # state already changed
