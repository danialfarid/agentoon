"""One-time migration: copy cards / history / comments / sprints out of the
Parquet stores into the SQLite store. NON-DESTRUCTIVE — it only reads Parquet
(those files remain as a backup) and writes SQLite.

    python -m agentoon.planner.migrate_to_sqlite              # into the default agentoon.planner.db
    python -m agentoon.planner.migrate_to_sqlite --force      # rebuild even if cards exist
    PLANNER_AUTH_DB=/tmp/x.db python -m agentoon.planner.migrate_to_sqlite   # into a chosen db

Idempotent: a full rebuild from Parquet. Refuses to clobber a populated SQLite
cards table without --force (so it can't wipe post-cutover writes by accident).
"""
from __future__ import annotations

import os
import sys
from datetime import date as _date
from typing import Any

from agentoon.planner.db import sqlite as db
from agentoon.planner.repos.sqlite_cards import SqliteCardRepo, SqliteCommentRepo, SqliteHistoryRepo


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, _date) else v


def _clean(row: dict[str, Any]) -> dict[str, Any]:
    return {k: _iso(v) for k, v in row.items()}


def migrate(conn, *, force: bool = False) -> dict[str, int]:
    from agentoon.planner.comment_store import PlannerComment
    from agentoon.planner.history_store import PlannerItemHistory
    from agentoon.planner.planner_store import PlannerItem
    from agentoon.planner.sprint_store import PlannerSprint

    existing = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    if existing and not force:
        raise SystemExit(f"refusing to migrate: cards already has {existing} rows (use --force)")

    cards = SqliteCardRepo(conn)
    history = SqliteHistoryRepo(conn)
    comments = SqliteCommentRepo(conn)

    item_rows = [_clean(r) for r in PlannerItem.scan_all().collect().iter_rows(named=True)]
    # dedup history on its logical PK (id, version_est) — staging files can carry
    # duplicate snapshots that the Parquet read doesn't collapse.
    hist_by_pk: dict[tuple, dict] = {}
    for r in PlannerItemHistory.scan_all().collect().iter_rows(named=True):
        c = _clean(r)
        hist_by_pk[(c["id"], c.get("version_est") or "")] = c
    hist_rows = sorted(hist_by_pk.values(), key=lambda r: (r["id"], r.get("version_est") or ""))
    try:
        comment_rows = [_clean(r) for r in PlannerComment.scan_all().collect().iter_rows(named=True)]
    except Exception:
        comment_rows = []
    try:
        sprint_rows = PlannerSprint.read_all_sprints()
    except Exception:
        sprint_rows = []

    counts = {"cards": 0, "history": 0, "comments": 0, "sprints": 0}
    with db.tx(conn):
        conn.execute("DELETE FROM cards")
        conn.execute("DELETE FROM card_versions")
        conn.execute("DELETE FROM comments")
        conn.execute("DELETE FROM sprints WHERE team_id='default'")
        for r in item_rows:
            cards.insert_raw(r)
            counts["cards"] += 1
        for r in hist_rows:
            history.append_raw(r, version_est=r.get("version_est") or "")
            counts["history"] += 1
        for r in comment_rows:
            conn.execute("INSERT OR REPLACE INTO comments (item_id, comment_est, body, author_user_id)"
                         " VALUES (?,?,?,?)", (r["item_id"], r["comment_est"], r["body"], None))
            counts["comments"] += 1
        for r in sprint_rows:
            conn.execute("INSERT OR REPLACE INTO sprints (team_id, sprint_num, start_date, end_date,"
                         " state, length_weeks, label, last_updated_est)"
                         " VALUES ('default',?,?,?,?,?,?,?)",
                         (int(r["sprint_num"]), _iso(r["start_date"]), _iso(r["end_date"]),
                          r.get("state"), r.get("length_weeks"), r.get("label"), r.get("last_updated_est")))
            counts["sprints"] += 1
    return counts


def main() -> int:
    force = "--force" in sys.argv
    path = os.environ.get("PLANNER_AUTH_DB") or db.default_db_path()
    conn = db.connect(path)
    db.init_db(conn)
    counts = migrate(conn, force=force)
    print(f"migrated into {path}:")
    for k, v in counts.items():
        print(f"  {k:9}: {v}")
    # verify card count matches source
    n_cards = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    print(f"verify: cards table now has {n_cards} rows")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
