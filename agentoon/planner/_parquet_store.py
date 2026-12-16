"""ParquetStore base class — shared infrastructure for all parquet stores.

Module-level helper:
  `discover_all_parquet_store_subclasses()` — auto-discovery for the
  hourly maintenance sweep. Walks `miner/` + `db/stock_parquet/` and
  imports every file that defines `class X(ParquetStore):`. Replaces
  the legacy "27 hardcoded imports" pattern in tasks.py. Files that
  raise at import (e.g. modules with top-level HTTP calls) are
  silently skipped.



Write contract (SOLE public path — see ParquetStore class docstring):
  with MyStore.writer() as w:           # incremental: visible at next scan
      w.replace_rows(rows)              # full-row replace (NULLs absent cols)
      w.merge_rows(rows)                # $set: present overwrites, absent kept
  with MyStore.rebuild_writer() as w:   # wipe-and-rebuild: commit at exit
      w.replace_rows(rows)

Writer modes:
  • Incremental (`writer()`) — every `replace_rows` writes one per-job
              staging file via atomic rename. Promote into the hot file
              fires only once PROMOTE_MIN_STAGINGS per-job files have
              accumulated (threshold-batched); writes landing OUTSIDE the
              hot tail pack the partition immediately (writer pays).
              Readers see new rows on the next scan after the call returns.
              (dirty partitions dedup live+hot+stagings at read).
  • Rebuild (`rebuild_writer()`) — rows accumulate in the partition's
              private `.replace/` directory; at __exit__ each touched
              partition's live is REPLACED by content built from those
              files only (prior rows DROPPED), pre-existing public stagings
              retired to .bad. SIGINT/SIGTERM mid-session quarantines the
              rebuild and does NOT commit (the prior live survives).
              Exclusive per store — second concurrent session raises.

Read path is dedup-aware: `_scan_partition_sources` reads
`.dirty/<pv>` manifest, batches frozen partitions into one zero-copy
scan_parquet, and applies `unique(subset=PK, keep="last")` only to
partitions with unmerged stagings. Source order is explicit:
`[live, hot, *per_job_sorted_by_mtime]` so newer per-job writes win
over the older hot file on PK collision.

Layout (per concrete subclass) — readable files end .parquet, in-flight
files end .tmp, REPLACE rebuilds are private by directory:
  <PARQUET_ROOT>/
    .dirty/<partition_value>                empty marker = partition has unmerged stagings
    .replace.lock                           exclusive REPLACE-session lock
    <PARTITION_KEY>=<partition_value>/
      data.parquet                          live (canonical)
      data.hot.staging.parquet              hot accumulator (dedup'd by promote)
      data.<job_id>.staging.parquet         committed per-job staging (readable)
      data.<job_id>.staging.tmp             in-flight append write (invisible)
      data.parquet.tmp.<pid>                in-flight compaction output
      .replace/data.<job_id>.parquet        REPLACE private rebuild (exit-commit only)
      .hot.lock                             fcntl target for promote ↔ compact serialization

All compaction / partition-rewrite / staging-clear / recompress methods
are underscore-private (`_compact_all`, `_compact_and_swap`,
`_write_partition`, `_replace_partition_from_staging`, `_clear_stagings`,
`_recompress_live_at_level`). They exist for the writer and maintenance
scripts; production code goes through `writer()` or `append_staging()`.

Concurrency model — optimistic concurrency control (OCC) via live-file mtime:
  - Writers stage uncompressed parquet files; they NEVER touch live → live's
    mtime is unchanged during the session.
  - `_Writer.__exit__` (and any maintenance script) reads live's mtime BEFORE
    merging staging + live, then RE-CHECKS mtime just before writing. If it
    changed, another compactor ran concurrently → ABORT (return
    {"aborted": ...}).
  - Aborted compaction leaves staging untouched (it aborts before delete),
    so no data is lost — the next compaction picks them up.
  - macOS APFS uses nanosecond mtime, so collisions in the same-tick window
    are essentially impossible for our cadence.

Subclass contract:
  Set these class attributes:
    PARQUET_ROOT     Path                       root dir for this store
    FIELDS           tuple[Field, ...]          declared columns. nullable=False
                                                marks columns that MUST be in
                                                every input row (PK columns
                                                must always be nullable=False).
    PK_COLUMNS       tuple[str, ...]            PK for dedup at compact
    SORT_COLUMNS     tuple[str, ...]            intra-file sort for row-group skipping
    PARTITION_KEY    str                        dir name prefix, e.g. "year_month"

  These are auto-derived from FIELDS in `__init_subclass__` and exposed on the
  class:
    PARQUET_SCHEMA   dict[str, pl.*]            polars dtype per column
    Row              type[TypedDict]            typed dict for one row;
                                                required keys = nullable=False
                                                fields, optional keys =
                                                nullable=True. Re-export at
                                                module level as <Name>Row.
    Frame            type[TypedFrame]           strict pl.DataFrame wrapper
                                                bound to this store's schema.
                                                Re-export at module level as
                                                <Name>Frame.

  Subclasses with typed Row should override `writer()`'s return annotation to
  `_Writer[<Row>]` so `w.replace_rows(rows)` is type-checked.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import os
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import ClassVar, Generic, NamedTuple, NotRequired, TypedDict, TypeVar, Union, cast

import polars as pl



PolarsDataType = Union[pl.DataType, type[pl.DataType]]

RowsInput = Union[Sequence[Mapping[str, object]], pl.DataFrame, "TypedFrame", None]

# Reentrancy bookkeeping for partition hot-locks: flock deadlocks against
# itself when one thread opens a second fd on the same lock file, and
# _update_columns_impl writes staging (→ cold-pack → compact) while already
# holding the partition's lock. Threads register held (root|pv) keys here;
# _compact_and_swap consults it to run the locked body directly.
_HELD_HOT_LOCKS = threading.local()


def _held_hot_lock_keys() -> set:
    keys = getattr(_HELD_HOT_LOCKS, "keys", None)
    if keys is None:
        keys = set()
        _HELD_HOT_LOCKS.keys = keys
    return keys


class Field(NamedTuple):
    name: str
    dtype: PolarsDataType
    nullable: bool = True


def _polars_class(dtype: PolarsDataType) -> type:
    return dtype if isinstance(dtype, type) else type(dtype)


def _polars_to_py(dtype: PolarsDataType) -> object:
    base = _polars_class(dtype)
    if base in (pl.Utf8, pl.String, pl.Categorical, pl.Enum):
        return str
    if base in (pl.Int8, pl.Int16, pl.Int32, pl.Int64,
                pl.UInt8, pl.UInt16, pl.UInt32, pl.UInt64):
        return int
    if base in (pl.Float32, pl.Float64):
        return float
    if base is pl.Boolean:
        return bool
    if base is pl.Date:
        return _dt.date
    if base is pl.Datetime:
        return _dt.datetime
    if base is pl.Time:
        return _dt.time
    if base is pl.Duration:
        return _dt.timedelta
    if base is pl.Binary:
        return bytes
    if base is pl.List:
        inner = getattr(dtype, "inner", None)
        if inner is not None:
            return list[_polars_to_py(inner)]
        return list
    if base is pl.Struct:
        return dict
    return object


def _make_row_typed_dict(name: str, fields: tuple[Field, ...]) -> type:
    annotations: dict[str, object] = {}
    for f in fields:
        py = _polars_to_py(f.dtype)
        annotations[f.name] = py if not f.nullable else NotRequired[py | None]
    return TypedDict(name, annotations, total=True)  # pyright: ignore[reportArgumentType, reportCallIssue]


class TypedFrame:
    """Strict pl.DataFrame wrapper bound to a ParquetStore's schema.

    Subclasses set `STORE` to the owning ParquetStore class. Construction
    validates against STORE.FIELDS / STORE.PARQUET_SCHEMA — keys checked,
    dtypes coerced, ValueError on mismatch. Pass strict=False on the
    constructor to skip validation (one-shot migration tools only)."""

    STORE: type["ParquetStore"]

    def __init__(self, df: pl.DataFrame, *, strict: bool = True) -> None:
        if strict:
            df = self.STORE.coerce_to_schema(df, strict=True)
        self._df = df

    @classmethod
    def from_rows(cls, rows: list[dict], *, strict: bool = True) -> "TypedFrame":
        if not rows:
            return cls(pl.DataFrame(schema=cls.STORE.PARQUET_SCHEMA), strict=False)
        df = cls.STORE._rows_to_df(rows, strict=strict)
        return cls(df, strict=False)

    @property
    def df(self) -> pl.DataFrame:
        return self._df

    def to_dicts(self) -> list[dict]:
        return self._df.to_dicts()

    def __len__(self) -> int:
        return len(self._df)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} rows={len(self._df)}>"


class ParquetStore:
    """Base class for every parquet-backed store. Public API contract that
    implementors MUST follow — same rules as the now-removed CLAUDE.md
    guidance, kept here so they live next to the code that enforces them.

    READS — domain methods on the store class only. NEVER call
      `<Store>.scan()` + `.filter()` / `.select()` / `pl.col()` chains
      from outside the store module. If a consumer needs a read, add a
      named method on the store (e.g. `NHist.read_daily_ohlcv_for_symbol
      _on_date(sym, date)`) and call THAT. Keeps the storage layer's
      polars idioms contained and the API surface discoverable.

    WRITES — only through writer-session resources:

        with Store.writer() as w:            # incremental
            w.replace_rows(rows)             # full-row replace at PK
            w.merge_rows(rows)               # $set: present overwrites,
                                             #       absent kept

        with Store.rebuild_writer() as w:    # wipe-and-rebuild session
            w.replace_rows(rows)             # private until exit-commit

      `replace_rows` is WHOLE-ROW replace at PK dedup — columns the batch
      doesn't carry become NULL on collision. Mongo-`$set`/update_one
      ports and any other writer that doesn't produce the full row MUST
      use `merge_rows` (provided columns overwrite, absent kept, new PKs
      insert by default). The default-on `REPLACE_ROWS_NULLING_GUARD` warns
      when a `replace_rows` would erase existing values — never silence
      it; switch the writer to `merge_rows`.

    NEVER call underscored methods (`_compact_*`, `_write_*`,
      `_upsert_merge_impl`, `_update_columns_impl`, `_scan_partition_*`,
      `_replace_partition_*`, ...) from outside the base class. They are
      the storage layer's internals and bypass the locking/dedup/wipe
      semantics that the writer resources enforce.

    SCHEMA — subclasses declare FIELDS / PK_COLUMNS / SORT_COLUMNS /
      PARTITION_KEY + (optional) PARTITION_DERIVE_COL / FORMAT. The
      module-level docstring above covers layout, write contract,
      compaction, hot tail, REPLACE isolation, naming convention."""

    PARQUET_ROOT: Path = Path("/dev/null")
    FIELDS: tuple[Field, ...] = ()
    PARQUET_SCHEMA: dict = {}
    PK_COLUMNS: tuple = ()
    SORT_COLUMNS: tuple = ()
    PARTITION_KEY: str = "year_month"

    # Subclasses MUST declare an explicit TypedDict at module level (so static
    # type checkers can see the keys/types) and assign it here:
    #   Row: ClassVar[type] = <Name>Row
    # __init_subclass__ verifies Row's __annotations__ keys match FIELDS names
    # and raises at import time on drift. Frame is auto-derived.
    Row: ClassVar[type] = dict
    Frame: ClassVar[type[TypedFrame]] = TypedFrame

    COMPRESSION = "zstd"
    COMPRESSION_LEVEL = 3
    ROW_GROUP_SIZE = 100_000
    # Naming convention (2026-06-12 cleanup): every PUBLIC committed
    # readable file ends in `.parquet`; every IN-FLIGHT file ends in
    # `.tmp` and becomes visible only via atomic rename. REPLACE-session
    # rebuild files are valid parquet but PRIVATE BY DIRECTORY (the
    # `.replace/` subdir), not by suffix — partition-dir globs can never
    # accidentally publish them.
    #
    #   <partition>/data.parquet                    live
    #   <partition>/data.hot.staging.parquet       hot accumulator (readable)
    #   <partition>/data.<jobid>.staging.parquet   committed staging (readable)
    #   <partition>/data.<jobid>.staging.tmp       in-flight append write
    #   <partition>/.replace/data.<jobid>.parquet  REPLACE private rebuild
    #   <partition>/.replace/data.<jobid>.tmp      REPLACE in-flight write
    STAGING_SUFFIX = ".staging.parquet"
    INFLIGHT_STAGING_SUFFIX = ".staging.tmp"
    REPLACE_DIR_NAME = ".replace"
    LIVE_NAME = "data.parquet"
    HOT_NAME = "data.hot.staging.parquet"
    # Key under which we stamp the zstd level used to write the live file
    # in parquet's footer kv-metadata. The periodic recompact sweep reads
    # this to decide whether a partition needs lifting to canonical level.
    COMPRESSION_LEVEL_META_KEY: ClassVar[str] = "compression_level"
    # Staging files are written UNCOMPRESSED for fast write throughput;
    # compression is applied only when staging is compacted into live.
    STAGING_COMPRESSION = "uncompressed"
    # Minimum number of per-job staging files in a partition before
    # `_try_promote_stagings_to_hot` actually does the merge. Under N writes
    # below this threshold, stagings just sit on disk; the next promote that
    # crosses the threshold (or the periodic maintenance compactor) folds
    # them all in at once.
    #
    # Why a threshold at all: each promote rewrites the whole hot file. At
    # threshold=1 (eager, the prior default), a single-writer path pays the
    # full hot-rewrite cost on every append. Threshold=5 amortizes the cost
    # 5×: 4 of every 5 writes skip the merge entirely. Single-thread bench
    # showed 3.6× write-throughput gain.
    #
    # Why 5 specifically: under heavy concurrent load the non-blocking
    # `.hot.lock` already produces auto-batching (writers that fail the
    # lock leave stagings on disk) so threshold doesn't matter much there.
    # Under single-writer load it matters a lot. 5 is the sweet spot:
    # enough amortization to materially reduce promote cost without leaving
    # too many stagings sitting (readers do a small amount of extra dedup
    # work for dirty partitions until the next promote/compact).
    #
    # Storage-side cost: between promotes a partition can have up to
    # threshold-1 = 4 extra per-job stagings. Reader-side dedup includes
    # them via `.dirty/` manifest path. Periodic compactor flushes
    # everything regardless of threshold.
    PROMOTE_MIN_STAGINGS: ClassVar[int] = 5
    # Auto-compact threshold per partition: when staging bytes for a
    # partition cross this, the writer auto-runs compact_and_swap on
    # that partition (merging live + staging → new live → delete staging).
    WRITER_AUTO_COMPACT_BYTES = 200_000_000
    # Partial-row foot-gun detector for `writer().replace_rows`. replace_rows
    # is WHOLE-ROW replace at PK dedup: a batch that omits columns (coerced
    # to all-NULL) and collides with existing PKs silently erases whatever
    # another writer stored there. Mongo-$set ports hit this repeatedly
    # (eod_hist q_* near wipe + n_hist screener-column erasure, both
    # 2026-06). When a staged batch contains entirely-NULL columns AND its
    # PKs already exist with non-null values in those columns, the guard
    # fires: "warn" prints a loud line, "raise" raises ValueError, None
    # disables. Partial-row writers should switch to `writer().merge_rows`
    # ($set-style merge — provided columns overwrite, absent kept).
    REPLACE_ROWS_NULLING_GUARD: ClassVar[str | None] = "warn"
    PARTITION_DERIVE_COL: str = ""
    PARTITION_DERIVE_FORMAT: str = ""
    DIRTY_DIR_NAME: ClassVar[str] = ".dirty"
    # Readers materialize staging-family files (hot + per-job) EAGERLY:
    # promote/compact/replace delete them right after merging, and readers
    # take no lock, so a lazy scan that defers the open to the caller's
    # .collect() loses the path mid-read (2026-06-11 yf_consensus crash:
    # FileNotFoundError on a security_master staging deleted by a concurrent
    # promote). On vanish during the eager read, re-glob and retry — after
    # a promote the rows are in hot, so the retry converges. The signature
    # cache keeps per-symbol read loops from re-reading unchanged hot files
    # (hot can reach WRITER_AUTO_COMPACT_BYTES).
    STAGING_VANISH_RETRY_LIMIT: ClassVar[int] = 5
    STAGING_CACHE_MAX_TOTAL_BYTES: ClassVar[int] = 512_000_000
    _STAGING_CACHE: ClassVar[dict[tuple[str, str, str, str], tuple[tuple[tuple[str, int, int, int], ...], pl.DataFrame, int]]] = {}
    _STAGING_CACHE_LOCK: ClassVar[threading.Lock] = threading.Lock()

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if not cls.FIELDS:
            return
        if not cls.PARQUET_SCHEMA:
            cls.PARQUET_SCHEMA = {f.name: f.dtype for f in cls.FIELDS}
        if cls.Row is dict:
            cls.Row = _make_row_typed_dict(f"{cls.__name__}Row", cls.FIELDS)
        else:
            cls._raise_if_row_drifts_from_fields()
        if cls.Frame is TypedFrame:
            cls.Frame = type(f"{cls.__name__}Frame", (TypedFrame,), {"STORE": cls})
        else:
            cls.Frame.STORE = cls

    @classmethod
    def _raise_if_row_drifts_from_fields(cls) -> None:
        declared_keys = set(getattr(cls.Row, "__annotations__", {}).keys())
        field_names = {f.name for f in cls.FIELDS}
        if declared_keys != field_names:
            extra_in_row = sorted(declared_keys - field_names)
            extra_in_fields = sorted(field_names - declared_keys)
            raise TypeError(
                f"{cls.__name__}: Row TypedDict drifted from FIELDS. "
                f"In Row but not FIELDS: {extra_in_row}. "
                f"In FIELDS but not Row: {extra_in_fields}."
            )

    @classmethod
    def _allowed_columns(cls) -> set[str]:
        return {f.name for f in cls.FIELDS}

    @classmethod
    def _required_columns(cls) -> set[str]:
        return {f.name for f in cls.FIELDS if not f.nullable}

    @classmethod
    def _raise_unknown_columns(cls, present: set[str]) -> None:
        extra = present - cls._allowed_columns()
        if extra:
            raise ValueError(
                f"{cls.__name__}: unknown columns {sorted(extra)} not in declared "
                f"FIELDS {sorted(cls._allowed_columns())}"
            )

    @classmethod
    def _raise_missing_required(cls, present: set[str]) -> None:
        missing = cls._required_columns() - present
        if missing:
            raise ValueError(
                f"{cls.__name__}: required (nullable=False) columns missing from "
                f"input: {sorted(missing)}"
            )

    @classmethod
    def _validate_df(cls, df: pl.DataFrame, strict: bool = True) -> None:
        if not strict or not cls.FIELDS:
            return
        present = set(df.columns)
        cls._raise_unknown_columns(present)
        cls._raise_missing_required(present)

    @classmethod
    def coerce_to_schema(cls, df: pl.DataFrame, strict: bool = True) -> pl.DataFrame:
        """Validate (unknown / missing required cols) + cast each column to its
        declared dtype + fill missing nullable cols with typed NULLs + reorder
        to FIELDS order. Raises ValueError on cast failure with the offending
        column name. strict=False short-circuits to a no-op (one-shot
        migration tools only)."""
        if not strict or not cls.FIELDS:
            return df
        cls._validate_df(df, strict=True)
        for col, dtype in cls.PARQUET_SCHEMA.items():
            if col not in df.columns:
                df = df.with_columns(pl.lit(None, dtype=dtype).alias(col))
                continue
            current = df.schema.get(col)
            if current == dtype:
                continue
            try:
                df = df.with_columns(pl.col(col).cast(dtype))
            except (pl.exceptions.ComputeError,
                    pl.exceptions.InvalidOperationError,
                    pl.exceptions.SchemaError) as e:
                raise ValueError(
                    f"{cls.__name__}: column '{col}' cannot cast {current} -> {dtype}: {e}"
                ) from e
        return df.select(list(cls.PARQUET_SCHEMA.keys()))

    @classmethod
    def _scan_parquet_declared(cls, sources, **kwargs) -> pl.LazyFrame:
        """Scan with the declared store schema so schema-evolved staging files
        don't lose newly added columns when an older live file is listed first."""
        kwargs.setdefault("missing_columns", "insert")
        kwargs.setdefault("extra_columns", "ignore")
        if cls.PARQUET_SCHEMA:
            kwargs.setdefault("schema", cls.PARQUET_SCHEMA)
        return pl.scan_parquet(sources, **kwargs)

    @classmethod
    def _bundle_extras_into_clutter(cls, df: "pl.DataFrame", extras: list[str]) -> "pl.DataFrame":
        """JSON-encode non-declared columns per row into the `clutter` Utf8
        column, then drop the extras. Subclasses that want to preserve
        unanticipated incoming fields call this from their `_lax_coerce`.
        When the row already has a clutter value AND additional unknowns,
        the new extras merge in (extras win on key collision).

        Uses Python row-iter because struct.json_encode round-trips through
        Python anyway, and extras often contain mixed/null types that
        struct can't unify cleanly."""
        import json
        from datetime import date as _date_t, datetime as _datetime_t
        def _json_safe(v):
            if v is None: return None
            if isinstance(v, (_date_t, _datetime_t)): return v.isoformat()
            if hasattr(v, "isoformat"): return v.isoformat()
            if isinstance(v, (list, tuple)): return [_json_safe(x) for x in v]
            if isinstance(v, dict): return {k: _json_safe(x) for k, x in v.items()}
            return v
        existing = df["clutter"].to_list() if "clutter" in df.columns else [None] * df.height
        encoded: list[str | None] = []
        for i, row in enumerate(df.select(extras).iter_rows(named=True)):
            payload: dict = {}
            if existing[i]:
                try:
                    payload = json.loads(existing[i])
                except (json.JSONDecodeError, TypeError):
                    payload = {"__legacy_clutter__": existing[i]}
            for k, v in row.items():
                if v is not None:
                    payload[k] = _json_safe(v)
            encoded.append(json.dumps(payload, sort_keys=True) if payload else None)
        df = df.drop(extras)
        if "clutter" in df.columns:
            df = df.drop("clutter")
        return df.with_columns(pl.Series("clutter", encoded, dtype=pl.Utf8))

    @classmethod
    def _to_rows(cls, rows: RowsInput) -> list[dict]:
        if rows is None:
            return []
        if isinstance(rows, TypedFrame):
            return rows.df.to_dicts() if len(rows) else []
        if isinstance(rows, pl.DataFrame):
            return rows.to_dicts() if not rows.is_empty() else []
        return [dict(r) for r in rows]

    @classmethod
    def _to_df(cls, rows: RowsInput) -> pl.DataFrame:
        if rows is None:
            return pl.DataFrame()
        if isinstance(rows, TypedFrame):
            return rows.df
        if isinstance(rows, pl.DataFrame):
            return rows
        if not rows:
            return pl.DataFrame()
        return pl.DataFrame(list(rows), infer_schema_length=None)

    @classmethod
    def collect_typed(cls, lf: pl.LazyFrame) -> TypedFrame:
        return cls.Frame(lf.collect())

    @classmethod
    def _partition_dir(cls, partition_value: str) -> Path:
        return cls.PARQUET_ROOT / f"{cls.PARTITION_KEY}={partition_value}"

    @classmethod
    def _live_path(cls, partition_value: str) -> Path:
        return cls._partition_dir(partition_value) / cls.LIVE_NAME

    @classmethod
    def _new_staging_path(cls, partition_value: str, *,
                                                replace_session: bool = False) -> Path:
        """replace_session=True places the file inside the partition's
        `.replace/` subdirectory — private by LOCATION: partition-dir
        globs structurally cannot see it, so promote/compact/scan can
        never publish an in-progress wipe-and-rebuild. Only
        `_replace_partition_from_staging` (the REPLACE exit) consumes
        that directory."""
        d = cls._partition_dir(partition_value)
        job_id = f"{int(time.time()*1000)}_{uuid.uuid4().hex[:8]}"
        if replace_session:
            rd = d / cls.REPLACE_DIR_NAME
            rd.mkdir(parents=True, exist_ok=True)
            return rd / f"data.{job_id}.parquet"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"data.{job_id}{cls.STAGING_SUFFIX}"

    @classmethod
    def _replace_dir(cls, partition_value: str) -> Path:
        return cls._partition_dir(partition_value) / cls.REPLACE_DIR_NAME

    @classmethod
    def _rows_to_df(cls, rows: list[dict], strict: bool = True) -> pl.DataFrame:
        if not rows:
            return pl.DataFrame(schema=cls.PARQUET_SCHEMA)
        df = pl.DataFrame(rows, infer_schema_length=None)
        return cls.coerce_to_schema(df, strict=strict)

    @classmethod
    def _warn_if_replace_rows_nulls_existing_values(cls, partition_value: str,
                                                                                                        df: pl.DataFrame) -> None:
        """REPLACE_ROWS_NULLING_GUARD impl — see the attribute comment.
        Scoped to entirely-NULL batch columns so full-row writers pay
        nothing; the partition semi-join runs only when such columns
        exist."""
        pks = list(cls.PK_COLUMNS)
        all_null_cols = [c for c in df.columns if c not in pks and df[c].null_count() == df.height]
        if not all_null_cols:
            return
        try:
            existing = (cls._scan_partition_sources(partition_values=[partition_value])
                            .join(df.select(pks).lazy(), on=pks, how="semi", nulls_equal=True)
                            .select(pks + all_null_cols).collect())
        except (FileNotFoundError, pl.exceptions.ComputeError, pl.exceptions.SchemaError):
            return
        if existing.is_empty():
            return
        nulled = {c: n for c in all_null_cols if (n := existing[c].count()) > 0}
        if not nulled:
            return
        msg = (f"{cls.__name__}.replace_rows → partition {partition_value}: "
               f"replacing {existing.height} existing row(s) while NULLING non-null "
               f"values in {nulled} (column: rows-losing-data). Whole-row replace "
               f"at PK dedup erases columns this writer doesn't carry — partial-row "
               f"writers must open a writer-session and call `merge_rows(rows)` "
               f"(mongo-$set semantics) on this store instead. "
               f"Set REPLACE_ROWS_NULLING_GUARD=None on the store to silence.")
        if cls.REPLACE_ROWS_NULLING_GUARD == "raise":
            raise ValueError(msg)
        print(f"[parquet_store] WARNING: {msg}", flush=True)

    @classmethod
    def _write_staging_atomic(cls, partition_value: str, df: pl.DataFrame,
                              strict: bool = True, nulling_guard: bool = True) -> int:
        """Write df to a uniquely-named staging file via atomic rename.
        After commit, opportunistically promote all stagings into the
        single 'hot' file so reader-side dedup stays bounded to (live,
        hot). Returns row count written.

        WITHIN-BATCH PK DEDUP: if `cls.PK_COLUMNS` is set, the input batch
        is deduped via `unique(keep="last")` before it lands on disk.
        Without this, a single batch with N rows for the same PK would
        write N entries to staging and the next reader would briefly see
        the duplicates until the next compact (the staging-vs-staging
        check in `_compact_no_overlap_possible` catches it but only at
        compact time)."""
        if df.is_empty():
            return 0
        df = cls.coerce_to_schema(df, strict=strict)
        if cls.PK_COLUMNS:
            df = df.unique(subset=list(cls.PK_COLUMNS), keep="last",
                              maintain_order=False)
            if nulling_guard and cls.REPLACE_ROWS_NULLING_GUARD:
                cls._warn_if_replace_rows_nulls_existing_values(partition_value, df)
        df = df.sort(list(cls.SORT_COLUMNS))
        out = cls._new_staging_path(partition_value)
        tmp = out.with_name(out.name[:-len(cls.STAGING_SUFFIX)] + cls.INFLIGHT_STAGING_SUFFIX)
        df.write_parquet(str(tmp), compression=cls.STAGING_COMPRESSION,
                          row_group_size=cls.ROW_GROUP_SIZE, statistics=False)
        # Mark dirty BEFORE the atomic rename. If the process dies between
        # os.replace and _mark_partition_dirty, staging would be durable
        # but invisible to dedup (orphan staging — see compact_all's glob
        # fallback). The reverse ordering: if we die after mark but before
        # rename, the marker is harmless — next compact finds no staging
        # and _clear_dirty_marker_if_clean self-heals the marker.
        cls._mark_partition_dirty(partition_value)
        os.replace(tmp, out)
        # WRITER PAYS FOR COLD PARTITIONS: a write landing outside the
        # calendar hot window (see HOT_TAIL_MONTHS) packs the
        # partition immediately — full merge into a fresh live, marker
        # cleared. Cold partitions are therefore ~never dirty, so readers
        # always take the frozen zero-dedup path. This is the structural
        # fix for the 2026-06-11 storm (mass-write to historical
        # partitions made every concurrent reader dedup the whole store):
        # the cost lands on the writer that disturbed settled history,
        # not on the automated read paths. Bulk historical backfills
        # should use `rebuild_writer()` (exempt — separate suffix,
        # exit-commit) or accept paying per write. Hot-tail writes keep
        # the cheap path: threshold-batched promote + hourly compact.
        if not cls._partition_is_write_hot(partition_value):
            cls._compact_and_swap(partition_value)
        else:
            cls._try_promote_stagings_to_hot(partition_value)
        return len(df)

    @classmethod
    def _hot_path(cls, partition_value: str) -> Path:
        return cls._partition_dir(partition_value) / cls.HOT_NAME

    @classmethod
    def _staging_cache_key(cls, partition_value: str) -> tuple[str, str, str, str]:
        return (cls.__module__, cls.__qualname__, str(cls.PARQUET_ROOT), partition_value)

    @classmethod
    def _invalidate_staging_cache(cls, partition_value: str) -> None:
        with cls._STAGING_CACHE_LOCK:
            cls._STAGING_CACHE.pop(cls._staging_cache_key(partition_value), None)

    @classmethod
    def _try_promote_stagings_to_hot(cls, partition_value: str) -> bool:
        """Merge all per-job staging files (+ any existing hot) into a
        single hot file, then delete the per-job stagings.

        Non-blocking: if another writer/promoter has the partition lock,
        return False — the next write or compact will retry. Multi-writer
        safe via fcntl LOCK_EX | LOCK_NB on `.hot.lock`. Concurrent
        per-job staging writes don't contend (unique names) — only the
        promote step serializes."""
        import fcntl
        d = cls._partition_dir(partition_value)
        hot = cls._hot_path(partition_value)
        lock_path = d / ".hot.lock"
        try:
            lockf = open(str(lock_path), "w")
        except OSError:
            return False
        try:
            try:
                fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            per_job = sorted([p for p in d.glob(f"*{cls.STAGING_SUFFIX}")
                                          if p.name != cls.HOT_NAME])
            if not per_job:
                return False
            if cls._staging_bytes(hot, per_job) >= cls.WRITER_AUTO_COMPACT_BYTES:
                r = cls._compact_and_swap_locked(partition_value)
                return r.get("staging_files_merged", 0) > 0
            # Threshold gate: under cls.PROMOTE_MIN_STAGINGS pending files,
            # skip the promote — they sit on disk and the next promote (or
            # the periodic maintenance compact) folds them in at once. The
            # 5× amortization is the throughput win on single-writer paths.
            # Under heavy concurrency the .hot.lock contention already
            # auto-batches, so the threshold is mostly a no-op there.
            if len(per_job) < cls.PROMOTE_MIN_STAGINGS:
                return False
            sources: list[str] = []
            if hot.exists():
                sources.append(str(hot))
            per_job.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
            sources.extend(str(p) for p in per_job)
            try:
                lf = cls._scan_parquet_declared(sources)
            except (FileNotFoundError, pl.exceptions.ComputeError,
                              pl.exceptions.SchemaError):
                return False
            if cls.PK_COLUMNS:
                lf = lf.unique(subset=list(cls.PK_COLUMNS), keep="last",
                                          maintain_order=False)
            lf = lf.sort(list(cls.SORT_COLUMNS))
            tmp = hot.with_name(hot.name + f".promote.{os.getpid()}."
                                                      f"{threading.get_ident()}")
            try:
                lf.sink_parquet(str(tmp), compression=cls.STAGING_COMPRESSION,
                                          row_group_size=cls.ROW_GROUP_SIZE,
                                          statistics=False)
            except (OSError, pl.exceptions.PolarsError):
                try: tmp.unlink(missing_ok=True)
                except OSError: pass
                return False
            os.replace(str(tmp), str(hot))
            for s in per_job:
                try: s.unlink(missing_ok=True)
                except OSError: pass
            cls._invalidate_staging_cache(partition_value)
            return True
        finally:
            try:
                fcntl.flock(lockf, fcntl.LOCK_UN)
            except (OSError, ValueError):
                pass
            lockf.close()

    @staticmethod
    def _staging_bytes(hot: Path, per_job: list[Path]) -> int:
        total = hot.stat().st_size if hot.exists() else 0
        return total + sum(p.stat().st_size for p in per_job)

    @classmethod
    def _dirty_dir(cls) -> Path:
        return cls.PARQUET_ROOT / cls.DIRTY_DIR_NAME

    @classmethod
    def _mark_partition_dirty(cls, partition_value: str) -> None:
        """Create <root>/.dirty/<pv> so the compactor / scanner knows this
        partition has unmerged staging files and reads must dedup.

        Create-only (no re-touch on subsequent writes): the marker's mtime
        therefore means 'dirty SINCE' — how long this partition has had
        unmerged writes. The fast-lane compactor uses that age for its
        force-pack deadline under continuous interleaved writers (see
        compact_urgent_dirty_partitions)."""
        try:
            d = cls._dirty_dir()
            d.mkdir(parents=True, exist_ok=True)
            marker = d / partition_value
            if not marker.exists():
                marker.touch()
        except OSError:
            pass

    @classmethod
    def _dirty_partitions(cls) -> list[str]:
        """Partition values with at least one outstanding staging write.
        Source-of-truth is the .dirty/ manifest directory."""
        d = cls._dirty_dir()
        if not d.exists():
            return []
        try:
            return sorted(p.name for p in d.iterdir() if not p.name.startswith("."))
        except OSError:
            return []

    @classmethod
    def _clear_dirty_marker_if_clean(cls, partition_value: str) -> None:
        """After a successful compact: if the partition no longer has any
        staging files, remove its dirty marker. If a writer raced and
        added a new staging between our compact finishing and this check,
        leave the marker so the next compact picks it up."""
        pdir = cls._partition_dir(partition_value)
        if pdir.exists() and next(pdir.glob(f"*{cls.STAGING_SUFFIX}"), None) is not None:
            return
        try:
            (cls._dirty_dir() / partition_value).unlink(missing_ok=True)
        except OSError:
            pass

    @classmethod
    def _scan_partition_sources(cls, partition_values: list[str] | None = None
                                  ) -> pl.LazyFrame:
        """LazyFrame over the requested partitions (or all if None), with
        read-time PK dedup applied only to dirty partitions.

        Frozen partitions (live file only, no stagings, no .dirty/ marker)
        are batched into one scan_parquet call — polars' zero-copy fast
        path applies, no dedup cost.

        Dirty partitions: the staging family (hot + per-job) is materialized
        EAGERLY via `_collect_staging_family_with_vanish_retry` (concurrent
        promote/compact can delete those files before a deferred collect
        opens them), concatenated after the still-lazy live scan, then
	        `unique(keep="last")` so the latest write wins by file order.
	        The dedup pass kicks in only when stagings are physically present.
	        Callers' later filters still apply to the returned LazyFrame, but
	        the eager staging snapshot is already materialized by then; repeated
	        per-symbol reads rely on `_STAGING_CACHE` to avoid repeated decode.

        This is the canonical scan entry-point. Subclasses overriding
        scan(start, end, ...) should call this with the filtered partition
        list rather than rolling their own glob."""
        if not cls.PARQUET_ROOT.exists():
            return pl.LazyFrame(schema=cls.PARQUET_SCHEMA)
        dirty_set = set(cls._dirty_partitions())
        if partition_values is None:
            target_pvs = sorted(
                d.name.split("=", 1)[1]
                for d in cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*")
                if d.is_dir())
        else:
            target_pvs = list(partition_values)
        parts: list[pl.LazyFrame] = []
        frozen_live: list[str] = []
        for pv in target_pvs:
            if pv in dirty_set:
                continue
            live = cls._partition_dir(pv) / cls.LIVE_NAME
            if live.exists():
                frozen_live.append(str(live))
        if frozen_live:
            try:
                parts.append(cls._scan_parquet_declared(frozen_live))
            except (FileNotFoundError, pl.exceptions.ComputeError, pl.exceptions.SchemaError):
                pass
        for pv in target_pvs:
            if pv not in dirty_set:
                continue
            d = cls._partition_dir(pv)
            if not d.exists():
                continue
            live = d / cls.LIVE_NAME
            staged = cls._collect_staging_family_with_vanish_retry(pv)
            sub_parts: list[pl.LazyFrame] = []
            if live.exists():
                sub_parts.append(cls._scan_parquet_declared([str(live)]))
            if staged is not None and staged.height:
                sub_parts.append(staged.lazy())
            if not sub_parts:
                continue
            lf = sub_parts[0] if len(sub_parts) == 1 else pl.concat(sub_parts, how="vertical")
            if staged is not None and staged.height and cls.PK_COLUMNS:
                lf = lf.unique(subset=list(cls.PK_COLUMNS), keep="last",
                                  maintain_order=False)
            parts.append(lf)
        if not parts:
            return pl.LazyFrame(schema=cls.PARQUET_SCHEMA)
        if len(parts) == 1:
            return parts[0]
        return pl.concat(parts, how="vertical")

    @classmethod
    def _collect_staging_family_with_vanish_retry(cls, partition_value: str) -> pl.DataFrame | None:
        """Eagerly read hot + per-job stagings for a dirty partition, retrying
        with a fresh glob when a concurrent promote/compact/replace deletes a
        file between glob and open. Returns None when no staging files exist.

        Source order feeds the reader-side `unique(keep="last")` priority:
        hot < per-job stagings by mtime (newest last) — per-job stagings carry
        the most recent unpromoted writes so they MUST win on PK collision;
        alphabetical sort would put 'data.hot...' AFTER 'data.<timestamp>...'
        (digits < 'h'), hence the explicit ordering. Eager collection is what
        closes the vanished-file race: once collected, deletes can't hurt us,
        and the live file stays lazy because os.replace never invalidates its
        path. The (path, mtime_ns, size, inode) signature cache makes
        per-symbol read loops hit disk only when the staging family actually
        changed."""
        d = cls._partition_dir(partition_value)
        hot = cls._hot_path(partition_value)
        cache_key = cls._staging_cache_key(partition_value)
        last_err: FileNotFoundError | None = None
        for _ in range(cls.STAGING_VANISH_RETRY_LIMIT):
            try:
                per_job = []
                for p in d.glob(f"*{cls.STAGING_SUFFIX}"):
                    if p.name == cls.HOT_NAME:
                        continue
                    st = p.stat()
                    per_job.append((p, st.st_mtime_ns, st.st_size, st.st_ino))
                per_job.sort(key=lambda t: (t[1], t[0].name))
                family = []
                if hot.exists():
                    st = hot.stat()
                    family.append((hot, st.st_mtime_ns, st.st_size, st.st_ino))
                family.extend(per_job)
            except FileNotFoundError as e:
                last_err = e
                continue
            if not family:
                return None
            signature = tuple((str(p), mtime_ns, size, inode) for p, mtime_ns, size, inode in family)
            with cls._STAGING_CACHE_LOCK:
                cached = cls._STAGING_CACHE.get(cache_key)
                if cached is not None and cached[0] == signature:
                    return cached[1]
            try:
                sources = [str(p) for p, _, _, _ in family]
                src_to_idx = {src: i for i, src in enumerate(sources)}
                staged = (cls._scan_parquet_declared(sources, include_file_paths="__src_path")
                            .with_columns(pl.col("__src_path")
                                              .replace_strict(src_to_idx, return_dtype=pl.Int32)
                                              .alias("__src_idx"))
                            .sort("__src_idx")
                            .drop("__src_path", "__src_idx")
                            .collect())
            except FileNotFoundError as e:
                last_err = e
                continue
            with cls._STAGING_CACHE_LOCK:
                cls._STAGING_CACHE.pop(cache_key, None)
                cls._STAGING_CACHE[cache_key] = (signature, staged, int(staged.estimated_size()))
                total_bytes = sum(entry[2] for entry in cls._STAGING_CACHE.values())
                while total_bytes > cls.STAGING_CACHE_MAX_TOTAL_BYTES and len(cls._STAGING_CACHE) > 1:
                    total_bytes -= cls._STAGING_CACHE.pop(next(iter(cls._STAGING_CACHE)))[2]
            return staged
        raise RuntimeError(
            f"{cls.__name__}: staging files for partition {partition_value} kept vanishing across "
            f"{cls.STAGING_VANISH_RETRY_LIMIT} re-glob attempts") from last_err

    # ============== Writer-as-resource contract ==============
    # New uniform write API for ParquetStore subclasses. Replaces the
    # ad-hoc append_staging + manual compact dance.
    #
    # Usage:
    #   with ConsSplits.writer() as w:
    #       w.replace_rows(rows1)   # → fast uncompressed staging write
    #       w.replace_rows(rows2)   # → ditto; routed by partition derivation
    #       # if a partition's staging exceeds WRITER_AUTO_COMPACT_BYTES,
    #       # the writer auto-compacts it (merges live + staging into a
    #       # new compressed live, atomic rename, deletes staging).
    #   # on __exit__: final compact for every touched partition.
    #
    # Invariants:
    #   - At quiescence (writer exited cleanly) every touched partition
    #     contains exactly one file: data.parquet (zstd-compressed live).
    #   - Crash-safe: if killed mid-write, prior live is intact (compact
    #     uses atomic rename), and any orphan staging files are picked
    #     up by the next writer's _gc_orphans() at __enter__.
    #   - Read path: scan() defaults to live-only via the `data.parquet`
    #     glob; pass include_staging=True for real-time accuracy that
    #     also covers in-flight writers.
    #
    # Staging is UNCOMPRESSED (STAGING_COMPRESSION) — compression cost
    # is paid once at compact time, not every append.

    @classmethod
    def _live_kv_metadata(cls, compression_level: int) -> dict[str, str]:
        out: dict[str, str] = {cls.COMPRESSION_LEVEL_META_KEY: str(compression_level)}
        extra = getattr(cls, "_kv_extra", None)
        if extra:
            for k, v in extra.items():
                out[str(k)] = str(v)
        return out

    @classmethod
    def read_live_compression_level(cls, partition_value: str) -> int | None:
        """Return the zstd level the partition's live file was last written at,
        decoded from parquet kv-metadata. None if the file is missing, was
        written before stamping landed, or the stamp can't be parsed."""
        import pyarrow.parquet as pq
        live = cls._live_path(partition_value)
        if not live.exists():
            return None
        try:
            md = pq.read_metadata(str(live)).metadata
        except (OSError, pl.exceptions.ComputeError):
            return None
        if not md:
            return None
        raw = md.get(cls.COMPRESSION_LEVEL_META_KEY.encode())
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    @classmethod
    def recompress_below_canonical_level(cls, *,
                                          min_age_seconds: float = 3600.0) -> dict:
        """Scan every partition's live file; recompress at cls.COMPRESSION_LEVEL
        any whose stamped level is below canonical (or missing the stamp,
        which means a pre-stamping write) AND whose mtime is older than
        `min_age_seconds` (avoids racing an active writer session). Each
        recompress goes through `recompress_live_at_level`, which is OCC-
        guarded against concurrent compactors via the live mtime check.
        Memory-bounded: rewrite is `scan_parquet` → `sink_parquet`
        streaming at row-group granularity, so multi-GB partitions don't
        materialise into RAM.

        Always SKIPS the alphabetically-last partition — by convention
        that's the actively-appended-to one (e.g. current year/month);
        leaving it at the writer's interim level avoids paying L3 cost
        on data that the next compact will re-flatten.

        Returns {"scanned", "promoted", "skipped_recent",
                 "skipped_already_canonical", "skipped_has_staging",
                 "skipped_latest", "skipped_aborted_occ"}."""
        result = {"scanned": 0, "promoted": 0, "skipped_recent": 0,
                          "skipped_already_canonical": 0, "skipped_has_staging": 0,
                          "skipped_latest": 0, "skipped_aborted_occ": 0}
        if not cls.PARQUET_ROOT.exists():
            return result
        cutoff = time.time() - min_age_seconds
        canonical = cls.COMPRESSION_LEVEL
        partition_dirs = sorted([d for d in cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*")
                                                          if d.is_dir()],
                                                          key=lambda p: p.name)
        if not partition_dirs:
            return result
        latest_partition_dir = partition_dirs[-1]
        for d in partition_dirs:
            live = d / cls.LIVE_NAME
            if not live.exists():
                continue
            result["scanned"] += 1
            if d is latest_partition_dir:
                result["skipped_latest"] += 1
                continue
            try:
                mtime = live.stat().st_mtime
            except FileNotFoundError:
                continue
            if mtime > cutoff:
                result["skipped_recent"] += 1
                continue
            # Defer to the writer's __exit__ recompress when pending staging
            # exists — a follow-up compact would otherwise undo our L3 work.
            if next(d.glob(f"*{cls.STAGING_SUFFIX}"), None) is not None:
                result["skipped_has_staging"] += 1
                continue
            partition_value = d.name.split("=", 1)[1]
            current_level = cls.read_live_compression_level(partition_value)
            if current_level == canonical:
                result["skipped_already_canonical"] += 1
                continue
            if cls._recompress_live_at_level(partition_value, canonical):
                result["promoted"] += 1
            else:
                result["skipped_aborted_occ"] += 1
        return result

    @classmethod
    def rebuild_writer(cls) -> "_Writer":
        """Wipe-and-rebuild session resource. Same `replace_rows` interface
        as writer(), but rows accumulate privately in `.replace/` and the
        partition is atomically replaced only at successful __exit__
        (pre-existing public stagings retired to .bad; OCC abort raises;
        exclusive per store — a second concurrent session raises)."""
        return _RebuildWriter(cls)

    @classmethod
    def writer(cls) -> "_Writer":
        """Incremental writer session — the SOLE public write contract for
        non-rebuild paths. Readers see new rows on the next scan after
        `replace_rows()` / `merge_rows()` returns. Each call writes a
        per-job staging file via atomic rename and synchronously promotes
        stagings into the partition's hot file under fcntl.

        Subclasses override the return annotation to `_Writer[<RowType>]`
        for typed `w.replace_rows(rows)` / `w.merge_rows(rows)`."""
        return _Writer(cls)

    @classmethod
    def _partition_chunks(cls, df: pl.DataFrame):
        """Yield (partition_value, chunk_df) per row's derived partition.
        Default uses PARTITION_DERIVE_COL + PARTITION_DERIVE_FORMAT
        (strftime) on a Date/Datetime column. Subclasses with non-trivial
        partition schemes can override."""
        if not cls.PARTITION_DERIVE_COL or not cls.PARTITION_DERIVE_FORMAT:
            raise NotImplementedError(
                f"{cls.__name__} must set PARTITION_DERIVE_COL + "
                f"PARTITION_DERIVE_FORMAT (or override _partition_chunks) "
                f"to use the writer() API.")
        col = pl.col(cls.PARTITION_DERIVE_COL)
        labeled = df.with_columns(col.dt.strftime(cls.PARTITION_DERIVE_FORMAT)
                                                          .alias("__partition"))
        for chunk in labeled.partition_by("__partition"):
            pv = chunk["__partition"][0]
            yield pv, chunk.drop("__partition")

    @classmethod
    def _upsert_merge_impl(cls, rows: "Sequence[RowT] | list[dict] | pl.DataFrame",
                          missing_pks: str = "insert") -> dict:
        """Mongo-$set-equivalent write — THE safe verb for any writer that does
        not carry the full row. Column-level contract:

          column PRESENT in the batch -> overwrites stored value, EXPLICIT
                                          NULL INCLUDED ("the API said
                                          sector_code: null")
          column ABSENT from the batch -> stored value kept
          brand-new PKs               -> insert (or skip/raise via missing_pks)

        Dict-record input is grouped by key-set BEFORE DataFrame conversion,
        so one record omitting a field and another explicitly nulling it
        both do what the writer meant — no sentinel needed. Contrast with
        `writer().replace_rows()` (WHOLE-ROW replace at PK dedup, NULLs
        every column the batch doesn't carry — REPLACE_ROWS_NULLING_GUARD).
        Unknown columns bundle into `clutter` on lax stores, else raise.

        Guard: a provided column that is 100% null across a batch of >= 50
        rows is almost always an upstream parser regression nulling a field
        fleet-wide, not intent — warned loudly, never blocked."""
        if not isinstance(rows, pl.DataFrame) and rows and isinstance(rows[0], dict):
            dict_rows = cast(list[dict], list(rows))
            groups: dict[frozenset, list[dict]] = {}
            for r in dict_rows:
                groups.setdefault(frozenset(r.keys()), []).append(r)
            if len(groups) > 1:
                out = {"partitions_touched": 0, "rows_updated": 0, "rows_inserted": 0,
                              "rows_missing": 0, "rows_written": 0}
                for grp in groups.values():
                    res = cls._upsert_merge_impl(grp, missing_pks=missing_pks)
                    for k in out:
                        out[k] += res.get(k, 0)
                return out
        df = rows if isinstance(rows, pl.DataFrame) else pl.DataFrame(rows, infer_schema_length=None)
        extras = [c for c in df.columns if c not in cls.PARQUET_SCHEMA]
        if extras and "clutter" in cls.PARQUET_SCHEMA:
            df = cls._bundle_extras_into_clutter(df, extras)
        if df.height >= 50:
            dead_cols = [c for c in df.columns
                                  if c not in cls.PK_COLUMNS and df[c].null_count() == df.height]
            if dead_cols:
                print(f"[parquet_store] WARNING: {cls.__name__} merge_rows batch of "
                              f"{df.height} rows provides 100%-null column(s) {dead_cols} — "
                              f"these WILL null stored values (provided-column-wins). If the "
                              f"field is merely unavailable, drop the column from the batch.",
                              flush=True)
        df = df.with_columns([pl.col(c).cast(cls.PARQUET_SCHEMA[c]) for c in df.columns if c in cls.PARQUET_SCHEMA])
        return cls._update_columns_impl(df, missing_pks=missing_pks)

    @classmethod
    def _update_columns_impl(cls, partial_df: pl.DataFrame, *,
                                  missing_pks: str = "raise") -> dict:
        """Mongo `findAndModify` for parquet: update specific columns of
        existing rows identified by PK; leave every other column and every
        other row untouched.

        `partial_df` MUST contain:
          - every column in `cls.PK_COLUMNS` (raises ValueError if missing)
          - one or more non-PK columns to overwrite
          - nothing else (raises ValueError on unknown columns)

        Storage is responsible for the read+merge — consumers never see
        existing rows. Per affected partition:
          1. Acquire `.hot.lock` blocking (serializes vs concurrent
             _update_columns_impl and vs compact_and_swap on this partition).
          2. Scan partition sources for rows matching the PKs in this
             chunk (live + hot + per-job stagings, deduped at read).
          3. Left-join existing with partial; coalesce update columns
             (partial wins).
          4. Append merged rows via `_write_staging_atomic`. PK dedup
             at the next promote/compact makes the new rows win.

        `missing_pks` controls what happens when a PK in `partial_df`
        does not exist in any partition:
          - "raise" (default): error with a sample of missing PKs
          - "skip": silently ignore those PKs (returned in `rows_missing`)
          - "insert": insert as new rows with NULL for unprovided cols
             (caveat: requires partial_df to include the partition-derive
             column AND tolerates non-null schema violations only if the
             caller pre-filled them)

        Concurrency caveat: between our read and append for a partition,
        the lock blocks ONLY this partition. Other partitions can be
        updated concurrently. If two callers concurrently call merge_rows
        the same PK on the same partition, the lock serializes them —
        the second call sees the first's row in the hot file (via
        _scan_partition_sources runtime dedup) and merges on top of it.
        Both updates land correctly.

        Returns {"partitions_touched", "rows_updated", "rows_inserted",
                 "rows_missing", "rows_written"}."""
        if partial_df.is_empty():
            return {"partitions_touched": 0, "rows_updated": 0,
                          "rows_inserted": 0, "rows_missing": 0, "rows_written": 0}
        pks = list(cls.PK_COLUMNS)
        if not pks:
            raise RuntimeError(
                f"{cls.__name__}.merge_rows requires PK_COLUMNS to be set; "
                f"this store doesn't declare a PK")
        missing_pk_cols = [pk for pk in pks if pk not in partial_df.columns]
        if missing_pk_cols:
            raise ValueError(
                f"{cls.__name__}.merge_rows: partial_df is missing PK columns "
                f"{missing_pk_cols}. Required PKs: {pks}. Provided columns: "
                f"{partial_df.columns}")
        schema_cols = set(cls.PARQUET_SCHEMA.keys())
        unknown_cols = [c for c in partial_df.columns if c not in schema_cols]
        if unknown_cols:
            raise ValueError(
                f"{cls.__name__}.merge_rows: partial_df has columns not in "
                f"the store schema: {unknown_cols}. Schema columns: "
                f"{sorted(schema_cols)}")
        update_cols = [c for c in partial_df.columns if c not in pks]
        if not update_cols:
            raise ValueError(
                f"{cls.__name__}.merge_rows: partial_df has only PK columns; "
                f"nothing to update")
        n_distinct = partial_df.select(pks).unique().height
        if n_distinct != partial_df.height:
            raise ValueError(
                f"{cls.__name__}.merge_rows: partial_df has duplicate PK rows "
                f"({partial_df.height} rows, only {n_distinct} unique PKs). "
                f"Dedup before calling.")
        if missing_pks not in ("raise", "skip", "insert"):
            raise ValueError(
                f"missing_pks must be 'raise', 'skip', or 'insert'; got {missing_pks!r}")

        if not cls.PARTITION_DERIVE_COL or not cls.PARTITION_DERIVE_FORMAT:
            raise NotImplementedError(
                f"{cls.__name__}.merge_rows requires PARTITION_DERIVE_COL "
                f"and PARTITION_DERIVE_FORMAT (or a custom override)")

        # Two strategies for routing partial rows to partitions:
        #
        # FAST PATH — partial_df already carries the partition-derive column
        # (typical when PARTITION_DERIVE_COL is part of PK, e.g. SecurityMaster
        # has PK = (raw_symbol, date, identity_key) and partitions by `date`).
        # We can compute __pv directly from partial_df without scanning the
        # whole store. Per-partition merge handles existence checking via its
        # OWN scoped semi-join — non-existent PKs naturally produce no-op
        # merges. Saves a full-store scan (was a 33M-row read on SecurityMaster).
        #
        # SLOW PATH — partial_df does NOT carry the partition column. We have
        # to scan the store to find each PK's partition. Same as before.
        partial_has_pcol = cls.PARTITION_DERIVE_COL in partial_df.columns

        if partial_has_pcol:
            # FAST PATH
            found_with_pv = (partial_df
                              .with_columns(pl.col(cls.PARTITION_DERIVE_COL)
                                            .dt.strftime(cls.PARTITION_DERIVE_FORMAT)
                                            .alias("__pv"))
                              .select([*pks, "__pv"]))
            # Missing-PK accounting happens at per-partition merge time; we
            # initialise here and accumulate below.
            n_missing = 0
            missing = pl.DataFrame(schema={p: cls.PARQUET_SCHEMA[p] for p in pks})
        else:
            # SLOW PATH: pre-scan to find which PKs exist + their partitions
            pk_keys_lf = partial_df.select(pks).lazy()
            select_cols = list(dict.fromkeys([*pks, cls.PARTITION_DERIVE_COL]))
            found = (cls._scan_partition_sources()
                              .join(pk_keys_lf, on=pks, how="semi", nulls_equal=True)
                              .select(select_cols)
                              .collect())
            if found.is_empty():
                found_with_pv = pl.DataFrame(schema={**{p: cls.PARQUET_SCHEMA[p] for p in pks},
                                                              "__pv": pl.Utf8})
            else:
                found_with_pv = found.with_columns(
                    pl.col(cls.PARTITION_DERIVE_COL)
                      .dt.strftime(cls.PARTITION_DERIVE_FORMAT).alias("__pv")
                ).select([*pks, "__pv"])
            found_pks = (found.select(pks).unique()
                                      if not found.is_empty()
                                      else pl.DataFrame(schema={p: cls.PARQUET_SCHEMA[p] for p in pks}))
            missing = partial_df.join(found_pks, on=pks, how="anti", nulls_equal=True).select(pks)
            n_missing = missing.height
            if n_missing > 0 and missing_pks == "raise":
                raise ValueError(
                    f"{cls.__name__}.merge_rows: {n_missing} PK row(s) in "
                    f"partial_df don't exist in storage. Sample: "
                    f"{missing.head(3).to_dicts()}. Pass missing_pks='skip' or "
                    f"'insert' to override.")

        partitions_touched = 0
        rows_updated_total = 0
        rows_inserted_total = 0
        rows_written_total = 0
        rows_missing_total_fast = 0
        missing_sample_fast: list[dict] = []

        for pv in found_with_pv.select("__pv").unique().to_series().to_list():
            pv_pks = found_with_pv.filter(pl.col("__pv") == pv).select(pks)
            chunk = partial_df.join(pv_pks, on=pks, how="semi", nulls_equal=True)
            if chunk.is_empty():
                continue
            res = cls._merge_partial_into_partition(pv, chunk, pks, update_cols)
            partitions_touched += 1
            rows_updated_total += res["rows_updated"]
            rows_written_total += res["rows_written"]
            if partial_has_pcol:
                pv_missing = res.get("rows_missing", 0)
                rows_missing_total_fast += pv_missing
                if pv_missing and len(missing_sample_fast) < 3:
                    sample = res.get("missing_sample", [])
                    missing_sample_fast.extend(sample[:3 - len(missing_sample_fast)])

        if partial_has_pcol:
            n_missing = rows_missing_total_fast
            if n_missing > 0 and missing_pks == "raise":
                raise ValueError(
                    f"{cls.__name__}.merge_rows: {n_missing} PK row(s) in "
                    f"partial_df don't exist in storage. Sample: "
                    f"{missing_sample_fast}. Pass missing_pks='skip' or "
                    f"'insert' to override.")

        if n_missing > 0 and missing_pks == "insert":
            # Insert mode: partial_df must include the partition col for
            # new rows (we don't know where else to put them).
            if cls.PARTITION_DERIVE_COL not in partial_df.columns:
                raise ValueError(
                    f"{cls.__name__}.merge_rows(missing_pks='insert') needs "
                    f"partial_df to include the partition column "
                    f"'{cls.PARTITION_DERIVE_COL}' so storage knows where to "
                    f"land new rows ({n_missing} rows without an existing PK).")
            if partial_has_pcol:
                pvs = found_with_pv.select("__pv").unique().to_series().to_list()
                existing_pks = (cls._scan_partition_sources(partition_values=pvs)
                                  .join(partial_df.select(pks).lazy(), on=pks, how="semi", nulls_equal=True)
                                  .select(pks).unique().collect())
                insert_df = partial_df.join(existing_pks, on=pks, how="anti", nulls_equal=True)
            else:
                insert_df = partial_df.join(missing, on=pks, how="semi", nulls_equal=True)
            if not insert_df.is_empty():
                with cls.writer() as w:
                    rows_written_total += w.replace_rows(insert_df)
                rows_inserted_total = insert_df.height

        return {"partitions_touched": partitions_touched,
                      "rows_updated": rows_updated_total,
                      "rows_inserted": rows_inserted_total,
                      "rows_missing": n_missing if missing_pks == "skip" else 0,
                      "rows_written": rows_written_total}

    @classmethod
    def _merge_partial_into_partition(cls, partition_value: str,
                                                                  partial_chunk: pl.DataFrame,
                                                                  pks: list[str],
                                                                  update_cols: list[str]) -> dict:
        """Inner body of merge_rows for a single partition. Holds the
        partition's .hot.lock for the read+merge+write so concurrent
        partial updates on the same partition serialize cleanly."""
        with cls._hold_partition_hot_lock(partition_value):
            pk_keys_lf = partial_chunk.select(pks).lazy()
            existing = (cls._scan_partition_sources(partition_values=[partition_value])
                              .join(pk_keys_lf, on=pks, how="semi", nulls_equal=True)
                              .collect())
            # Track missing PKs (fast path: caller wants per-partition counts).
            rows_missing = partial_chunk.height - existing.height
            missing_sample: list[dict] = []
            if rows_missing > 0:
                # only compute the sample if there were missing rows; cheap.
                existing_pks = existing.select(pks)
                missing_sample = (partial_chunk.join(existing_pks, on=pks, how="anti", nulls_equal=True)
                                                              .select(pks).head(3).to_dicts())
            if existing.is_empty():
                # Race or fast-path miss: nothing to update for this partition.
                return {"rows_updated": 0, "rows_written": 0,
                              "rows_missing": rows_missing,
                              "missing_sample": missing_sample}
            # PROVIDED-COLUMN-WINS semantics, explicit NULLs included: a
            # column PRESENT in the patch overwrites the stored value even
            # when the patch value is null ("the API said sector_code:
            # null"); a column ABSENT from the patch keeps the stored value.
            # Callers control intent by which columns the partial carries —
            # see merge_rows' record-grouping for row-level sparseness.
            patch_renamed = partial_chunk.rename(
                {c: f"{c}__patch" for c in update_cols})
            joined = existing.join(patch_renamed, on=pks, how="left", nulls_equal=True)
            # NO-OP DETECTION via ne_missing (null-aware !=, so value→null
            # and null→value both count as changes): keep only rows where at
            # least one update col actually changes. Without this, a daily
            # "apply full cache" job that re-applies yesterday's values
            # rewrites every partition every run → all partitions dirty →
            # every reader pays full-store dedup until the next compact —
            # the 2026-06-11 fleet-wide CPU storm (SecurityMaster's 52M-row
            # no-op apply).
            changed_predicate = pl.lit(False)
            for c in update_cols:
                changed_predicate = changed_predicate | pl.col(f"{c}__patch").ne_missing(pl.col(c))
            changed = joined.filter(changed_predicate)
            if changed.is_empty():
                return {"rows_updated": 0, "rows_written": 0,
                              "rows_missing": rows_missing,
                              "missing_sample": missing_sample}
            merged = (changed
                          .with_columns([pl.col(f"{c}__patch").alias(c)
                                                                for c in update_cols])
                          .drop([f"{c}__patch" for c in update_cols])
                          .select(list(cls.PARQUET_SCHEMA.keys())))
            rows_written = cls._write_staging_atomic(partition_value, merged,
                                                                                                  strict=False, nulling_guard=False)
            return {"rows_updated": merged.height, "rows_written": rows_written,
                          "rows_missing": rows_missing,
                          "missing_sample": missing_sample}

    @classmethod
    def _write_staging_uncompressed(cls, partition_value: str,
                                                                          df: pl.DataFrame) -> tuple[Path, int]:
        """REPLACE-session staging write (the only caller is _Writer.append
        in REPLACE mode). Lands in the partition's private `.replace/`
        directory — invisible to every partition-dir glob — via the same
        tmp -> atomic-rename discipline as append writes, so a visible
        rebuild file is always complete. Returns (path, bytes)."""
        df = cls.coerce_to_schema(df)
        df = df.sort(list(cls.SORT_COLUMNS))
        out = cls._new_staging_path(partition_value, replace_session=True)
        tmp = out.with_suffix(".tmp")
        df.write_parquet(str(tmp), compression=cls.STAGING_COMPRESSION,
                                          row_group_size=cls.ROW_GROUP_SIZE,
                                          statistics=False)
        os.replace(tmp, out)
        return out, os.path.getsize(out)

    @classmethod
    def _compact_and_swap(cls, partition_value: str,
                                          compression_level: int | None = None,
                                          blocking_lock: bool = True) -> dict:
        """Merge existing live + all staging for the partition into one
        compressed live file, atomic-rename, delete staging.

        compression_level: override `cls.COMPRESSION_LEVEL` for this write
        only. Callers (the Writer) pass a lighter level during a busy
        session and the default level on the final __exit__ compact.

        Fast path: when staging's first PK column disjoint from live's,
        skips the unique() step entirely — pure scan→sort→sink_parquet
        streaming. See `_compact_no_overlap_possible`.

        Slow path (PK overlap → real dedup needed): also streams via
        sink_parquet. Sorted by (PK..., __src_idx) so within each PK
        group rows are ordered by source-arrival; `unique(keep="last")`
        then preserves staging-wins-on-collision semantics. The
        previously-used `maintain_order=True` was what forced
        full-result materialisation; dropping it lets the streaming
        engine handle the unique reduction at row-group granularity.

        Returns {"partition", "rows", "staging_files_merged"}."""
        d = cls._partition_dir(partition_value)
        if not d.exists():
            return {"partition": partition_value, "rows": 0,
                          "staging_files_merged": 0, "staging_files_corrupt": 0}
        # Drop any leftover compaction tmps from a previously-killed compact.
        cls._gc_orphan_compact_tmps()
        # Re-entrancy: if THIS thread already holds the partition's hot
        # lock (merge_rows → staging write → cold-pack), run the
        # locked body directly — flock on a second fd would deadlock
        # against our own thread.
        if cls._hot_lock_key(partition_value) in _held_hot_lock_keys():
            return cls._compact_and_swap_locked(partition_value, compression_level)
        # Hold the partition's .hot.lock for the duration of compact so a
        # concurrent _try_promote_stagings_to_hot can't snapshot-out our
        # in-progress merge and lose writes. Blocking acquire for the
        # maintenance paths; blocking_lock=False callers (opportunistic
        # packs) skip when busy — the hourly sweep catches up.
        if blocking_lock:
            with cls._hold_partition_hot_lock(partition_value):
                return cls._compact_and_swap_locked(partition_value, compression_level)
        with cls._try_hold_partition_hot_lock(partition_value) as got_lock:
            if not got_lock:
                return {"partition": partition_value, "rows": 0,
                              "staging_files_merged": 0, "staging_files_corrupt": 0,
                              "aborted": "hot.lock busy (non-blocking caller)"}
            return cls._compact_and_swap_locked(partition_value, compression_level)

    @classmethod
    def _hot_lock_key(cls, partition_value: str) -> str:
        return f"{cls.PARQUET_ROOT}|{partition_value}"

    @classmethod
    @contextlib.contextmanager
    def _try_hold_partition_hot_lock(cls, partition_value: str):
        """Non-blocking acquire of <partition>/.hot.lock. Yields True when
        held, False when another promote/compact owns it."""
        import fcntl
        d = cls._partition_dir(partition_value)
        d.mkdir(parents=True, exist_ok=True)
        lockf = open(str(d / ".hot.lock"), "w")
        got = False
        key = cls._hot_lock_key(partition_value)
        try:
            try:
                fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                _held_hot_lock_keys().add(key)
            except BlockingIOError:
                pass
            try:
                yield got
            finally:
                if got:
                    _held_hot_lock_keys().discard(key)
                    try: fcntl.flock(lockf, fcntl.LOCK_UN)
                    except (OSError, ValueError): pass
        finally:
            lockf.close()

    @classmethod
    @contextlib.contextmanager
    def _hold_partition_hot_lock(cls, partition_value: str):
        """Blocking acquire of <partition>/.hot.lock. Used by compact to
        serialize against promote in `_try_promote_stagings_to_hot`.
        Registers the held key in thread-local `_HELD_HOT_LOCKS` so
        nested code paths (e.g. merge_rows' staging write triggering
        a cold-partition pack) detect re-entrancy instead of flock-
        deadlocking against their own thread on a second fd."""
        import fcntl
        d = cls._partition_dir(partition_value)
        d.mkdir(parents=True, exist_ok=True)
        lockf = open(str(d / ".hot.lock"), "w")
        key = cls._hot_lock_key(partition_value)
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX)
            _held_hot_lock_keys().add(key)
            try:
                yield
            finally:
                _held_hot_lock_keys().discard(key)
                try: fcntl.flock(lockf, fcntl.LOCK_UN)
                except (OSError, ValueError): pass
        finally:
            lockf.close()

    @classmethod
    def _ordered_staging_sources_in_partition(cls, d: Path) -> list[Path]:
        """Canonical ordering of a partition's staging sources for any
        dedup-aware merge (compact / replace / scan).

        Order is `[hot, *per_job_sorted_by_mtime_ascending]`. Combined
        with a leading `live` (where applicable), this gives the global
        ordering `[live, hot, per_job_by_mtime]` that every merge step
        uses with `unique(keep="last")` so the NEWEST source wins.

        Why explicit: `sorted(d.glob(...))` sorts alphabetically, which
        puts `data.hot.staging.tmp` AFTER timestamped per-job stagings
        (`data.<jobid>.staging.tmp`, where `<jobid>` is a digit-leading
        process id). Alphabetic order makes `keep="last"` pick the HOT
        file, silently overwriting newer per-job writes — the bug
        observed in compact + replace before this helper existed."""
        hot = d / cls.HOT_NAME
        per_job = [p for p in d.glob(f"*{cls.STAGING_SUFFIX}")
                          if p.name != cls.HOT_NAME]
        per_job.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
        return ([hot] if hot.exists() else []) + per_job

    @classmethod
    def _compact_and_swap_locked(cls, partition_value: str,
                                  compression_level: int | None = None) -> dict:
        """Inner body of _compact_and_swap, run under .hot.lock."""
        d = cls._partition_dir(partition_value)
        all_staging = cls._ordered_staging_sources_in_partition(d)
        # Filter out unreadable staging files (e.g., the rare case where
        # the writer process was killed mid-write and the parquet footer
        # is missing). These get logged + skipped — they'd otherwise
        # fail the whole compact. The corrupt file stays on disk (we
        # don't delete it: the operator may want to inspect / re-mine).
        staging: list[Path] = []
        corrupt: list[Path] = []
        now = time.time()
        for p in all_staging:
            try:
                pl.scan_parquet(str(p)).collect_schema()
                staging.append(p)
            except pl.exceptions.ComputeError:
                # Parquet-level read failure (no footer / bad magic). Two
                # possible causes: genuine corruption from a killed writer,
                # OR an IN-FLIGHT non-atomic write whose footer just isn't
                # there YET. Renaming an in-flight file is catastrophic-
                # silent: rename doesn't affect the writer's open fd, so it
                # finishes writing into the .bad name and its rows vanish
                # from the pipeline (root cause of the 2,797-row
                # MSec13fAggregates loss, 2026-06-12). AGE GUARD: only
                # quarantine when the file is old enough that no writer can
                # still be mid-write; younger ones are skipped this round
                # (they're excluded from the merge either way) and
                # re-checked next compact. We do NOT catch OSError /
                # PermissionError / FileNotFoundError — those are operator
                # / race-condition issues and should propagate.
                try:
                    age = now - p.stat().st_mtime
                except OSError:
                    continue
                if age >= cls.CORRUPT_QUARANTINE_MIN_AGE_SECONDS:
                    corrupt.append(p)
        if corrupt:
            for p in corrupt:
                bad = p.with_name(p.name + ".bad")
                if not bad.exists():
                    p.rename(bad)
            print(f"[parquet_store] WARN {cls.__name__} {partition_value}: "
                          f"marked {len(corrupt)} corrupt staging file(s) as .bad "
                          f"(unreadable + older than "
                          f"{cls.CORRUPT_QUARANTINE_MIN_AGE_SECONDS:.0f}s): "
                          f"{[p.name for p in corrupt[:3]]}{'...' if len(corrupt)>3 else ''}",
                          flush=True)
        live = d / cls.LIVE_NAME
        if not staging and not live.exists():
            # Stale marker from a crash between _mark_partition_dirty and the
            # staging-rename in _write_staging_atomic. Clear it so the next
            # _compact_all doesn't keep re-entering this dead end forever.
            cls._clear_dirty_marker_if_clean(partition_value)
            return {"partition": partition_value, "rows": 0,
                          "staging_files_merged": 0, "staging_files_corrupt": len(corrupt)}
        if not staging:
            # Same stale-marker case but with an existing live: clear too.
            cls._clear_dirty_marker_if_clean(partition_value)
            return {"partition": partition_value,
                          "rows": pl.scan_parquet(str(live)).select(pl.len()).collect().item(),
                          "staging_files_merged": 0, "staging_files_corrupt": len(corrupt)}
        live_mtime_before_ns = live.stat().st_mtime_ns if live.exists() else 0
        sources: list[str] = []
        if live.exists():
            sources.append(str(live))
        sources.extend(str(p) for p in staging)
        # Resolve compression level: caller can pass a lighter level for
        # interim compacts during a busy writer session (re-compacted at
        # the higher default level on __exit__'s final compact).
        clevel = (compression_level
                          if compression_level is not None
                          else cls.COMPRESSION_LEVEL)
        # Include thread id so concurrent compacts in one process can't
        # collide on the same tmp path.
        tmp = d / f"{cls.LIVE_NAME}.tmp.{os.getpid()}.{threading.get_ident()}.compact"
        # FAST PATH: if no first-PK-column overlap between staging and
        # live, no row in staging can dedup-replace any row in live, so
        # we skip the in-memory unique() step and use polars' streaming
        # sink_parquet — bounded memory at row-group granularity.
        kv_meta = cls._live_kv_metadata(clevel)
        if cls._compact_no_overlap_possible(live, staging):
            (cls._scan_parquet_declared(sources)
                  .sort(list(cls.SORT_COLUMNS))
                  .sink_parquet(str(tmp), compression=cls.COMPRESSION,
                                                compression_level=clevel,
                                                row_group_size=cls.ROW_GROUP_SIZE,
                                                statistics=True, metadata=kv_meta))
            merged_rows = pl.scan_parquet(str(tmp)).select(pl.len()).collect().item()
        else:
            src_to_idx = {src: i for i, src in enumerate(sources)}
            (cls._scan_parquet_declared(sources, include_file_paths="__src_path")
                  .with_columns(pl.col("__src_path")
                                              .replace_strict(src_to_idx, return_dtype=pl.Int32)
                                              .alias("__src_idx"))
                  .sort([*cls.PK_COLUMNS, "__src_idx"])
                  .unique(subset=list(cls.PK_COLUMNS), keep="last",
                                  maintain_order=False)
                  .drop("__src_path", "__src_idx")
                  .sort(list(cls.SORT_COLUMNS))
                  .sink_parquet(str(tmp), compression=cls.COMPRESSION,
                                                  compression_level=clevel,
                                                  row_group_size=cls.ROW_GROUP_SIZE,
                                                  statistics=True, metadata=kv_meta))
            merged_rows = pl.scan_parquet(str(tmp)).select(pl.len()).collect().item()
        if live.exists() and live.stat().st_mtime_ns != live_mtime_before_ns:
            tmp.unlink(missing_ok=True)
            return {"partition": partition_value, "rows": 0,
                          "staging_files_merged": 0,
                          "staging_files_corrupt": len(corrupt),
                          "aborted": (f"live mtime changed mid-compact "
                                                  f"(was {live_mtime_before_ns}, now "
                                                  f"{live.stat().st_mtime_ns}) — concurrent "
                                                  "compactor; staging preserved for next pass")}
        os.replace(tmp, live)
        for s in staging:
            s.unlink(missing_ok=True)
        cls._invalidate_staging_cache(partition_value)
        cls._clear_dirty_marker_if_clean(partition_value)
        return {"partition": partition_value, "rows": merged_rows,
                      "staging_files_merged": len(staging),
                      "staging_files_corrupt": len(corrupt)}

    @classmethod
    def _compact_no_overlap_possible(cls, live: Path, staging: list[Path]) -> bool:
        """Cheap sufficiency check: if NO PK collision is possible across
        all source files (live + every staging file), the streaming fast
        path is safe. Otherwise we must take the unique() materialisation
        path.

        Two collision sources to rule out:
          1. Staging-vs-live: any first-PK value present in any staging
              file is also present in live → real cross-source dedup needed.
          2. Staging-vs-staging: two or more staging files share a first-PK
              value → dedup needed even with no live (multi-writer collision
              within a single session can plant the SAME row in two staging
              files; without this check, the fast path persists the dup into
              live and PK uniqueness silently degrades — observed as 17K
              identical-row pairs in EodNewsSignals 2026-06-09).

        Returns True if both checks pass (no overlap, safe to skip unique).
        False is the safe default — if the check itself errors out, we fall
        back to the unique() path."""
        if not staging:
            return True
        # PK-less store: no concept of "dup" → fast path is always safe
        # (concat + sort by SORT_COLUMNS, no unique pass needed).
        if not cls.PK_COLUMNS:
            return True
        first_pk = cls.PK_COLUMNS[0]
        try:
            # Per-staging-file first-PK key sets. Cheap because only one
            # column scanned + unique'd per file (small in practice).
            per_file_keys: list[set] = []
            for p in staging:
                ks = set(pl.scan_parquet(str(p)).select(first_pk).unique()
                                  .collect().get_column(first_pk).to_list())
                # If two staging files have ANY key in common, the merged
                # set can have duplicates → fall back to unique() path.
                for prior in per_file_keys:
                    if ks & prior:
                        return False
                per_file_keys.append(ks)
            if not live.exists():
                return True
            staging_keys: set = set().union(*per_file_keys) if per_file_keys else set()
            if not staging_keys:
                return True
            # Pushdown via .filter() avoids materialising the live column.
            collide = (pl.scan_parquet(str(live))
                                  .select(first_pk)
                                  .filter(pl.col(first_pk).is_in(list(staging_keys)))
                                  .head(1).collect())
            return collide.is_empty()
        except (OSError, pl.exceptions.PolarsError):
            return False

    @classmethod
    def _recompress_live_at_level(cls, partition_value: str,
                                                          compression_level: int) -> bool:
        """Rewrite an existing live file at the given zstd level. Atomic via
        tmp + rename + OCC mtime guard against concurrent compactors.

        Used by `_Writer.__exit__` to lift partitions whose only compacts
        during the session were the cheap interim ones (`INTERIM_COMPRESSION_LEVEL`)
        up to the store's canonical `COMPRESSION_LEVEL`. Returns True if
        the live was rewritten, False if there was no live or another
        writer is mid-compact and OCC aborted us."""
        live = cls._live_path(partition_value)
        if not live.exists():
            return False
        mtime_before_ns = live.stat().st_mtime_ns
        tmp = live.with_name(f"{cls.LIVE_NAME}.tmp.{os.getpid()}."
                                                  f"{threading.get_ident()}.recompress")
        (pl.scan_parquet(str(live))
              .sink_parquet(str(tmp), compression=cls.COMPRESSION,
                                          compression_level=compression_level,
                                          row_group_size=cls.ROW_GROUP_SIZE,
                                          statistics=True,
                                          metadata=cls._live_kv_metadata(compression_level)))
        if live.stat().st_mtime_ns != mtime_before_ns:
            tmp.unlink(missing_ok=True)
            return False
        os.replace(tmp, live)
        return True

    # Number of trailing partitions treated as the write-hot tail.
    # 2 = the latest AND the one before it: around a month boundary the
    # prior month still receives late writes (corrections, T+1 data).
    # Writes INSIDE the tail use the cheap path (staging + threshold
    # promote + hourly compact). Writes OUTSIDE it ("cold" partitions)
    # pack immediately — writer pays (see _write_staging_atomic).
    # Write-hot window: a partition is HOT iff its value is >= the value
    # derived from (today - HOT_TAIL_LOOKBACK_DAYS). Calendar-anchored, not
    # newest-N-on-disk, because:
    #   * newest-N breaks on future-dated partitions — one outlier 2030 row
    #     (or expiry-keyed stores like m_options_contracts) shifts the real
    #     current month out of the tail
    #   * activity-based detection would whitelist exactly the abuse this
    #     exists to stop (a job hammering historical partitions becomes
    #     "most active" and exempts itself from writer-pays)
    # Future partition values are >= the cutoff by construction → hot, which
    # matches reality for expiry-keyed stores: live/future expiries receive
    # legitimate daily writes; long-expired months are settled history.
    # Lexicographic compare is chronological for %Y / %Y-%m / %Y-%m-%d.
    # Non-date partition values (e.g. single-partition "all") compare above
    # any date string → always hot → hourly cadence, which is correct.
    # MONTH arithmetic, not a day-count lookback: N days formatted to month
    # granularity wobbles between 2 and 3 hot months depending on
    # day-of-month (62d from Jun-12 reaches Apr-11 → Apr+May+Jun hot).
    # Month-floor minus (N-1) months is always exactly N calendar months.
    HOT_TAIL_MONTHS: ClassVar[int] = 2

    @classmethod
    def _hot_tail_cutoff_partition_value(cls, today: "_dt.date | None" = None) -> str | None:
        if not cls.PARTITION_KEY or not cls.PARTITION_DERIVE_FORMAT:
            return None
        if today is None:
            from agentoon.planner._compat import get_current_est
            today = get_current_est().date()
        cutoff = today.replace(day=1)
        for _ in range(cls.HOT_TAIL_MONTHS - 1):
            cutoff = (cutoff - _dt.timedelta(days=1)).replace(day=1)
        return cutoff.strftime(cls.PARTITION_DERIVE_FORMAT)

    @classmethod
    def _partition_is_write_hot(cls, partition_value: str) -> bool:
        cutoff = cls._hot_tail_cutoff_partition_value()
        return cutoff is None or partition_value >= cutoff

    @classmethod
    def compact_partition(cls, partition_value: str,
                                                compression_level: int | None = None) -> dict:
        """PUBLIC — fold ONE partition's hot + staging files into live.

        Use this when you specifically want to compact a single
        partition (parallel batch tools, one-shot migrations, ad-hoc
        cleanup). For routine maintenance, prefer `compact()` which
        sweeps every dirty partition for the store in one call.

        Returns the same per-partition result dict as a single iteration
        of `compact()`: {"partition", "rows", "staging_files_merged", ...}.

        Concurrency: takes the partition's `.hot.lock` blocking. OCC
        mtime guard on the final atomic rename."""
        return cls._compact_and_swap(partition_value,
                                                        compression_level=compression_level)

    @classmethod
    def compact(cls, compression_level: int | None = None) -> dict:
        """PUBLIC — fold every dirty partition's hot + staging files into
        a fresh live file, atomically. Cheap when nothing is dirty: the
        `.dirty/` manifest is an O(1) listdir, so calling `compact()` on
        a clean store costs ~1 syscall. That's why the hourly maintenance
        sweep can unconditionally call `compact()` on every store.

        Concurrency: each partition's compact takes its own `.hot.lock`
        blocking, serializing against `_try_promote_stagings_to_hot`. The
        promoter is non-blocking — a writer mid-promote during our compact
        leaves its per-job staging on disk for the next promote round.
        No data is ever lost.

        Returns {"dirty_partitions": N, "results": [per-partition dicts]}.
        Equivalent to the underscored `_compact_all` (kept as an alias
        for internal callers)."""
        return cls._compact_all(compression_level=compression_level)

    @classmethod
    def _compact_all(cls, compression_level: int | None = None) -> dict:
        """INTERNAL — driven by `_Writer` (APPEND mode interim + exit).
        Scans every partition under PARQUET_ROOT; for any partition with
        unmerged staging, runs `_compact_and_swap` on it (atomic merge
        live + staging into new live via rename).

        Returns {"dirty_partitions", "results"}."""
        if not cls.PARQUET_ROOT.exists():
            return {"dirty_partitions": 0, "results": []}
        cls._gc_orphan_compact_tmps()
        # Source-of-truth: .dirty/ manifest. Frozen partitions are skipped
        # in O(1) per partition (just a listdir of .dirty/, not a glob of
        # every partition dir). If the manifest is empty, fall back to
        # globbing once — covers stale-marker / pre-manifest data.
        dirty: list[str] = cls._dirty_partitions()
        if not dirty:
            for d in cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*"):
                if not d.is_dir():
                    continue
                if next(d.glob(f"*{cls.STAGING_SUFFIX}"), None) is not None:
                    pv = d.name.split("=", 1)[1]
                    dirty.append(pv)
                    cls._mark_partition_dirty(pv)
        results: list[dict] = []
        for pv in dirty:
            results.append(cls._compact_and_swap(pv, compression_level=compression_level))
            # Memory pressure mitigation between partitions:
            # `gc.collect()` releases polars Python wrappers so their Rust
            # buffer pool can be reclaimed; the sleep gives the OS time to
            # actually reclaim before the next partition's sort/unique
            # builds peak memory again. Without this, compacting many
            # dirty partitions back-to-back climbs RAM without dropping
            # between iterations — observed as JetSam OOM kills during
            # the hourly maintenance sweep on macOS.
            import gc
            gc.collect()
            time.sleep(0.5)
        staging_merged_total = sum(r.get("staging_files_merged", 0) for r in results)
        return {"dirty_partitions": len(dirty), "results": results,
                      "staging_files_merged_total": staging_merged_total}

    @classmethod
    def _compact_all_replace(cls, touched_partitions: set[str]) -> dict:
        """INTERNAL — REPLACE-mode exit compaction. For each partition the
        writer touched, build a NEW live file from staging only (ignoring
        any existing live), atomic-rename to replace prior live, delete
        old live + staging. Partitions NOT in `touched_partitions` are
        left untouched — caller's responsibility to wipe everything if
        they wanted that.

        WARNING: any rows that existed in `touched_partitions` before the
        writer ran are DROPPED. The caller opened a `rebuild_writer()`,
        so this is the documented behavior."""
        if not cls.PARQUET_ROOT.exists():
            return {"replaced_partitions": 0, "results": []}
        cls._gc_orphan_compact_tmps()
        results: list[dict] = []
        for pv in sorted(touched_partitions):
            results.append(cls._replace_partition_from_staging(pv))
        return {"replaced_partitions": len(touched_partitions), "results": results}

    ORPHAN_TMP_MIN_AGE_S: ClassVar[float] = 120.0

    # Quarantined .bad files stay in their partition dir this long before
    # the hourly sweep moves them to TRASH_DIR — a 1-day operator recovery
    # window in case a quarantine caught real data.
    BAD_FILE_SWEEP_MIN_AGE_SECONDS: ClassVar[float] = 86_400.0

    # An unreadable staging must be at least this old before compact
    # quarantines it as corrupt — younger ones may be in-flight non-atomic
    # writes whose footer isn't there yet (renaming those silently loses
    # the write: the writer's fd follows the rename and its finished rows
    # end up in .bad).
    CORRUPT_QUARANTINE_MIN_AGE_SECONDS: ClassVar[float] = 600.0

    # Project trash. NOT macOS ~/.Trash: that dir is TCC-protected, so
    # terminal tools (and Claude) can't read swept files back for
    # verification/recovery — observed 2026-06-12 when 2,797 quarantined
    # MSec13fAggregates rows needed checking against live and ~/.Trash
    # was unreadable. ~/data/trash is plain-filesystem and inspectable.
    TRASH_DIR: ClassVar[Path] = Path(os.path.expanduser("~/data/trash"))

    SOURCE_PATH_XATTR: ClassVar[str] = "com.parquet.source_path"

    @classmethod
    def sweep_bad_files_to_trash(cls) -> int:
        """Move every `*.bad` file under PARQUET_ROOT to `TRASH_DIR`
        (~/data/trash — readable by tooling, unlike TCC-protected
        ~/.Trash). Provenance is recorded two ways:

          1. **Filename in trash** encodes `<Store>__<partition>__<original>`
             so it's identifiable in the Trash window without opening it.
          2. **`com.parquet.source_path` xattr** holds the ABSOLUTE original
             path. Read it back to restore programmatically:
                 `xattr -p com.parquet.source_path <trashed>`
             then `mv` the file back.

        Files arrive here from two sources:
          * `_compact_and_swap` quarantining corrupt staging (truncated
             parquet footer from a killed mid-write writer).
          * `_Writer._quarantine_orphan_staging` quarantining orphan staging
             at REPLACE-writer enter (prior writer died before exit).

        AGE GATE: only files older than BAD_FILE_SWEEP_MIN_AGE_SECONDS
        (1 day) are moved. Quarantined files can contain real rows from a
        writer that was wrongly interrupted (observed 2026-06-12: 168
        healthy m_stock_history stagings quarantined by the over-broad
        pre-fix REPLACE-enter sweep — 28.4M valid rows). Keeping them on
        disk next to their partition for a day gives the operator a
        recovery window with full context before they leave the store dir.

        Returns count moved. Hourly maintenance job sweeps every store."""
        import subprocess
        if not cls.PARQUET_ROOT.exists():
            return 0
        trash_root = cls.TRASH_DIR
        trash_root.mkdir(parents=True, exist_ok=True)
        from agentoon.planner._compat import get_current_est
        ts = get_current_est().strftime("%Y%m%d_%H%M%S")
        min_age_cutoff = time.time() - cls.BAD_FILE_SWEEP_MIN_AGE_SECONDS
        n = 0
        for d in cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*"):
            if not d.is_dir():
                continue
            partition_val = d.name.split("=", 1)[1]
            for bad in [*d.glob("*.bad"), *d.glob(".*.bad")]:
                try:
                    if bad.stat().st_mtime > min_age_cutoff:
                        continue
                except OSError:
                    continue
                original_abs = str(bad.resolve())
                dst_name = f"{cls.__name__}__{partition_val}__{bad.name}.{ts}.{n}"
                dst = trash_root / dst_name
                try:
                    subprocess.run(
                        ["xattr", "-w", cls.SOURCE_PATH_XATTR, original_abs, str(bad)],
                        capture_output=True, timeout=5, check=False)
                    bad.rename(dst)
                    n += 1
                except OSError:
                    pass
        return n

    @classmethod
    def read_trashed_source_path(cls, trashed_file: Path | str) -> str | None:
        """Read the `com.parquet.source_path` xattr from a file previously
        swept to Trash by `sweep_bad_files_to_trash`. Returns the absolute
        path the file was at before being trashed (so you can `mv` it back),
        or None if the xattr is missing."""
        import subprocess
        try:
            r = subprocess.run(
                ["xattr", "-p", cls.SOURCE_PATH_XATTR, str(trashed_file)],
                capture_output=True, text=True, timeout=5)
            if r.returncode != 0:
                return None
            return r.stdout.strip() or None
        except (subprocess.TimeoutExpired, OSError):
            return None

    @classmethod
    def _gc_orphan_compact_tmps(cls) -> int:
        """Delete leftover `data.parquet.tmp.*` files from compactions
        that died before their atomic rename. The compact's inputs
        (old live + staging files) are still on disk, so the next
        compact reproduces exactly the same merged result — these
        partial files are safe to drop. Returns count deleted.

        IMPORTANT: only deletes tmps older than ORPHAN_TMP_MIN_AGE_S.
        Tmps newer than that are presumed to be ACTIVELY WRITTEN by
        another process or thread (a concurrent writer, or a bg
        compactor in a different process). Deleting an in-flight tmp
        causes the producer's `os.replace(tmp, live)` to fail with
        FileNotFoundError — exactly the failure mode that crashed the
        first 5m async mine when a smoke-test process opened a writer
        on the same store. 120s gives a slow compact plenty of headroom
        while still cleaning up genuine orphans on the next run.

        Staging files are NEVER deleted by this method: they are the
        only persisted record of mined data until compaction lands.
        If a staging write itself was killed mid-stream and left a
        corrupt staging file, compaction will skip it gracefully
        (see _compact_and_swap)."""
        if not cls.PARQUET_ROOT.exists():
            return 0
        cutoff = time.time() - cls.ORPHAN_TMP_MIN_AGE_S
        n = 0
        for d in cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*"):
            if not d.is_dir():
                continue
            for orphan in d.glob(f"{cls.LIVE_NAME}.tmp.*"):
                try:
                    if orphan.stat().st_mtime > cutoff:
                        continue
                    orphan.unlink(missing_ok=True)
                    n += 1
                except FileNotFoundError:
                    pass  # raced with another GC; harmless
        return n

    COMPACT_CHUNK_FILES: ClassVar[int] = 200

    @classmethod
    def _compact_partition(cls, partition_value: str) -> dict:
        """Compatibility shim — delegates to `_compact_and_swap`, which holds
        the partition's `.hot.lock` for the duration of the merge so a
        concurrent `_try_promote_stagings_to_hot` can't snapshot-out our
        sources and lose writes. Kept as an alias for tools/ + miner/tasks.py
        callers (BHist/BDefinition)."""
        return cls._compact_and_swap(partition_value)

    @classmethod
    def _clear_stagings(cls) -> int:
        if not cls.PARQUET_ROOT.exists():
            return 0
        n = 0
        for d in cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*"):
            if not d.is_dir():
                continue
            partition_value = d.name.split("=", 1)[1]
            n_before = n
            for s in d.glob(f"*{cls.STAGING_SUFFIX}"):
                s.unlink(missing_ok=True)
                n += 1
            if n != n_before:
                cls._invalidate_staging_cache(partition_value)
        return n

    @classmethod
    def _write_partition(cls, partition_value: str, df: pl.DataFrame,
                        strict: bool = True) -> Path:
        """One-shot replacement of an entire partition's live file. For
        one-shot migrations only — NOT safe under concurrent writers/
        compactors (does not respect the OCC mtime check). Validates shape
        unless strict=False.

        PK dedup encapsulated here: if `cls.PK_COLUMNS` is set, the input
        df is collapsed to PK uniqueness (`keep="last"`) before write. The
        whole point of a ParquetStore is that the storage layer owns PK
        uniqueness; drain/migration scripts that build df from raw vendor
        rows should NOT need their own .unique() call before invoking this
        — and historically not doing it has produced silent dupes (see
        n_earnings_calendar/sec_share_class_pit 2026-06 incidents)."""
        if df.is_empty():
            return cls._live_path(partition_value)
        df = cls.coerce_to_schema(df, strict=strict)
        if cls.PK_COLUMNS:
            df = df.unique(subset=list(cls.PK_COLUMNS), keep="last",
                              maintain_order=False)
        d = cls._partition_dir(partition_value)
        d.mkdir(parents=True, exist_ok=True)
        live = d / cls.LIVE_NAME
        tmp = d / f"{cls.LIVE_NAME}.tmp.{os.getpid()}"
        df.sort(list(cls.SORT_COLUMNS)).write_parquet(
            str(tmp), compression=cls.COMPRESSION,
            compression_level=cls.COMPRESSION_LEVEL,
            row_group_size=cls.ROW_GROUP_SIZE, statistics=True,
            metadata=cls._live_kv_metadata(cls.COMPRESSION_LEVEL))
        os.replace(tmp, live)
        return live

    @classmethod
    def _replace_partition_from_staging(cls, partition_value: str) -> dict:
        """Atomic partition replacement from staging files ONLY (existing
        live is IGNORED, then atomically overwritten). Use this when a
        caller wants a "wipe-and-rebuild" semantic without an upfront
        delete: stage all the new rows, then call this to swap them in
        and drop the prior live in one atomic step.

        Crash-safety: the prior live persists until os.replace runs. If
        the process dies mid-write, the prior live + staging files both
        survive — a subsequent compact_partition would merge them
        (incremental semantics), which is recoverable.

        Returns same shape as compact_partition. No-op (returns rows=0)
        if no staging files are present."""
        d = cls._partition_dir(partition_value)
        if not d.exists():
            return {"partition": partition_value, "rows": 0,
                          "staging_files_merged": 0, "iterations": 0}
        bare_tmp = d / f"{cls.LIVE_NAME}.tmp"
        if bare_tmp.exists():
            bare_tmp.unlink(missing_ok=True)
        for orphan in d.glob(f"{cls.LIVE_NAME}.tmp.*"):
            orphan.unlink(missing_ok=True)
        # REPLACE exit consumes ONLY the private `.replace/` directory; any
        # stray append stagings / hot in the partition are left for the
        # normal compact path (they're a concurrent APPEND writer's data —
        # folding them into a wipe-and-rebuild would be wrong both ways).
        rd = d / cls.REPLACE_DIR_NAME
        staging_files = (sorted([p for p in rd.glob("*.parquet")],
                                              key=lambda p: (p.stat().st_mtime_ns, p.name))
                                  if rd.is_dir() else [])
        if not staging_files:
            return {"partition": partition_value, "rows": 0,
                          "staging_files_merged": 0, "iterations": 0}
        # WIPE SEMANTICS: snapshot any PUBLIC append stagings + hot now; they
        # predate the rebuild (or belong to a forbidden concurrent appender)
        # and must NOT survive the commit — leaving them visible resurrects
        # pre-wipe rows via reader dedup / the next compact. Retired to .bad
        # (age-gated sweep) after the rename, never silently deleted.
        pre_existing_public = list(d.glob(f"*{cls.STAGING_SUFFIX}"))
        live = d / cls.LIVE_NAME
        # OCC guard: snapshot the prior live's mtime so we can detect a
        # concurrent compactor/replacer that might have rewritten live
        # between our read of `staging_files` and the final atomic rename.
        # If live changed under us, we abort and leave staging in place —
        # the next REPLACE call (or a compact) picks up where we left off.
        live_mtime_before_ns = live.stat().st_mtime_ns if live.exists() else 0
        sources = [str(p) for p in staging_files]
        src_to_idx = {src: i for i, src in enumerate(sources)}
        merged = (cls._scan_parquet_declared(sources, include_file_paths="__src_path")
                              .with_columns(pl.col("__src_path")
                                                  .replace_strict(src_to_idx, return_dtype=pl.Int32)
                                                  .alias("__src_idx"))
                              .sort("__src_idx")
                              .unique(subset=list(cls.PK_COLUMNS), keep="last",
                                              maintain_order=True)
                              .drop("__src_path", "__src_idx")
                              .sort(list(cls.SORT_COLUMNS))
                              .collect())
        tmp = d / f"{cls.LIVE_NAME}.tmp.{os.getpid()}.replace"
        merged.write_parquet(str(tmp), compression=cls.COMPRESSION,
                                          compression_level=cls.COMPRESSION_LEVEL,
                                          row_group_size=cls.ROW_GROUP_SIZE, statistics=True,
                                          metadata=cls._live_kv_metadata(cls.COMPRESSION_LEVEL))
        # OCC: if live changed under us between the snapshot and now,
        # someone else rewrote it. Abort and leave staging on disk so the
        # next pass can incorporate both their changes and ours.
        if live.exists() and live.stat().st_mtime_ns != live_mtime_before_ns:
            tmp.unlink(missing_ok=True)
            return {"partition": partition_value, "rows": 0,
                          "staging_files_merged": 0, "iterations": 0,
                          "aborted": (f"live mtime changed mid-replace "
                                                  f"(was {live_mtime_before_ns}, now "
                                                  f"{live.stat().st_mtime_ns}) — concurrent "
                                                  "writer; staging preserved for next pass")}
        os.replace(tmp, live)
        for s in staging_files:
            s.unlink(missing_ok=True)
        try:
            rd.rmdir()
        except OSError:
            pass
        for p in pre_existing_public:
            bad = p.with_name(p.name + ".bad")
            if p.exists() and not bad.exists():
                p.rename(bad)
        cls._invalidate_staging_cache(partition_value)
        cls._clear_dirty_marker_if_clean(partition_value)
        return {"partition": partition_value, "rows": len(merged),
                      "staging_files_merged": len(staging_files), "iterations": 1}

    @classmethod
    def list_partitions(cls) -> list[tuple[str, int, int]]:
        """Returns (partition_value, row_count, file_count) per partition.

        `row_count` is taken via `_scan_partition_sources([pv])` so it
        includes any rows from the hot file and per-job stagings (and
        applies PK dedup so rows aren't double-counted across staging
        + live). `file_count` counts both `*.parquet` (live) and
        `*{STAGING_SUFFIX}` (hot + per-job)."""
        out: list[tuple[str, int, int]] = []
        if not cls.PARQUET_ROOT.exists():
            return out
        for d in sorted(cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*")):
            if not d.is_dir():
                continue
            pv = d.name.split("=", 1)[1]
            live = d / cls.LIVE_NAME
            live_files = [live] if live.exists() else []
            staging_files = list(d.glob(f"*{cls.STAGING_SUFFIX}"))
            files = live_files + staging_files
            if not files:
                continue
            try:
                n = (cls._scan_partition_sources(partition_values=[pv])
                          .select(pl.len()).collect().item())
            except (FileNotFoundError, pl.exceptions.ComputeError, pl.exceptions.SchemaError):
                n = 0
            out.append((pv, n, len(files)))
        return out

    @classmethod
    def count(cls) -> int:
        return sum(n for _, n, _ in cls.list_partitions())

    @classmethod
    def scan_date_range(cls, start_date: "_dt.date | None" = None,
                                  end_date: "_dt.date | None" = None,
                                  *, date_column: str | None = None,
                                  apply_filter: bool = True) -> pl.LazyFrame:
        """Generic date-range scan derived from the class's partition metadata.

        Builds the partition value list from `PARTITION_DERIVE_FORMAT`
        (`%Y` for year-partitioned, `%Y-%m` for year_month-partitioned),
        calls `_scan_partition_sources(pvs)` for the dedup-aware read,
        then optionally applies `start_date`/`end_date` filters on
        `date_column` (defaults to `PARTITION_DERIVE_COL`).

        Subclasses typically just write:

            @classmethod
            def scan(cls, start_date=None, end_date=None, *, ciks=None):
                lf = cls.scan_date_range(start_date, end_date)
                if ciks is not None: lf = lf.filter(pl.col("cik").is_in(ciks))
                return lf

        Type-aware filter: if the filter column's declared schema type is
        `pl.Datetime`, the start/end comparisons cast via `.dt.date()` so
        a request like `end_date=date(2026,6,9)` correctly includes events
        with timestamps later that same day (instead of cutting off at
        midnight). For `pl.Date` columns the comparison is the plain
        `>= / <=`.

        Default-bound override: subclasses with future-dated partition
        values (e.g. options-contract `expiry_date` extending past today())
        should declare `LAST_DATE` as a class attribute so the helper
        doesn't truncate the partition list at `today()`. Similarly,
        `FIRST_DATE` overrides the default `_date(1900, 1, 1)` lower
        bound used when the caller passes only an end_date.

        apply_filter=False: skip the post-load `>= / <=` predicate but
        still do partition pruning. Use when the caller wants to apply
        a more specific filter themselves (e.g. `event_est == stock_date`
        instead of a range). Partition selection still uses the bounds."""
        col = date_column or cls.PARTITION_DERIVE_COL
        if start_date is None and end_date is None:
            pvs = None
        else:
            sd = start_date or getattr(cls, "FIRST_DATE", None) or _dt.date(1900, 1, 1)
            ed = end_date or getattr(cls, "LAST_DATE", None) or _dt.date.today()
            pvs = cls._partition_values_for_date_range(sd, ed)
        lf = cls._scan_partition_sources(partition_values=pvs)
        if col and apply_filter:
            declared_dtype = cls.PARQUET_SCHEMA.get(col)
            is_datetime = isinstance(declared_dtype, pl.Datetime) or declared_dtype is pl.Datetime
            if is_datetime:
                if start_date is not None:
                    lf = lf.filter(pl.col(col).dt.date() >= start_date)
                if end_date is not None:
                    lf = lf.filter(pl.col(col).dt.date() <= end_date)
            else:
                if start_date is not None:
                    lf = lf.filter(pl.col(col) >= start_date)
                if end_date is not None:
                    lf = lf.filter(pl.col(col) <= end_date)
        return lf

    @classmethod
    def _partition_values_for_date_range(cls, sd: "_dt.date",
                                          ed: "_dt.date") -> list[str]:
        """Generate the list of partition values spanning [sd, ed], derived
        from `PARTITION_DERIVE_FORMAT`. Supports `%Y` (year=YYYY) and
        `%Y-%m` (year_month=YYYY-MM). Stores using other formats must
        override `scan()` themselves."""
        fmt = cls.PARTITION_DERIVE_FORMAT
        if fmt == "%Y":
            return [f"{y:04d}" for y in range(sd.year, ed.year + 1)]
        if fmt == "%Y-%m":
            out: list[str] = []
            y, m = sd.year, sd.month
            while (y, m) <= (ed.year, ed.month):
                out.append(f"{y:04d}-{m:02d}")
                m += 1
                if m > 12:
                    m, y = 1, y + 1
            return out
        raise NotImplementedError(
            f"{cls.__name__}: PARTITION_DERIVE_FORMAT {fmt!r} has no built-in "
            "range generator — override scan() or _partition_values_for_date_range()")

    @classmethod
    def scan_all(cls) -> pl.LazyFrame:
        """LazyFrame over every partition with read-after-write semantics.

        Frozen partitions (no `.dirty/<pv>` marker) → single batched
        `scan_parquet` over live files, zero dedup overhead. Dirty
        partitions (staging files present) → per-partition scan with
        `unique(subset=PK, keep="last")` so the latest write wins. The
        `.dirty/` manifest is touched by `_write_staging_atomic` and
        cleared by `_compact_and_swap` once stagings have been merged
        into live.

        Subclasses overriding scan() for date-range filters should call
        `_scan_partition_sources(filtered_pvs)` rather than rolling their
        own glob — otherwise they bypass the read-side dedup and may see
        duplicate rows from unmerged stagings."""
        return cls._scan_partition_sources(partition_values=None)

    @classmethod
    def validate_data(cls, progress: bool = False) -> dict:
        """Read-only audit of the on-disk data vs. the declared schema.

        Walks every live + staging parquet under PARQUET_ROOT — ONE FILE AT
        A TIME — and reports:
          - extra_columns    : on disk but NOT in FIELDS (silent drift)
          - missing_columns  : in FIELDS but ABSENT from every file
          - all_null_columns : present but 100% null across all rows
          - constant_columns : single distinct non-null value across all rows;
                               returned as [(col, value), ...]
          - struct_or_list_skipped : columns we couldn't stat (Struct/List —
                               not orderable so min/max constant-check
                               skipped; null_count is still aggregated)

        Memory bounded: per file we collect a single-row stat sheet
        (null_count + min + max per column) and fold it into running
        accumulators. Constant detection uses min == max instead of
        n_unique() so we never materialize a hash set the size of the
        column. Safe for multi-GB stores.

        Pure read; never modifies any file."""
        if not cls.FIELDS:
            return {"store": cls.__name__, "error": "no FIELDS declared"}
        if not cls.PARQUET_ROOT.exists():
            return {"store": cls.__name__, "error": "PARQUET_ROOT missing"}
        declared = list(cls.PARQUET_SCHEMA.keys())
        struct_or_list_skipped: list[str] = []
        scalar_cols: list[str] = []
        for c in declared:
            base = _polars_class(cls.PARQUET_SCHEMA[c])
            (struct_or_list_skipped if base in (pl.Struct, pl.List) else scalar_cols).append(c)

        # Include both live (*.parquet) and staging (*{STAGING_SUFFIX} =
        # hot + per-job) files so audits see the full row population.
        files = sorted(
            list(cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*/*.parquet"))
            + list(cls.PARQUET_ROOT.glob(f"{cls.PARTITION_KEY}=*/*{cls.STAGING_SUFFIX}"))
        )
        if not files:
            return {"store": cls.__name__, "error": "no parquet files found"}

        total_rows = 0
        all_file_cols: set[str] = set()
        null_counts: dict[str, int] = {c: 0 for c in scalar_cols + struct_or_list_skipped}
        mins: dict[str, object] = {c: None for c in scalar_cols}
        maxs: dict[str, object] = {c: None for c in scalar_cols}

        for i, fpath in enumerate(files):
            if progress and (i % 25 == 0 or i == len(files) - 1):
                print(f"  [{cls.__name__}] file {i+1}/{len(files)}  rows_so_far={total_rows:,}", flush=True)
            try:
                lf = pl.scan_parquet(str(fpath))
                file_cols = list(lf.collect_schema().names())
            except (FileNotFoundError, pl.exceptions.ComputeError, pl.exceptions.SchemaError):
                continue
            all_file_cols.update(file_cols)
            present_scalar = [c for c in scalar_cols if c in file_cols]
            present_skipped = [c for c in struct_or_list_skipped if c in file_cols]
            aggs: list[pl.Expr] = [pl.len().alias("__total")]
            for c in present_scalar:
                aggs.append(pl.col(c).null_count().alias(f"{c}__null"))
                aggs.append(pl.col(c).min().alias(f"{c}__min"))
                aggs.append(pl.col(c).max().alias(f"{c}__max"))
            for c in present_skipped:
                aggs.append(pl.col(c).null_count().alias(f"{c}__null"))
            try:
                row = lf.select(aggs).collect().row(0, named=True)
            except (pl.exceptions.ComputeError, pl.exceptions.SchemaError,
                    pl.exceptions.InvalidOperationError):
                continue
            n_file = int(row["__total"])
            if n_file == 0:
                continue
            for c in scalar_cols:
                if c in file_cols:
                    null_counts[c] += int(row[f"{c}__null"])
                    fmin = row[f"{c}__min"]; fmax = row[f"{c}__max"]
                    if fmin is not None:
                        if mins[c] is None or fmin < mins[c]:
                            mins[c] = fmin
                        if maxs[c] is None or fmax > maxs[c]:
                            maxs[c] = fmax
                else:
                    null_counts[c] += n_file
            for c in struct_or_list_skipped:
                if c in file_cols:
                    null_counts[c] += int(row[f"{c}__null"])
                else:
                    null_counts[c] += n_file
            total_rows += n_file

        extra_columns = sorted(all_file_cols - set(declared))
        missing_columns = sorted(set(declared) - all_file_cols)
        all_null: list[str] = [c for c in scalar_cols + struct_or_list_skipped
                                if null_counts[c] == total_rows]
        constant: list[tuple[str, object]] = []
        for c in scalar_cols:
            if null_counts[c] < total_rows and mins[c] is not None and mins[c] == maxs[c]:
                constant.append((c, mins[c]))
        return {
            "store": cls.__name__,
            "total_rows": total_rows,
            "files_scanned": len(files),
            "extra_columns": extra_columns,
            "missing_columns": missing_columns,
            "all_null_columns": all_null,
            "constant_columns": constant,
            "struct_or_list_skipped": struct_or_list_skipped,
        }



RowT = TypeVar("RowT")


class _Writer(Generic[RowT]):
    """Context-managed INCREMENTAL writer for a ParquetStore subclass —
    constructed by `Store.writer()`. The wipe-and-rebuild variant is the
    `_RebuildWriter` subclass below, constructed by `Store.rebuild_writer()`;
    most behavior is shared via this base class, branched on `_IS_REBUILD`.

    Incremental write path:
      Every `replace_rows()` writes a uniquely-named per-job staging file
      via atomic rename, then opportunistically promotes the partition's
      stagings (+ existing hot) into the single hot file under fcntl on
      `.hot.lock`. Readers see the new rows on the next scan. No buffer;
      the caller batches if higher throughput is wanted.

    Rebuild path (`_RebuildWriter`):
      Per-job stagings accumulate WITHOUT promotion, written into the
      partition's private `.replace/` directory. At `__exit__`,
      `_compact_all_replace` rebuilds each touched partition's live from
      those files only — prior live rows are DROPPED. SIGINT/SIGTERM
      mid-session quarantines the rebuild and preserves the prior live.
      Real Python exceptions also quarantine. Exclusive per store: a
      second concurrent rebuild raises at `__enter__`.

    Generic over the store's Row type so `writer.replace_rows(rows)` is
    type-checked when subclasses override `writer()` return annotation.

    Thread safety: a single internal lock serialises writes across
    concurrent producers (including `asyncio.to_thread` workers). The
    promote step uses a non-blocking fcntl on `.hot.lock` so writers
    don't queue behind each other — a writer that can't take the lock
    leaves its staging on disk for the next promoter."""

    # True only on `_RebuildWriter` (wipe-and-rebuild session). Set on the
    # subclass; queried in shared __enter__/__exit__/_write_chunk paths
    # instead of carrying a runtime mode token. The two writer types
    # are constructed by `Store.writer()` (incremental) vs
    # `Store.rebuild_writer()` — callers never see this flag.
    _IS_REBUILD: ClassVar[bool] = False

    def __init__(self, store_cls: "type[ParquetStore]") -> None:
        self.store_cls = store_cls
        self._total_rows = 0
        self._touched_partitions: set[str] = set()
        self._my_staging_files: list[Path] = []
        self._lock = threading.Lock()
        self._prev_sigterm_handler = None
        self._sigterm_received = False
        self._replace_session_lockf = None

    def __enter__(self) -> "_Writer[RowT]":
        # SIGTERM -> KeyboardInterrupt so the `with` block unwinds into
        # __exit__'s graceful flush+compact (not the exception-path
        # quarantine). signal.signal only works from the main thread;
        # sub-thread writer sessions silently skip installing the handler.
        import signal
        try:
            self._prev_sigterm_handler = signal.signal(signal.SIGTERM, self._on_sigterm)
        except (ValueError, OSError):
            self._prev_sigterm_handler = None
        if self._IS_REBUILD:
            self._acquire_exclusive_replace_session_lock()
            print(f"[parquet_store] WARNING: rebuild writer on "
                          f"{self.store_cls.__name__} — prior rows in any "
                          f"partition this writer touches WILL BE DROPPED on exit.")
            self._quarantine_orphan_staging()
        return self

    def _acquire_exclusive_replace_session_lock(self) -> None:
        """Store-level exclusive lock for REPLACE sessions. Two concurrent
        REPLACE writers on one store mutually destroy each other: B's enter
        quarantines A's in-flight replace stagings as 'orphans', then A's
        exit commits a partial rebuild. Observed 2026-06-11/12 as 410
        wrongly-quarantined healthy stagings across m_stock_history /
        ConsDividends / MSec13fAggregates (2,797 rows genuinely lost).
        Fail fast and loud instead: the second session raises immediately.
        Lock is held for the whole session; released in __exit__."""
        import fcntl
        self.store_cls.PARQUET_ROOT.mkdir(parents=True, exist_ok=True)
        lock_path = self.store_cls.PARQUET_ROOT / ".replace.lock"
        self._replace_session_lockf = open(str(lock_path), "w")
        try:
            fcntl.flock(self._replace_session_lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._replace_session_lockf.close()
            self._replace_session_lockf = None
            raise RuntimeError(
                f"{self.store_cls.__name__}: another REPLACE session is already "
                f"active on this store ({lock_path}). Concurrent REPLACE rebuilds "
                f"would quarantine each other's staging files — wait for the "
                f"running rebuild to finish or kill it first.")

    def _release_exclusive_replace_session_lock(self) -> None:
        import fcntl
        lockf = getattr(self, "_replace_session_lockf", None)
        if lockf is None:
            return
        try:
            fcntl.flock(lockf, fcntl.LOCK_UN)
        except (OSError, ValueError):
            pass
        lockf.close()
        self._replace_session_lockf = None

    def _on_sigterm(self, _signum: int, _frame) -> None:
        self._sigterm_received = True
        print(f"[parquet_store] SIGTERM received on {self.store_cls.__name__} writer "
                      f"-- finalizing before exit", flush=True)
        raise KeyboardInterrupt

    def _quarantine_orphan_staging(self) -> int:
        """REPLACE-mode entry hook: a `.replace/` directory present at the
        start of a REPLACE session is an orphan from a previous REPLACE
        writer that died before its __exit__ — NOT part of this session's
        plan and must NOT contaminate the new rebuild. Rename the whole
        dir to `.replace.<ts>.bad`; the hourly maintenance job sweeps
        `*.bad` (files AND dirs) to trash after the 1-day age gate.

        Plain append stagings and the hot file are never touched: they
        belong to the APPEND pipeline (with threshold-batched promote,
        healthy un-promoted stagings are normal steady state) and the
        REPLACE exit only ever reads `.replace/` anyway."""
        if not self.store_cls.PARQUET_ROOT.exists():
            return 0
        from agentoon.planner._compat import get_current_est
        ts = get_current_est().strftime("%Y%m%d_%H%M%S")
        n = 0
        for d in self.store_cls.PARQUET_ROOT.glob(f"{self.store_cls.PARTITION_KEY}=*"):
            if not d.is_dir():
                continue
            orphan_dir = d / self.store_cls.REPLACE_DIR_NAME
            if not orphan_dir.is_dir():
                continue
            if next(orphan_dir.iterdir(), None) is None:
                orphan_dir.rmdir()
                continue
            orphan_dir.rename(d / f"{self.store_cls.REPLACE_DIR_NAME}.{ts}.bad")
            n += 1
        if n:
            print(f"[parquet_store] REPLACE quarantine on {self.store_cls.__name__}: "
                          f"renamed {n} orphan .replace dir(s) to .bad")
        return n

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._IS_REBUILD:
            try:
                return self._exit_inner(exc_type, exc, tb)
            finally:
                self._release_exclusive_replace_session_lock()
        return self._exit_inner(exc_type, exc, tb)

    def _exit_inner(self, exc_type, exc, tb) -> bool:
        import signal
        if self._prev_sigterm_handler is not None:
            try:
                signal.signal(signal.SIGTERM, self._prev_sigterm_handler)
            except (ValueError, OSError):
                pass
        # Graceful = no exc. SIGINT/SIGTERM (KeyboardInterrupt) is graceful
        # for APPEND mode (every append() already committed to hot, so
        # there's nothing partial to undo) but EXCEPTION-LIKE for REPLACE
        # mode — committing a partial REPLACE rebuild would publish a
        # half-built partition as the new live, dropping rows the operator
        # intended to keep. Real Python exceptions always take the
        # quarantine path.
        is_normal_exit = exc_type is None
        is_soft_kill = exc_type is KeyboardInterrupt
        if not is_normal_exit and not is_soft_kill:
            if self._IS_REBUILD:
                self._quarantine_my_staging_files()
            return False
        if is_soft_kill and self._IS_REBUILD:
            self._quarantine_my_staging_files()
            kind = "SIGTERM" if self._sigterm_received else "SIGINT"
            print(f"[parquet_store] {self.store_cls.__name__}: REPLACE writer "
                          f"interrupted by {kind} — partial rebuild NOT committed "
                          f"({self._total_rows:,} rows quarantined to .bad)", flush=True)
            return True
        if self._IS_REBUILD:
            commit = self.store_cls._compact_all_replace(self._touched_partitions)
            aborted = [r for r in commit["results"] if r.get("aborted")]
            if aborted:
                raise RuntimeError(
                    f"{self.store_cls.__name__}: REPLACE commit ABORTED on "
                    f"{len(aborted)} partition(s) (OCC: live changed mid-commit). "
                    f"Rebuild staging preserved in .replace/ — re-run the rebuild. "
                    f"Details: {aborted[:3]}")
        # APPEND mode: each append() already promoted to hot. Callers who
        # want hot folded into live should call cls._compact_all() — but
        # the hourly background job is the normal place for that.
        # Suppress the soft-kill exception: we've flushed + compacted, the
        # caller didn't actually want a traceback.
        if exc_type is KeyboardInterrupt:
            kind = "SIGTERM" if self._sigterm_received else "SIGINT"
            print(f"[parquet_store] {self.store_cls.__name__}: graceful {kind} shutdown, "
                          f"{self._total_rows:,} rows committed", flush=True)
            return True
        return False

    def _quarantine_my_staging_files(self) -> int:
        """On exception: rename each touched partition's `.replace/` dir to
        `.bad` so the exit-commit can never run on it. Without this, a
        crashed REPLACE rebuild could publish months partially built
        before the crash."""
        from agentoon.planner._compat import get_current_est
        ts = get_current_est().strftime("%Y%m%d_%H%M%S")
        touched_dirs = {p.parent for p in self._my_staging_files}
        n = 0
        for rd in touched_dirs:
            if not rd.is_dir():
                continue
            try:
                rd.rename(rd.with_name(f"{rd.name}.{ts}.bad"))
                n += 1
            except OSError:
                pass
        if n:
            print(f"[parquet_store] {self.store_cls.__name__} writer EXCEPTION: "
                          f"quarantined {n} staging file(s) to .bad — partial rebuild NOT committed",
                          flush=True)
        return n

    def replace_rows(self, rows: "Sequence[RowT] | RowsInput") -> int:
        """Whole-row replace at PK dedup — THE incremental write verb when
        the batch carries the full row. On collision the batch row REPLACES
        the stored row ENTIRELY: schema columns the batch doesn't carry
        become NULL (REPLACE_ROWS_NULLING_GUARD warns at write time). Partial-row
        writers (mongo $set ports, narrow upstream feeds) MUST use
        `merge_rows`.

        Inside a `writer()` session each partition's staging is
        opportunistically promoted to hot via PK dedup; readers see the
        rows on the next scan after this call returns. Inside a
        `rebuild_writer()` session the rows accumulate in the partition's
        private `.replace/` directory and the commit happens at exit."""
        df = self.store_cls._to_df(rows)  # type: ignore[arg-type]
        if df.is_empty():
            return 0
        df = self.store_cls.coerce_to_schema(df)
        n = len(df)
        with self._lock:
            for pv, chunk in self.store_cls._partition_chunks(df):
                if chunk.is_empty():
                    continue
                self._write_chunk(pv, chunk)
            self._total_rows += n
        return n

    def merge_rows(self, rows: "Sequence[RowT] | list[dict] | pl.DataFrame",
                          *, missing_pks: str = "insert") -> dict:
        """Column-level $set merge — THE safe verb for partial-row writers.
        Columns PRESENT in the batch overwrite (explicit NULL included);
        columns ABSENT are kept. New PKs insert / skip / raise via
        `missing_pks`. Each call is a read-modify-write per touched
        partition — batch your rows; don't call per-symbol in a tight loop."""
        return self.store_cls._upsert_merge_impl(rows, missing_pks=missing_pks)

    def replace_rows_to_partition(self, partition_value: str,
                              rows: "Sequence[RowT] | RowsInput") -> int:
        """Same as replace_rows but the caller names the partition directly,
        bypassing `_partition_chunks`. For stores whose partition key isn't
        a row column (e.g. BSymbology's per-dataset directories) the caller
        already knows the partition — no need to inject a transient tag
        column and split it back out."""
        df = self.store_cls._to_df(rows)  # type: ignore[arg-type]
        if df.is_empty():
            return 0
        df = self.store_cls.coerce_to_schema(df)
        n = len(df)
        with self._lock:
            self._write_chunk(partition_value, df)
            self._total_rows += n
        return n

    def _write_chunk(self, partition_value: str, chunk: pl.DataFrame) -> None:
        if self._IS_REBUILD:
            out_path, _ = self.store_cls._write_staging_uncompressed(partition_value, chunk)
            self._my_staging_files.append(out_path)
        else:
            self.store_cls._write_staging_atomic(partition_value, chunk, strict=False)
        self._touched_partitions.add(partition_value)

    def stats(self) -> dict:
        return {"rows_written": self._total_rows,
                      "touched_partitions": len(self._touched_partitions)}


class _RebuildWriter(_Writer[RowT]):
    """Wipe-and-rebuild session — constructed by `Store.rebuild_writer()`.
    Rows accumulate in the partition's private `.replace/` directory
    (invisible to readers and to the normal compact path) and the live
    file is atomically replaced only at successful `__exit__`. Exclusive
    per store via `.replace.lock`; OCC abort raises from `__exit__`."""

    _IS_REBUILD: ClassVar[bool] = True


_REPO_ROOT_FOR_DISCOVERY = Path(__file__).resolve().parent.parent.parent
_PARQUET_STORE_CLASS_PATTERN = __import__("re").compile(
    r"^class\s+\w+\s*\(\s*ParquetStore\s*\)\s*:", __import__("re").MULTILINE)
_DISCOVERY_SEARCH_DIRS: tuple[str, ...] = ("miner", "db/stock_parquet")
_DISCOVERY_SKIP_FRAGMENTS: tuple[str, ...] = ("/_/", "/__pycache__/")


def discover_all_parquet_store_subclasses() -> list[type[ParquetStore]]:
    """Auto-discover every ParquetStore subclass by static file scan +
    import. Replaces the legacy "27 hardcoded `from miner.X import …`"
    block in maintenance jobs.

    Strategy: walk `miner/` + `db/stock_parquet/`, grep each `.py` file
    for `^class \\w+\\(ParquetStore\\):` (cheap regex over the file body),
    and `importlib.import_module(...)` the ones that match. Modules that
    raise on import (e.g., files with top-level HTTP calls) are silently
    skipped — those don't define stores anyway, so skipping them costs
    nothing. The transitive subclass walk via `__subclasses__()` then
    returns every registered ParquetStore.

    Returns the list sorted deterministically by `(module, classname)`."""
    import importlib
    for sub in _DISCOVERY_SEARCH_DIRS:
        for py in (_REPO_ROOT_FOR_DISCOVERY / sub).rglob("*.py"):
            if any(frag in str(py) for frag in _DISCOVERY_SKIP_FRAGMENTS):
                continue
            try:
                src = py.read_text(encoding="utf-8")
            except OSError:
                continue
            if not _PARQUET_STORE_CLASS_PATTERN.search(src):
                continue
            modname = ".".join(py.relative_to(_REPO_ROOT_FOR_DISCOVERY)
                                          .with_suffix("").parts)
            try:
                importlib.import_module(modname)
            except (ImportError, AttributeError, SyntaxError):
                pass
    seen: set[type[ParquetStore]] = set()
    stack: list[type[ParquetStore]] = [ParquetStore]
    while stack:
        for s in stack.pop().__subclasses__():
            if s not in seen:
                seen.add(s)
                stack.append(s)
    return sorted(seen, key=lambda c: c.__module__ + "." + c.__name__)
