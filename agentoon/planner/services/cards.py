"""Card upsert service — partial-merge + field coercion, ported from the original
server.upsert_item. Dates are stored as ISO strings (SQLite has no date type).
"""
from __future__ import annotations

from datetime import date as _date
from typing import Any

from agentoon.planner.domain.cards import STATUS_CODE_BY_NAME

EDITABLE_FIELDS = ("title", "status", "priority", "priority_level", "effort", "effort_done", "impact",
                   "eta_date", "started_date", "done_date", "progress_pct", "parent_id", "sprint",
                   "blocked_by", "blocked_note", "depends_on", "tags", "sources", "summary", "notes")
DATE_FIELDS = ("eta_date", "started_date", "done_date")
INT_FIELDS = ("effort", "effort_done", "impact", "priority_level", "progress_pct", "sprint")
# fields that are re-derived on save and must not be carried over from the existing row
_VOLATILE = ("status_code", "score", "last_updated_est")


class CardValidationError(ValueError):
    pass


def coerce_field(field: str, value: Any) -> Any:
    if value in ("", None):
        return None
    if field in DATE_FIELDS:
        return _date.fromisoformat(str(value)).isoformat()   # normalize, store as ISO text
    if field in INT_FIELDS:
        return int(value)
    return str(value)


def upsert_card(card_repo, payload: dict[str, Any], *, edited_by: str | None = None) -> dict:
    item_id = str(payload.get("id") or "").strip()
    if not item_id:
        raise CardValidationError("id is required")
    status = payload.get("status")
    if status is not None and status not in STATUS_CODE_BY_NAME:
        raise CardValidationError(f"unknown status: {status}")
    existing = card_repo.get(item_id) or {}
    merged: dict[str, Any] = {k: v for k, v in existing.items() if k not in _VOLATILE}
    merged["id"] = item_id
    for field in EDITABLE_FIELDS:
        if field in payload:
            merged[field] = coerce_field(field, payload[field])
    return card_repo.save(merged, edited_by=edited_by)
