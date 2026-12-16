"""Planner item parquet store — one row per project/task in the agentoon.planner.

Single source of truth for project/task state. Each row has structured
fields (status, effort, impact, score, ETAs, parent linkage) PLUS a free-form
`notes` field for design content / sub-task lists / blockers. The
`memory/planner/PLANNER.md` scoreboard is a generated artifact, not a data
store.

Single-partition (`bucket=all`) layout — the store is small (<500 items
expected over project lifetime). PK is `(id,)`.

Score derivation: `score = impact * (6 - effort)` (1-25). Higher = more
attractive next-up. The `priority` column is an optional manual override
(P0/P1/P2/P3); when null, the scoreboard sorts by score desc.

Writes always go through `PlannerItem.upsert_items(...)` which stamps
`last_updated_est` and recomputes `score` + `status_code`. Reads use the
named domain methods (`scan_all`, `read_open`, `read_by_status`, etc.) —
never raw scan from outside.
"""
from __future__ import annotations

from datetime import date as _date
from pathlib import Path
from typing import ClassVar, NotRequired, TypedDict

import polars as pl

from agentoon.planner._parquet_store import Field, ParquetStore, TypedFrame, _Writer
from agentoon.planner._compat import PARQUET_DB_DIR
from agentoon.planner._compat import get_current_est


STATUS_BACKLOG = "backlog"
STATUS_DESIGN = "design"
STATUS_IN_PROGRESS = "in_progress"
STATUS_BLOCKED = "blocked"
STATUS_DONE = "done"
STATUS_DEPRECATED = "deprecated"
STATUS_ABANDONED = "abandoned"
STATUS_ICEBOX = "icebox"

STATUS_CODE_BY_NAME: dict[str, int] = {
    STATUS_BACKLOG: 1,
    STATUS_DESIGN: 2,
    STATUS_IN_PROGRESS: 3,
    STATUS_BLOCKED: 4,
    STATUS_DONE: 5,
    STATUS_DEPRECATED: 6,
    STATUS_ABANDONED: 7,
    STATUS_ICEBOX: 8,
}

OPEN_STATUSES: tuple[str, ...] = (STATUS_BACKLOG, STATUS_DESIGN, STATUS_IN_PROGRESS, STATUS_BLOCKED)

PARTITION_VALUE_ALL = "all"


PlannerItemRow = TypedDict("PlannerItemRow", {
    "id":               str,
    "title":            NotRequired[str | None],
    "status":           NotRequired[str | None],
    "status_code":      NotRequired[int | None],
    "priority":         NotRequired[str | None],
    "effort":           NotRequired[int | None],
    "effort_done":      NotRequired[int | None],
    "impact":           NotRequired[int | None],
    "priority_level":   NotRequired[int | None],
    "score":            NotRequired[int | None],
    "eta_date":         NotRequired[_date | None],
    "started_date":     NotRequired[_date | None],
    "done_date":        NotRequired[_date | None],
    "progress_pct":     NotRequired[int | None],
    "parent_id":        NotRequired[str | None],
    "sprint":           NotRequired[int | None],
    "blocked_by":       NotRequired[str | None],
    "blocked_note":     NotRequired[str | None],
    "depends_on":       NotRequired[str | None],
    "tags":             NotRequired[str | None],
    "sources":          NotRequired[str | None],
    "summary":          NotRequired[str | None],
    "notes":            NotRequired[str | None],
    "created_est":      NotRequired[str | None],
    "last_updated_est": NotRequired[str | None],
})


class PlannerItemFrame(TypedFrame):
    pass


class PlannerItem(ParquetStore):
    PARQUET_ROOT = Path(PARQUET_DB_DIR) / "planner_item"
    PARTITION_KEY = "bucket"
    FIELDS = (
        Field("id",               pl.Utf8,  nullable=False),
        Field("title",            pl.Utf8),
        Field("status",           pl.Utf8),
        Field("status_code",      pl.Int8),
        Field("priority",         pl.Utf8),
        Field("effort",           pl.Int16),
        Field("effort_done",      pl.Int16),
        Field("impact",           pl.Int8),
        Field("priority_level",   pl.Int8),
        Field("score",            pl.Int8),
        Field("eta_date",         pl.Date),
        Field("started_date",     pl.Date),
        Field("done_date",        pl.Date),
        Field("progress_pct",     pl.Int8),
        Field("parent_id",        pl.Utf8),
        Field("sprint",           pl.Int16),
        Field("blocked_by",       pl.Utf8),
        Field("blocked_note",     pl.Utf8),
        Field("depends_on",       pl.Utf8),
        Field("tags",             pl.Utf8),
        Field("sources",          pl.Utf8),
        Field("summary",          pl.Utf8),
        Field("notes",            pl.Utf8),
        Field("created_est",      pl.Utf8),
        Field("last_updated_est", pl.Utf8),
    )
    PK_COLUMNS = ("id",)
    SORT_COLUMNS = ("score", "id")
    Row: ClassVar[type] = PlannerItemRow
    Frame: ClassVar[type[TypedFrame]] = PlannerItemFrame

    @classmethod
    def writer(cls) -> "_Writer[PlannerItemRow]":
        return _Writer(cls)

    @classmethod
    def _partition_chunks(cls, df: pl.DataFrame):
        yield PARTITION_VALUE_ALL, df

    @classmethod
    def scan_all(cls) -> pl.LazyFrame:
        return cls._scan_partition_sources(partition_values=[PARTITION_VALUE_ALL])

    @classmethod
    def upsert_items(cls, rows: list[PlannerItemRow]) -> int:
        if not rows:
            return 0
        from agentoon.planner.history_store import PlannerItemHistory
        now_est_iso = get_current_est().strftime("%Y-%m-%dT%H:%M:%S")
        version_est = get_current_est().strftime("%Y-%m-%dT%H:%M:%S.%f")
        stamped: list[PlannerItemRow] = []
        for raw in rows:
            stamped.append(cls._stamp_derived_fields(raw, now_est_iso))
        with cls.writer() as w:
            w.replace_rows_to_partition(PARTITION_VALUE_ALL, stamped)
        snapshots = [{**{k: v for k, v in dict(s).items()
                         if k not in ("status_code", "last_updated_est", "created_est")},
                      "version_est": version_est} for s in stamped]
        PlannerItemHistory.append_snapshots(snapshots)  # type: ignore[arg-type]
        return len(stamped)

    @classmethod
    def _stamp_derived_fields(cls, row: PlannerItemRow, now_est_iso: str) -> PlannerItemRow:
        out: dict = dict(row)
        status_name: str | None = out.get("status")
        if status_name:
            out["status_code"] = STATUS_CODE_BY_NAME.get(status_name)
        raw_impact, raw_effort = out.get("impact"), out.get("effort")
        impact: int | None = int(raw_impact) if isinstance(raw_impact, (int, float)) else None
        effort: int | None = int(raw_effort) if isinstance(raw_effort, (int, float)) else None
        if impact is not None and effort is not None and 1 <= impact <= 5 and effort >= 1:
            effort_clamped_for_score = min(effort, 5)
            out["score"] = impact * (6 - effort_clamped_for_score)
        if not out.get("created_est"):
            out["created_est"] = now_est_iso
        out["last_updated_est"] = now_est_iso
        return out  # type: ignore[return-value]

    @classmethod
    def read_all(cls) -> pl.DataFrame:
        return cls.scan_all().sort(["status_code", "score", "id"], descending=[False, True, False]).collect()

    @classmethod
    def read_open(cls) -> pl.DataFrame:
        return (cls.scan_all()
                .filter(pl.col("status").is_in(list(OPEN_STATUSES)))
                .sort(["score", "status_code", "id"], descending=[True, False, False])
                .collect())

    @classmethod
    def read_top_priority_queue(cls, limit: int = 20) -> pl.DataFrame:
        return (cls.scan_all()
                .filter(pl.col("status").is_in([STATUS_BACKLOG, STATUS_DESIGN, STATUS_IN_PROGRESS]))
                .sort(["score", "status_code", "id"], descending=[True, False, False])
                .limit(limit)
                .collect())

    @classmethod
    def read_blocked(cls) -> pl.DataFrame:
        return (cls.scan_all().filter(pl.col("status") == STATUS_BLOCKED)
                .sort(["score", "id"], descending=[True, False]).collect())

    @classmethod
    def read_by_status(cls, status: str) -> pl.DataFrame:
        return cls.scan_all().filter(pl.col("status") == status).sort("id").collect()

    @classmethod
    def read_by_parent(cls, parent_id: str) -> pl.DataFrame:
        return cls.scan_all().filter(pl.col("parent_id") == parent_id).sort("id").collect()

    @classmethod
    def read_by_tag(cls, tag: str) -> pl.DataFrame:
        return (cls.scan_all()
                .filter(pl.col("tags").str.contains(tag, literal=True))
                .sort(["score", "id"], descending=[True, False]).collect())

    @classmethod
    def status_counts(cls) -> dict[str, int]:
        df = cls.scan_all().group_by("status").agg(pl.len().alias("n")).collect()
        return {r["status"]: int(r["n"]) for r in df.iter_rows(named=True) if r["status"]}

    @classmethod
    def get_item(cls, item_id: str) -> dict | None:
        df = cls.scan_all().filter(pl.col("id") == item_id).limit(1).collect()
        if df.is_empty():
            return None
        return df.row(0, named=True)
