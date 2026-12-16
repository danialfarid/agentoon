"""Append-only version history for planner items.

One row per (id, version_est) — a full snapshot of the item row at the moment
of each `PlannerItem.upsert_items` call. The UI diffs consecutive snapshots to
render an edit history. Never deduped beyond the (id, version_est) PK, never
deleted.
"""
from __future__ import annotations

from datetime import date as _date
from pathlib import Path
from typing import ClassVar, NotRequired, TypedDict

import polars as pl

from agentoon.planner._parquet_store import Field, ParquetStore, TypedFrame, _Writer
from agentoon.planner._compat import PARQUET_DB_DIR


HISTORY_PARTITION_VALUE_ALL = "all"


PlannerItemHistoryRow = TypedDict("PlannerItemHistoryRow", {
    "id":               str,
    "version_est":      str,
    "title":            NotRequired[str | None],
    "status":           NotRequired[str | None],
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
})


class PlannerItemHistoryFrame(TypedFrame):
    pass


class PlannerItemHistory(ParquetStore):
    PARQUET_ROOT = Path(PARQUET_DB_DIR) / "planner_item_history"
    PARTITION_KEY = "bucket"
    FIELDS = (
        Field("id",           pl.Utf8, nullable=False),
        Field("version_est",  pl.Utf8, nullable=False),
        Field("title",        pl.Utf8),
        Field("status",       pl.Utf8),
        Field("priority",     pl.Utf8),
        Field("effort",       pl.Int16),
        Field("effort_done",  pl.Int16),
        Field("impact",       pl.Int8),
        Field("priority_level", pl.Int8),
        Field("score",        pl.Int8),
        Field("eta_date",     pl.Date),
        Field("started_date", pl.Date),
        Field("done_date",    pl.Date),
        Field("progress_pct", pl.Int8),
        Field("parent_id",    pl.Utf8),
        Field("sprint",       pl.Int16),
        Field("blocked_by",   pl.Utf8),
        Field("blocked_note", pl.Utf8),
        Field("depends_on",   pl.Utf8),
        Field("tags",         pl.Utf8),
        Field("sources",      pl.Utf8),
        Field("summary",      pl.Utf8),
        Field("notes",        pl.Utf8),
    )
    PK_COLUMNS = ("id", "version_est")
    SORT_COLUMNS = ("id", "version_est")
    Row: ClassVar[type] = PlannerItemHistoryRow
    Frame: ClassVar[type[TypedFrame]] = PlannerItemHistoryFrame

    @classmethod
    def writer(cls) -> "_Writer[PlannerItemHistoryRow]":
        return _Writer(cls)

    @classmethod
    def _partition_chunks(cls, df: pl.DataFrame):
        yield HISTORY_PARTITION_VALUE_ALL, df

    @classmethod
    def scan_all(cls) -> pl.LazyFrame:
        return cls._scan_partition_sources(partition_values=[HISTORY_PARTITION_VALUE_ALL])

    @classmethod
    def append_snapshots(cls, rows: list[PlannerItemHistoryRow]) -> int:
        if not rows:
            return 0
        with cls.writer() as w:
            w.replace_rows_to_partition(HISTORY_PARTITION_VALUE_ALL, rows)
        return len(rows)

    @classmethod
    def read_versions_for_item(cls, item_id: str) -> pl.DataFrame:
        return (cls.scan_all().filter(pl.col("id") == item_id)
                .sort("version_est").collect())
