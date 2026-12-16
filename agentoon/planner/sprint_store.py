"""Sprint periods for the planner — sequential numbered time-boxes.

One row per sprint. The active sprint auto-rolls: when `ensure_rolled()` finds
the active sprint's end_date in the past it closes it and opens the next one
(same length), so carry-over is continuous without manual upkeep. Items link
to sprints via `PlannerItem.sprint` (the sprint number the item was first
committed to); an item not done by its sprint's end implicitly carries into
every later sprint (computed at read time by the UI, never rewritten).

Operations: `start_initial(weeks)`, `extend(sprint_num, days)`,
`end_early(sprint_num)` (closes today, next starts tomorrow).
"""
from __future__ import annotations

from datetime import date as _date
from datetime import timedelta as _timedelta
from pathlib import Path
from typing import ClassVar, NotRequired, TypedDict

import polars as pl

from agentoon.planner._parquet_store import Field, ParquetStore, TypedFrame, _Writer
from agentoon.planner._compat import PARQUET_DB_DIR
from agentoon.planner._compat import get_current_est


SPRINT_PARTITION_VALUE_ALL = "all"

SPRINT_STATE_ACTIVE = "active"
SPRINT_STATE_CLOSED = "closed"

DEFAULT_SPRINT_WEEKS = 2


PlannerSprintRow = TypedDict("PlannerSprintRow", {
    "sprint_num":       int,
    "start_date":       _date,
    "end_date":         _date,
    "state":            NotRequired[str | None],
    "length_weeks":     NotRequired[int | None],
    "label":            NotRequired[str | None],
    "last_updated_est": NotRequired[str | None],
})


class PlannerSprintFrame(TypedFrame):
    pass


class PlannerSprint(ParquetStore):
    PARQUET_ROOT = Path(PARQUET_DB_DIR) / "planner_sprint"
    PARTITION_KEY = "bucket"
    FIELDS = (
        Field("sprint_num",       pl.Int16, nullable=False),
        Field("start_date",       pl.Date,  nullable=False),
        Field("end_date",         pl.Date,  nullable=False),
        Field("state",            pl.Utf8),
        Field("length_weeks",     pl.Int8),
        Field("label",            pl.Utf8),
        Field("last_updated_est", pl.Utf8),
    )
    PK_COLUMNS = ("sprint_num",)
    SORT_COLUMNS = ("sprint_num",)
    Row: ClassVar[type] = PlannerSprintRow
    Frame: ClassVar[type[TypedFrame]] = PlannerSprintFrame

    @classmethod
    def writer(cls) -> "_Writer[PlannerSprintRow]":
        return _Writer(cls)

    @classmethod
    def _partition_chunks(cls, df: pl.DataFrame):
        yield SPRINT_PARTITION_VALUE_ALL, df

    @classmethod
    def scan_all(cls) -> pl.LazyFrame:
        return cls._scan_partition_sources(partition_values=[SPRINT_PARTITION_VALUE_ALL])

    @classmethod
    def _upsert(cls, rows: list[PlannerSprintRow]) -> None:
        now_iso = get_current_est().strftime("%Y-%m-%dT%H:%M:%S")
        stamped = [{**dict(r), "last_updated_est": now_iso} for r in rows]
        with cls.writer() as w:
            w.replace_rows_to_partition(SPRINT_PARTITION_VALUE_ALL, stamped)

    @classmethod
    def read_all_sprints(cls) -> list[dict]:
        df = cls.scan_all().sort("sprint_num").collect()
        return df.to_dicts()

    @classmethod
    def _today(cls) -> _date:
        return get_current_est().date()

    @classmethod
    def start_initial(cls, weeks: int = DEFAULT_SPRINT_WEEKS) -> dict:
        existing = cls.read_all_sprints()
        if existing:
            raise ValueError("sprints already exist — extend or end the current one instead")
        today = cls._today()
        row: PlannerSprintRow = {"sprint_num": 1, "start_date": today,
                                 "end_date": today + _timedelta(weeks=weeks) - _timedelta(days=1),
                                 "state": SPRINT_STATE_ACTIVE, "length_weeks": weeks}
        cls._upsert([row])
        return cls.read_all_sprints()[-1]

    @classmethod
    def ensure_rolled(cls) -> list[dict]:
        sprints = cls.read_all_sprints()
        if not sprints:
            return sprints
        today = cls._today()
        changed: list[PlannerSprintRow] = []
        last = sprints[-1]
        last_num: int = int(last["sprint_num"])
        last_end: _date = last["end_date"]
        weeks: int = int(last["length_weeks"] or DEFAULT_SPRINT_WEEKS)
        while last_end < today:
            changed.append({**last, "sprint_num": last_num, "end_date": last_end,
                            "state": SPRINT_STATE_CLOSED})  # type: ignore[typeddict-item]
            next_start = last_end + _timedelta(days=1)
            next_end = next_start + _timedelta(weeks=weeks) - _timedelta(days=1)
            nxt: PlannerSprintRow = {"sprint_num": last_num + 1, "start_date": next_start,
                                     "end_date": next_end, "state": SPRINT_STATE_ACTIVE, "length_weeks": weeks}
            changed.append(nxt)
            last, last_num, last_end = dict(nxt), last_num + 1, next_end
        if changed:
            cls._upsert(changed)
            sprints = cls.read_all_sprints()
        return sprints

    @classmethod
    def extend(cls, sprint_num: int, days: int = 7) -> dict:
        target = cls._get(sprint_num)
        target["end_date"] = target["end_date"] + _timedelta(days=days)
        cls._upsert([target])  # type: ignore[list-item]
        return cls._get(sprint_num)

    @classmethod
    def end_early(cls, sprint_num: int) -> list[dict]:
        target = cls._get(sprint_num)
        today = cls._today()
        if target["state"] != SPRINT_STATE_ACTIVE:
            raise ValueError(f"sprint {sprint_num} is not active")
        target["end_date"] = today - _timedelta(days=1) if target["start_date"] < today else target["start_date"]
        target["state"] = SPRINT_STATE_CLOSED
        weeks = int(target["length_weeks"] or DEFAULT_SPRINT_WEEKS)
        next_start = target["end_date"] + _timedelta(days=1)
        nxt: PlannerSprintRow = {"sprint_num": sprint_num + 1, "start_date": next_start,
                                 "end_date": next_start + _timedelta(weeks=weeks) - _timedelta(days=1),
                                 "state": SPRINT_STATE_ACTIVE, "length_weeks": weeks}
        cls._upsert([target, nxt])  # type: ignore[list-item]
        return cls.read_all_sprints()

    @classmethod
    def set_length_weeks(cls, sprint_num: int, weeks: int) -> dict:
        target = cls._get(sprint_num)
        target["length_weeks"] = weeks
        if target["state"] == SPRINT_STATE_ACTIVE:
            target["end_date"] = target["start_date"] + _timedelta(weeks=weeks) - _timedelta(days=1)
        cls._upsert([target])  # type: ignore[list-item]
        return cls._get(sprint_num)

    @classmethod
    def _get(cls, sprint_num: int) -> dict:
        df = cls.scan_all().filter(pl.col("sprint_num") == sprint_num).collect()
        if df.is_empty():
            raise ValueError(f"sprint {sprint_num} not found")
        return df.row(0, named=True)
