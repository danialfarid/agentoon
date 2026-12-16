"""SQLite-backed card / history / comment / sprint repositories — the relational
replacement for the Parquet stores. The ONLY place SQL for card data lives.

save() stamps derived fields and appends an immutable version snapshot (with a
collision-free monotonic ordering via card_versions.vseq) in one go.
"""
from __future__ import annotations

import uuid
from datetime import date as _date
from datetime import timedelta as _timedelta
from typing import Any

from agentoon.planner._compat import get_current_est
from agentoon.planner.domain.cards import CARD_FIELDS, VERSION_FIELDS, stamp_derived

DEFAULT_SPRINT_WEEKS = 2
SPRINT_ACTIVE = "active"
SPRINT_CLOSED = "closed"


def _now_iso() -> str:
    return get_current_est().strftime("%Y-%m-%dT%H:%M:%S")


def _version_est() -> str:
    return get_current_est().strftime("%Y-%m-%dT%H:%M:%S.%f")


def _today() -> _date:
    return get_current_est().date()


class SqliteCardRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def get(self, card_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        return dict(r) if r else None

    def all_cards(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM cards").fetchall()]

    def for_project(self, project_id: str) -> list[dict]:
        return [dict(r) for r in
                self.conn.execute("SELECT * FROM cards WHERE project_id=?", (project_id,)).fetchall()]

    def save(self, row: dict[str, Any], *, edited_by: str | None = None) -> dict:
        """Stamp derived fields, upsert the card, and append a version snapshot."""
        stamped = stamp_derived(row, _now_iso())
        cols = [c for c in CARD_FIELDS if c in stamped]
        placeholders = ",".join("?" for _ in cols)
        updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "id")
        self.conn.execute(
            f"INSERT INTO cards ({','.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}",
            [stamped.get(c) for c in cols])
        self._append_version(stamped, edited_by)
        return self.get(stamped["id"])  # type: ignore[return-value]

    def _append_version(self, card: dict[str, Any], edited_by: str | None) -> str:
        version_id = uuid.uuid4().hex
        cols = ["id", "version_id", "version_est", "project_id", "created_by", "edited_by"]
        vals: list[Any] = [card["id"], version_id, _version_est(), card.get("project_id"),
                           card.get("created_by"), edited_by]
        for f in VERSION_FIELDS:
            cols.append(f)
            vals.append(card.get(f))
        self.conn.execute(
            f"INSERT INTO card_versions ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", vals)
        return version_id

    def insert_raw(self, row: dict[str, Any]) -> None:
        """Migration helper: write a card row verbatim (no re-stamp)."""
        cols = [c for c in CARD_FIELDS if c in row]
        self.conn.execute(
            f"INSERT OR REPLACE INTO cards ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
            [row.get(c) for c in cols])


class SqliteHistoryRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def versions_for_item(self, item_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM card_versions WHERE id=? ORDER BY vseq", (item_id,)).fetchall()
        return [dict(r) for r in rows]

    def all_for_effort(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, version_est, effort, effort_done FROM card_versions ORDER BY vseq").fetchall()
        return [dict(r) for r in rows]

    def append_raw(self, snapshot: dict[str, Any], *, version_est: str) -> None:
        """Migration helper: append a historical snapshot with its original timestamp."""
        cols = ["id", "version_id", "version_est"] + [f for f in VERSION_FIELDS if f in snapshot]
        cols += [c for c in ("project_id", "created_by") if c in snapshot]
        vals = [snapshot["id"], uuid.uuid4().hex, version_est]
        vals += [snapshot.get(f) for f in VERSION_FIELDS if f in snapshot]
        vals += [snapshot.get(c) for c in ("project_id", "created_by") if c in snapshot]
        self.conn.execute(
            f"INSERT INTO card_versions ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", vals)


class SqliteCommentRepo:
    def __init__(self, conn) -> None:
        self.conn = conn

    def add(self, item_id: str, body: str, *, author_user_id: str | None = None) -> dict:
        row = {"item_id": item_id, "comment_est": _version_est(), "body": body,
               "author_user_id": author_user_id}
        self.conn.execute(
            "INSERT INTO comments (item_id, comment_est, body, author_user_id) VALUES (?,?,?,?)",
            (row["item_id"], row["comment_est"], row["body"], row["author_user_id"]))
        return row

    def for_item(self, item_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM comments WHERE item_id=? ORDER BY comment_est", (item_id,)).fetchall()
        return [dict(r) for r in rows]

    def counts_by_item(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT item_id, COUNT(*) n FROM comments GROUP BY item_id").fetchall()
        return {r["item_id"]: int(r["n"]) for r in rows}

    def latest_by_item(self) -> dict[str, dict]:
        rows = self.conn.execute(
            "SELECT item_id, body, comment_est FROM comments ORDER BY item_id, comment_est").fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            out[r["item_id"]] = {"body": r["body"], "comment_est": r["comment_est"]}
        return out


class SqliteSprintRepo:
    def __init__(self, conn, *, team_id: str = "default") -> None:
        self.conn = conn
        self.team_id = team_id

    def read_all(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM sprints WHERE team_id=? ORDER BY sprint_num", (self.team_id,)).fetchall()
        return [dict(r) for r in rows]

    def _get(self, sprint_num: int) -> dict:
        r = self.conn.execute("SELECT * FROM sprints WHERE team_id=? AND sprint_num=?",
                              (self.team_id, sprint_num)).fetchone()
        if not r:
            raise ValueError(f"sprint {sprint_num} not found")
        return dict(r)

    def _upsert(self, rows: list[dict]) -> None:
        now = _now_iso()
        for r in rows:
            self.conn.execute(
                "INSERT INTO sprints (team_id, sprint_num, start_date, end_date, state, length_weeks,"
                " label, last_updated_est) VALUES (?,?,?,?,?,?,?,?)"
                " ON CONFLICT(team_id, sprint_num) DO UPDATE SET start_date=excluded.start_date,"
                " end_date=excluded.end_date, state=excluded.state, length_weeks=excluded.length_weeks,"
                " label=excluded.label, last_updated_est=excluded.last_updated_est",
                (self.team_id, r["sprint_num"], r["start_date"], r["end_date"], r.get("state"),
                 r.get("length_weeks"), r.get("label"), now))

    def start_initial(self, weeks: int = DEFAULT_SPRINT_WEEKS) -> dict:
        if self.read_all():
            raise ValueError("sprints already exist — extend or end the current one instead")
        today = _today()
        end = today + _timedelta(weeks=weeks) - _timedelta(days=1)
        self._upsert([{"sprint_num": 1, "start_date": today.isoformat(), "end_date": end.isoformat(),
                       "state": SPRINT_ACTIVE, "length_weeks": weeks}])
        return self.read_all()[-1]

    def ensure_rolled(self) -> list[dict]:
        sprints = self.read_all()
        if not sprints:
            return sprints
        today = _today()
        last = sprints[-1]
        last_num = int(last["sprint_num"])
        last_end = _date.fromisoformat(last["end_date"])
        weeks = int(last["length_weeks"] or DEFAULT_SPRINT_WEEKS)
        changed: list[dict] = []
        while last_end < today:
            changed.append({"sprint_num": last_num, "start_date": last["start_date"],
                            "end_date": last_end.isoformat(), "state": SPRINT_CLOSED,
                            "length_weeks": weeks, "label": last.get("label")})
            next_start = last_end + _timedelta(days=1)
            next_end = next_start + _timedelta(weeks=weeks) - _timedelta(days=1)
            nxt = {"sprint_num": last_num + 1, "start_date": next_start.isoformat(),
                   "end_date": next_end.isoformat(), "state": SPRINT_ACTIVE, "length_weeks": weeks}
            changed.append(nxt)
            last, last_num, last_end = nxt, last_num + 1, next_end
        if changed:
            self._upsert(changed)
            sprints = self.read_all()
        return sprints

    def extend(self, sprint_num: int, days: int = 7) -> dict:
        t = self._get(sprint_num)
        t["end_date"] = (_date.fromisoformat(t["end_date"]) + _timedelta(days=days)).isoformat()
        self._upsert([t])
        return self._get(sprint_num)

    def end_early(self, sprint_num: int) -> list[dict]:
        t = self._get(sprint_num)
        if t["state"] != SPRINT_ACTIVE:
            raise ValueError(f"sprint {sprint_num} is not active")
        today = _today()
        start = _date.fromisoformat(t["start_date"])
        end = (today - _timedelta(days=1)) if start < today else start
        t["end_date"], t["state"] = end.isoformat(), SPRINT_CLOSED
        weeks = int(t["length_weeks"] or DEFAULT_SPRINT_WEEKS)
        ns = end + _timedelta(days=1)
        nxt = {"sprint_num": sprint_num + 1, "start_date": ns.isoformat(),
               "end_date": (ns + _timedelta(weeks=weeks) - _timedelta(days=1)).isoformat(),
               "state": SPRINT_ACTIVE, "length_weeks": weeks}
        self._upsert([t, nxt])
        return self.read_all()

    def set_length_weeks(self, sprint_num: int, weeks: int) -> dict:
        t = self._get(sprint_num)
        t["length_weeks"] = weeks
        if t["state"] == SPRINT_ACTIVE:
            t["end_date"] = (_date.fromisoformat(t["start_date"])
                             + _timedelta(weeks=weeks) - _timedelta(days=1)).isoformat()
        self._upsert([t])
        return self._get(sprint_num)
