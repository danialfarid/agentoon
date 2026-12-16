"""Table-driven tests for the single resolver + the cross-user leak corners that
regressed out of earlier design drafts. Pure (no I/O) — uses ProjectAccess and
Principal directly.
"""
from __future__ import annotations

from agentoon.planner.domain.values import Level, Principal, ProjectAccess
from agentoon.planner.services.authz import Forbidden, NotVisible, effective_level, require


def _proj(**kw) -> ProjectAccess:
    base = dict(project_id="p1", owning_team_id="t1", private=False, company_edit=False,
                company_visible=False, default_member_role="editor",
                user_grant_levels={}, team_grant_levels={})
    base.update(kw)
    return ProjectAccess(**base)


def _user(uid="u1", roles=None) -> Principal:
    return Principal(user_id=uid, team_roles=roles or {})


# ---- baselines ----
def test_owning_team_admin_unclamped():
    assert effective_level(_user(roles={"t1": "admin"}), _proj(default_member_role="viewer")) is Level.ADMIN

def test_owning_team_editor_gets_edit():
    assert effective_level(_user(roles={"t1": "editor"}), _proj()) is Level.EDIT

def test_owning_team_viewer_gets_view():
    assert effective_level(_user(roles={"t1": "viewer"}), _proj()) is Level.VIEW

def test_default_member_role_clamps_editor_to_view():
    # team editor, but project says added people are viewers -> VIEW
    assert effective_level(_user(roles={"t1": "editor"}), _proj(default_member_role="viewer")) is Level.VIEW

# ---- visibility distinctions (the team!=company fix) ----
def test_company_visibility_grants_view_to_any_user():
    assert effective_level(_user("outsider"), _proj(company_visible=True)) is Level.VIEW

def test_team_visibility_is_not_company():
    # outsider, no membership, no grant, team-visibility -> NONE (404)
    assert effective_level(_user("outsider"), _proj(company_visible=False)) is Level.NONE

def test_private_non_member_gets_none():
    assert effective_level(_user("outsider"), _proj(private=True)) is Level.NONE

# ---- grants ----
def test_project_membership_user_grant_gives_edit_even_private():
    p = _proj(private=True, user_grant_levels={"u1": Level.EDIT})
    assert effective_level(_user("u1"), p) is Level.EDIT

def test_user_view_grant_valid_even_private():
    p = _proj(private=True, user_grant_levels={"u1": Level.VIEW})
    assert effective_level(_user("u1"), p) is Level.VIEW

def test_team_view_grant_valid_even_private():
    p = _proj(private=True, team_grant_levels={"t2": Level.VIEW})
    assert effective_level(_user("u1", roles={"t2": "viewer"}), p) is Level.VIEW

def test_team_edit_grant_suppressed_on_private():
    p = _proj(private=True, team_grant_levels={"t2": Level.EDIT})
    # team EDIT scope does not apply on private; u1 has no other door -> NONE
    assert effective_level(_user("u1", roles={"t2": "editor"}), p) is Level.NONE

def test_company_edit_gives_edit_non_private():
    assert effective_level(_user("outsider"), _proj(company_edit=True, company_visible=True)) is Level.EDIT

def test_company_edit_suppressed_on_private():
    # (DB also forbids private+company_edit; resolver suppresses defensively)
    p = _proj(private=True, company_edit=True)
    assert effective_level(_user("outsider"), p) is Level.NONE

# ---- max-wins ----
def test_max_wins_viewer_plus_user_edit_grant():
    p = _proj(default_member_role="viewer", user_grant_levels={"u1": Level.EDIT})
    assert effective_level(_user("u1", roles={"t1": "viewer"}), p) is Level.EDIT

# ---- fail closed ----
def test_null_project_is_none_for_everyone():
    assert effective_level(_user("u1", roles={"t1": "admin"}), None) is Level.NONE

# ---- require() error contract ----
def test_require_not_visible_raises_404_class():
    try:
        require(_user("outsider"), "view", _proj())  # team-visibility, no access
        assert False, "expected NotVisible"
    except NotVisible:
        pass

def test_require_forbidden_when_below_action():
    try:
        require(_user("u1", roles={"t1": "viewer"}), "edit", _proj())
        assert False, "expected Forbidden"
    except Forbidden:
        pass

def test_require_comment_only_needs_view():
    # a viewer can comment
    assert require(_user("u1", roles={"t1": "viewer"}), "comment", _proj()) is Level.VIEW

def test_require_ok_returns_level():
    assert require(_user("u1", roles={"t1": "editor"}), "edit", _proj()) is Level.EDIT

# ---- cache soundness ----
def test_cache_keyed_by_user_and_project():
    cache: dict = {}
    p = _proj(company_visible=True)
    a = effective_level(_user("u1", roles={"t1": "editor"}), p, cache=cache)
    b = effective_level(_user("outsider"), p, cache=cache)
    assert a is Level.EDIT and b is Level.VIEW
    assert (("u1", "p1") in cache) and (("outsider", "p1") in cache)
