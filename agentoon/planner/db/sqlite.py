"""SQLite connection + schema init + transaction helper.

The ONLY place (besides repos) that touches sqlite3. WAL mode, foreign keys on,
explicit transactions (rollback by default, commit on success). ``BEGIN
IMMEDIATE`` so a write transaction takes the reserved lock up front.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from agentoon.planner._compat import PARQUET_DB_DIR

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def default_db_path() -> Path:
    # single SQLite file for everything (identity, tenancy, audit, AND cards).
    return Path(PARQUET_DB_DIR) / "agentoon.planner.db"


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else default_db_path()
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None => autocommit; we drive transactions explicitly via tx().
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit write transaction: rollback by default, commit on clean exit."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
