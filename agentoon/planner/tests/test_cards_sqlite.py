"""SQLite card/history/comment/sprint store + upsert merge + derivation."""
from __future__ import annotations

from agentoon.planner.db import sqlite as db
from agentoon.planner.repos.sqlite_cards import (
    SqliteCardRepo,
    SqliteCommentRepo,
    SqliteHistoryRepo,
    SqliteSprintRepo,
)
from agentoon.planner.services.cards import CardValidationError, upsert_card
from agentoon.planner.services.derive import attach_derived


def _fresh():
    conn = db.connect(":memory:")
    db.init_db(conn)
    return conn


def test_save_stamps_status_code_and_score():
    conn = _fresh()
    repo = SqliteCardRepo(conn)
    saved = repo.save({"id": "a", "status": "in_progress", "impact": 5, "effort": 2, "title": "A"})
    assert saved["status_code"] == 3       # in_progress
    assert saved["score"] == 5 * (6 - 2)   # impact*(6-effort)
    assert saved["created_est"] and saved["last_updated_est"]


def test_upsert_merge_preserves_unsent_fields_and_coerces():
    conn = _fresh()
    repo = SqliteCardRepo(conn)
    upsert_card(repo, {"id": "b", "title": "First", "notes": "keep me", "effort": "3"})
    out = upsert_card(repo, {"id": "b", "title": "Renamed", "eta_date": "2026-07-01"})
    assert out["title"] == "Renamed"
    assert out["notes"] == "keep me"        # not blanked by the partial update
    assert out["effort"] == 3               # coerced to int, preserved
    assert out["eta_date"] == "2026-07-01"  # stored as ISO text


def test_upsert_rejects_unknown_status():
    conn = _fresh()
    repo = SqliteCardRepo(conn)
    try:
        upsert_card(repo, {"id": "c", "status": "bogus"})
        assert False, "expected CardValidationError"
    except CardValidationError:
        pass


def test_history_appended_per_save_and_ordered():
    conn = _fresh()
    repo = SqliteCardRepo(conn)
    repo.save({"id": "d", "title": "v1", "effort": 5, "effort_done": 0})
    repo.save({"id": "d", "title": "v2", "effort": 5, "effort_done": 2})
    versions = SqliteHistoryRepo(conn).versions_for_item("d")
    assert [v["title"] for v in versions] == ["v1", "v2"]   # ordered by vseq
    # effort burn event derived from history
    rows = [repo.get("d")]
    attach_derived(rows, SqliteHistoryRepo(conn).all_for_effort())
    burns = [e for e in rows[0]["effort_events"] if e["kind"] == "burn"]
    assert burns and burns[-1]["delta"] == 2


def test_derivation_dependency_graph():
    conn = _fresh()
    repo = SqliteCardRepo(conn)
    repo.save({"id": "base", "status": "in_progress", "impact": 3, "effort": 2})
    repo.save({"id": "leaf", "status": "backlog", "impact": 2, "effort": 1, "depends_on": "base"})
    rows = repo.all_cards()
    attach_derived(rows, SqliteHistoryRepo(conn).all_for_effort())
    by = {r["id"]: r for r in rows}
    assert by["base"]["blocks"] == ["leaf"]
    assert by["leaf"]["depends_on_ids"] == ["base"]
    assert by["leaf"]["unmet_deps"] == ["base"] and by["leaf"]["dep_blocked"] is True
    assert by["base"]["unblock_weight"] > 1   # base unblocks leaf


def test_comments_add_and_latest_and_counts():
    conn = _fresh()
    c = SqliteCommentRepo(conn)
    c.add("x", "first"); c.add("x", "second"); c.add("y", "only")
    assert c.counts_by_item() == {"x": 2, "y": 1}
    assert c.latest_by_item()["x"]["body"] == "second"
    assert [r["body"] for r in c.for_item("x")] == ["first", "second"]


def test_sprint_start_and_roll():
    conn = _fresh()
    sp = SqliteSprintRepo(conn)
    sp.start_initial(weeks=2)
    alls = sp.read_all()
    assert len(alls) == 1 and alls[0]["sprint_num"] == 1 and alls[0]["state"] == "active"
    # ensure_rolled is a no-op when the active sprint hasn't ended
    assert len(sp.ensure_rolled()) == 1
