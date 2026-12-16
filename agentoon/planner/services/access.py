"""Assemble a ``ProjectAccess`` (the resolver's input) from the project row + its
grants. Collapses raw grant rows to the best level per subject. This is the one
seam between the persistence layer and the framework-free resolver.
"""
from __future__ import annotations

from agentoon.planner.domain.values import Level, ProjectAccess, ResourceRef


def load_project_access(project_repo, grant_repo, project_id: str | None) -> ProjectAccess | None:
    if not project_id:
        return None
    proj = project_repo.get(project_id)
    if proj is None:
        return None
    grants = grant_repo.grants_for_resource(ResourceRef("project", project_id))
    user_levels: dict[str, Level] = {}
    team_levels: dict[str, Level] = {}
    for g in grants:
        if g.state != "active":
            continue
        lvl = Level[g.level]
        bucket = user_levels if g.subject_type == "user" else team_levels
        prev = bucket.get(g.subject_id, Level.NONE)
        if lvl > prev:
            bucket[g.subject_id] = lvl
    return ProjectAccess(
        project_id=proj.project_id,
        owning_team_id=proj.team_id,
        private=(proj.visibility == "private"),
        company_edit=bool(proj.company_edit),
        company_visible=(proj.visibility == "company"),
        default_member_role=proj.default_member_role,
        user_grant_levels=user_levels,
        team_grant_levels=team_levels,
    )
