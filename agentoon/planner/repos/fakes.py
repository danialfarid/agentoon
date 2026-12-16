"""In-memory fakes for the repos the authorization/leak tests exercise. Dict and
list backed, zero I/O — proof that the interfaces are swappable. If a fake is
hard to write, the interface is over-specified.
"""
from __future__ import annotations

from typing import Sequence

from agentoon.planner.domain.models import Grant, Membership, Project
from agentoon.planner.domain.values import ResourceRef, SubjectRef


class FakeProjectRepo:
    def __init__(self) -> None:
        self._p: dict[str, Project] = {}

    def get(self, project_id: str) -> Project | None:
        return self._p.get(project_id)

    def create(self, p: Project) -> Project:
        self._p[p.project_id] = p
        return p

    def set_visibility(self, project_id: str, visibility: str) -> None:
        p = self._p[project_id]
        company_edit = False if visibility == "private" else p.company_edit
        self._p[project_id] = Project(
            project_id=p.project_id, team_id=p.team_id, name=p.name, visibility=visibility,
            default_member_role=p.default_member_role, company_edit=company_edit, state=p.state,
            created_by=p.created_by, created_est=p.created_est)


class FakeGrantRepo:
    def __init__(self) -> None:
        self._g: dict[str, Grant] = {}
        self._seq = 0

    def _key(self, g: Grant) -> str:
        return f"{g.resource_type}|{g.resource_id}|{g.subject_type}|{g.subject_id}"

    def grants_for_resource(self, r: ResourceRef) -> list[Grant]:
        return [g for g in self._g.values()
                if g.resource_type == r.type and g.resource_id == r.id and g.state == "active"]

    def grants_for_subject(self, subjects: Sequence[SubjectRef]) -> list[Grant]:
        want = {(s.type, s.id) for s in subjects}
        return [g for g in self._g.values()
                if (g.subject_type, g.subject_id) in want and g.state == "active"]

    def upsert_grant(self, g: Grant) -> Grant:
        self._seq += 1
        gid = g.grant_id or f"grant_{self._seq}"
        # fold onto the UNIQUE(resource, subject) key like the real repo
        for existing in list(self._g.values()):
            if (existing.resource_type == g.resource_type and existing.resource_id == g.resource_id
                    and existing.subject_type == g.subject_type and existing.subject_id == g.subject_id):
                gid = existing.grant_id
        ng = Grant(grant_id=gid, resource_type=g.resource_type, resource_id=g.resource_id,
                   subject_type=g.subject_type, subject_id=g.subject_id, level=g.level,
                   state="active", granted_by=g.granted_by, granted_est=g.granted_est)
        self._g[gid] = ng
        return ng

    def revoke_grant(self, grant_id: str) -> None:
        g = self._g.get(grant_id)
        if g:
            self._g[grant_id] = Grant(**{**g.__dict__, "state": "revoked"})

    def revoke_user_grants(self, user_id: str, *, team_id: str, project_ids: set[str] | None = None) -> list[str]:
        ids = []
        for gid, g in list(self._g.items()):
            if (g.subject_type == "user" and g.subject_id == user_id and g.state == "active"
                    and g.resource_type == "project"
                    and (project_ids is None or g.resource_id in project_ids)):
                self._g[gid] = Grant(**{**g.__dict__, "state": "revoked"})
                ids.append(gid)
        return ids

    def set_grant_state_cas(self, grant_id: str, new_state: str, expected_state: str) -> bool:
        g = self._g.get(grant_id)
        if not g or g.state != expected_state:
            return False
        self._g[grant_id] = Grant(**{**g.__dict__, "state": new_state})
        return True


class FakeMembershipRepo:
    def __init__(self) -> None:
        self._m: dict[tuple[str, str], Membership] = {}

    def add(self, m: Membership) -> None:
        self._m[(m.team_id, m.user_id)] = m

    def memberships_of(self, user_id: str) -> dict[str, str]:
        return {t: m.role for (t, u), m in self._m.items() if u == user_id and m.state == "active"}

    def members_of(self, team_id: str) -> list[Membership]:
        return [m for (t, u), m in self._m.items() if t == team_id and m.state == "active"]

    def team_role_of(self, team_id: str, user_id: str) -> str | None:
        m = self._m.get((team_id, user_id))
        return m.role if m and m.state == "active" else None

    def set_role(self, team_id: str, user_id: str, role: str) -> None:
        m = self._m[(team_id, user_id)]
        self._m[(team_id, user_id)] = Membership(**{**m.__dict__, "role": role})

    def remove(self, team_id: str, user_id: str) -> None:
        m = self._m.get((team_id, user_id))
        if m:
            self._m[(team_id, user_id)] = Membership(**{**m.__dict__, "state": "removed"})
