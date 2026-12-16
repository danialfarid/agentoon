"""Pure card metadata + derived-field stamping (status_code, score, timestamps).

Lifted from the Parquet store's _stamp_derived_fields so it is backend-agnostic.
No polars/sqlite here.
"""
from __future__ import annotations

from typing import Any

STATUS_CODE_BY_NAME: dict[str, int] = {
    "backlog": 1, "design": 2, "in_progress": 3, "blocked": 4,
    "done": 5, "deprecated": 6, "abandoned": 7, "icebox": 8,
}

# persisted card columns (match db/schema.sql `cards`)
CARD_FIELDS: tuple[str, ...] = (
    "id", "project_id", "created_by", "title", "status", "status_code", "priority",
    "effort", "effort_done", "impact", "priority_level", "score", "eta_date",
    "started_date", "done_date", "progress_pct", "parent_id", "sprint", "blocked_by",
    "blocked_note", "depends_on", "tags", "sources", "summary", "notes",
    "created_est", "last_updated_est",
)

# snapshot columns kept in card_versions (no status_code/score churn fields excluded
# to match the original history store, which dropped status_code/created/last_updated)
VERSION_FIELDS: tuple[str, ...] = (
    "title", "status", "priority", "effort", "effort_done", "impact", "priority_level",
    "score", "eta_date", "started_date", "done_date", "progress_pct", "parent_id",
    "sprint", "blocked_by", "blocked_note", "depends_on", "tags", "sources", "summary", "notes",
)


def stamp_derived(row: dict[str, Any], now_iso: str) -> dict[str, Any]:
    """Set status_code, score, created_est (if absent) and last_updated_est."""
    out = dict(row)
    status_name = out.get("status")
    if status_name:
        out["status_code"] = STATUS_CODE_BY_NAME.get(status_name)
    raw_impact, raw_effort = out.get("impact"), out.get("effort")
    impact = int(raw_impact) if isinstance(raw_impact, (int, float)) else None
    effort = int(raw_effort) if isinstance(raw_effort, (int, float)) else None
    if impact is not None and effort is not None and 1 <= impact <= 5 and effort >= 1:
        out["score"] = impact * (6 - min(effort, 5))
    if not out.get("created_est"):
        out["created_est"] = now_iso
    out["last_updated_est"] = now_iso
    return out
