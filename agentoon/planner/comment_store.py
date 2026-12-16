"""Comments on planner items — append-only, one row per comment.

PK (item_id, comment_est). Never edited or deleted; the UI renders them
newest-last like a discussion thread under the item detail.
"""
from __future__ import annotations

from pathlib import Path
from typing import ClassVar, TypedDict

import polars as pl

from agentoon.planner._parquet_store import Field, ParquetStore, TypedFrame, _Writer
from agentoon.planner._compat import PARQUET_DB_DIR
from agentoon.planner._compat import get_current_est


COMMENT_PARTITION_VALUE_ALL = "all"


PlannerCommentRow = TypedDict("PlannerCommentRow", {
    "item_id":     str,
    "comment_est": str,
    "body":        str,
})


class PlannerCommentFrame(TypedFrame):
    pass


class PlannerComment(ParquetStore):
    PARQUET_ROOT = Path(PARQUET_DB_DIR) / "planner_comment"
    PARTITION_KEY = "bucket"
    FIELDS = (
        Field("item_id",     pl.Utf8, nullable=False),
        Field("comment_est", pl.Utf8, nullable=False),
        Field("body",        pl.Utf8, nullable=False),
    )
    PK_COLUMNS = ("item_id", "comment_est")
    SORT_COLUMNS = ("item_id", "comment_est")
    Row: ClassVar[type] = PlannerCommentRow
    Frame: ClassVar[type[TypedFrame]] = PlannerCommentFrame

    @classmethod
    def writer(cls) -> "_Writer[PlannerCommentRow]":
        return _Writer(cls)

    @classmethod
    def _partition_chunks(cls, df: pl.DataFrame):
        yield COMMENT_PARTITION_VALUE_ALL, df

    @classmethod
    def scan_all(cls) -> pl.LazyFrame:
        return cls._scan_partition_sources(partition_values=[COMMENT_PARTITION_VALUE_ALL])

    @classmethod
    def add_comment(cls, item_id: str, body: str) -> PlannerCommentRow:
        row: PlannerCommentRow = {"item_id": item_id, "body": body,
                                  "comment_est": get_current_est().strftime("%Y-%m-%dT%H:%M:%S.%f")}
        with cls.writer() as w:
            w.replace_rows_to_partition(COMMENT_PARTITION_VALUE_ALL, [row])
        return row

    @classmethod
    def read_for_item(cls, item_id: str) -> pl.DataFrame:
        return (cls.scan_all().filter(pl.col("item_id") == item_id)
                .sort("comment_est").collect())

    @classmethod
    def counts_by_item(cls) -> dict[str, int]:
        df = cls.scan_all().group_by("item_id").agg(pl.len().alias("n")).collect()
        return {r["item_id"]: int(r["n"]) for r in df.iter_rows(named=True)}
