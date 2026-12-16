"""Daily tip cache — one row per calendar date (EST).

Holds the quirky tech / project-themed tip shown in the header banner. A
date's tip is generated once (by the LLM cron in `daily_tip.py`, or a static
fallback) and cached here so refreshing the page never re-rolls it. PK
`(tip_date,)`, single partition.
"""
from __future__ import annotations

from pathlib import Path
from typing import ClassVar, NotRequired, TypedDict

import polars as pl

from agentoon.planner._parquet_store import Field, ParquetStore, TypedFrame, _Writer
from agentoon.planner._compat import PARQUET_DB_DIR
from agentoon.planner._compat import get_current_est


TIP_PARTITION_VALUE_ALL = "all"


PlannerDailyTipRow = TypedDict("PlannerDailyTipRow", {
    "tip_date":    str,
    "tip":         str,
    "persona":     NotRequired[str | None],
    "source":      NotRequired[str | None],
    "created_est": NotRequired[str | None],
})


class PlannerDailyTipFrame(TypedFrame):
    pass


class PlannerDailyTip(ParquetStore):
    PARQUET_ROOT = Path(PARQUET_DB_DIR) / "planner_daily_tip"
    PARTITION_KEY = "bucket"
    FIELDS = (
        Field("tip_date",    pl.Utf8, nullable=False),
        Field("tip",         pl.Utf8, nullable=False),
        Field("persona",     pl.Utf8),
        Field("source",      pl.Utf8),
        Field("created_est", pl.Utf8),
    )
    PK_COLUMNS = ("tip_date",)
    SORT_COLUMNS = ("tip_date",)
    Row: ClassVar[type] = PlannerDailyTipRow
    Frame: ClassVar[type[TypedFrame]] = PlannerDailyTipFrame

    @classmethod
    def writer(cls) -> "_Writer[PlannerDailyTipRow]":
        return _Writer(cls)

    @classmethod
    def _partition_chunks(cls, df: pl.DataFrame):
        yield TIP_PARTITION_VALUE_ALL, df

    @classmethod
    def scan_all(cls) -> pl.LazyFrame:
        return cls._scan_partition_sources(partition_values=[TIP_PARTITION_VALUE_ALL])

    @classmethod
    def get_for_date(cls, tip_date: str) -> dict | None:
        df = cls.scan_all().filter(pl.col("tip_date") == tip_date).limit(1).collect()
        if df.is_empty():
            return None
        return df.row(0, named=True)

    @classmethod
    def put(cls, tip_date: str, tip: str, persona: str, source: str) -> PlannerDailyTipRow:
        row: PlannerDailyTipRow = {
            "tip_date": tip_date, "tip": tip, "persona": persona, "source": source,
            "created_est": get_current_est().strftime("%Y-%m-%dT%H:%M:%S"),
        }
        with cls.writer() as w:
            w.replace_rows_to_partition(TIP_PARTITION_VALUE_ALL, [row])
        return row
