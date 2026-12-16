"""Planner UI server — FastAPI JSON API + static frontend on http://127.0.0.1:8521.

Run:  python -m agentoon.planner.server

API surface:
  GET  /api/items                 all items (JSON records, dates as ISO strings)
  POST /api/items                 upsert one item; body = partial fields + "id";
                                  server merges over the existing row so partial
                                  edits don't blank other fields. New ids create.
  GET  /api/items/{id}/history    full version snapshots (asc) for diff rendering
  GET  /api/sprints               all sprints (auto-rolls the active one forward)
  POST /api/sprints               {action: start|extend|end_early|set_weeks, ...}
  GET  /                          static/index.html
  GET  /static/*                  frontend assets

No DELETE endpoint by design (planner rows are never deleted — archive via
status=deprecated/abandoned instead).
"""
from __future__ import annotations

import os
from datetime import date as _date
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from agentoon.planner import daily_tip as daily_tip_mod
from agentoon.planner.db import sqlite as _db
from agentoon.planner.repos.sqlite_cards import (
    DEFAULT_SPRINT_WEEKS,
    SqliteCommentRepo,
    SqliteHistoryRepo,
    SqliteSprintRepo,
)
from agentoon.planner.services import enforce

HOST = "127.0.0.1"
PORT = 8521
STATIC_DIR = Path(__file__).parent / "static"

# Cards now live in SQLite (migrated off Parquet). One module-level connection;
# WAL + busy_timeout make concurrent reads/writes safe for this single-process app.
_CONN = None


def _conn():
    global _CONN
    if _CONN is None:
        _CONN = _db.connect()
        _db.init_db(_CONN)
    return _CONN

SPRINT_ACTION_START = "start"
SPRINT_ACTION_EXTEND = "extend"
SPRINT_ACTION_END_EARLY = "end_early"
SPRINT_ACTION_SET_WEEKS = "set_weeks"


class PlannerApi:
    @staticmethod
    def list_items(request: Request) -> JSONResponse:
        acc = enforce.access(request, _conn())
        hist = SqliteHistoryRepo(_conn()).all_for_effort()
        rows = [PlannerApi._row_to_json(r) for r in acc.list_rows(hist)]
        PlannerApi._attach_last_comment(rows)
        return JSONResponse(content=rows)

    @staticmethod
    def _attach_last_comment(rows: list[dict[str, Any]]) -> None:
        """Most-recent comment per item, for the row preview line. Only touches
        the rows passed in (already the visible set), so it can't leak."""
        latest = SqliteCommentRepo(_conn()).latest_by_item()
        for r in rows:
            lc = latest.get(r["id"])
            r["last_comment"] = lc["body"] if lc else None
            r["last_comment_est"] = lc["comment_est"] if lc else None

    @staticmethod
    def upsert_item(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
        acc = enforce.access(request, _conn())
        acc.check_csrf(request)
        with _db.tx(_conn()):
            saved = acc.upsert(payload)
        return JSONResponse(content=PlannerApi._row_to_json(saved))

    @staticmethod
    def item_history(request: Request, item_id: str) -> JSONResponse:
        acc = enforce.access(request, _conn())
        acc.require(item_id, "view")
        rows = SqliteHistoryRepo(_conn()).versions_for_item(item_id)
        return JSONResponse(content=[PlannerApi._row_to_json(r) for r in rows])

    @staticmethod
    def item_comments(request: Request, item_id: str) -> JSONResponse:
        acc = enforce.access(request, _conn())
        acc.require(item_id, "view")
        return JSONResponse(content=SqliteCommentRepo(_conn()).for_item(item_id))

    @staticmethod
    def add_comment(request: Request, item_id: str, payload: dict[str, Any] = Body(...)) -> JSONResponse:
        acc = enforce.access(request, _conn())
        acc.check_csrf(request)
        acc.require(item_id, "comment")
        body = str(payload.get("body") or "").strip()
        if not body:
            raise HTTPException(status_code=400, detail="body is required")
        author = acc.p.user_id if acc.enabled else None
        with _db.tx(_conn()):
            row = SqliteCommentRepo(_conn()).add(item_id, body, author_user_id=author)
        return JSONResponse(content=row)

    @staticmethod
    def comment_counts(request: Request) -> JSONResponse:
        acc = enforce.access(request, _conn())
        counts = SqliteCommentRepo(_conn()).counts_by_item()
        vis = acc.visible_ids()
        if vis is not None:
            counts = {k: v for k, v in counts.items() if k in vis}
        return JSONResponse(content=counts)

    @staticmethod
    def list_sprints(request: Request) -> JSONResponse:
        enforce.access(request, _conn())  # require auth when multiuser
        with _db.tx(_conn()):
            sprints = SqliteSprintRepo(_conn()).ensure_rolled()
        return JSONResponse(content=[PlannerApi._row_to_json(s) for s in sprints])

    @staticmethod
    def sprint_action(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
        acc = enforce.access(request, _conn())
        acc.check_csrf(request)
        acc.require_team_write()
        action = payload.get("action")
        sp = SqliteSprintRepo(_conn())
        try:
            with _db.tx(_conn()):
                if action == SPRINT_ACTION_START:
                    sp.start_initial(int(payload.get("weeks") or DEFAULT_SPRINT_WEEKS))
                elif action == SPRINT_ACTION_EXTEND:
                    sp.extend(int(payload["sprint_num"]), int(payload.get("days") or 7))
                elif action == SPRINT_ACTION_END_EARLY:
                    sp.end_early(int(payload["sprint_num"]))
                elif action == SPRINT_ACTION_SET_WEEKS:
                    sp.set_length_weeks(int(payload["sprint_num"]), int(payload["weeks"]))
                else:
                    raise HTTPException(status_code=400, detail=f"unknown action: {action}")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        with _db.tx(_conn()):
            sprints = sp.ensure_rolled()
        return JSONResponse(content=[PlannerApi._row_to_json(s) for s in sprints])

    @staticmethod
    def daily_tip(n: int = 0) -> JSONResponse:
        try:
            tip = daily_tip_mod.get_tip(n=int(n or 0))
        except Exception as e:  # never let a tip break the page
            tip = {"tip": f"(tip unavailable: {e})", "persona": daily_tip_mod.PERSONA, "source": "error"}
        return JSONResponse(content=PlannerApi._row_to_json(tip))

    @staticmethod
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @staticmethod
    def _row_to_json(row: dict[str, Any]) -> dict[str, Any]:
        return {k: (v.isoformat() if isinstance(v, _date) else v) for k, v in row.items()}


app = FastAPI(title="Planner", docs_url=None, redoc_url=None)


@app.exception_handler(enforce.AccessError)
async def _access_error_handler(_request: Request, exc: enforce.AccessError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail})


app.get("/api/items")(PlannerApi.list_items)
app.post("/api/items")(PlannerApi.upsert_item)
app.get("/api/items/{item_id}/history")(PlannerApi.item_history)
app.get("/api/items/{item_id}/comments")(PlannerApi.item_comments)
app.post("/api/items/{item_id}/comments")(PlannerApi.add_comment)
app.get("/api/comment_counts")(PlannerApi.comment_counts)
app.get("/api/sprints")(PlannerApi.list_sprints)
app.post("/api/sprints")(PlannerApi.sprint_action)
app.get("/api/daily_tip")(PlannerApi.daily_tip)
app.get("/")(PlannerApi.index)

# Multi-user auth (Phase 1) — opt-in via PLANNER_MULTIUSER=1. When off, the
# single-user app behaves exactly as before. When on, this adds /api/auth/*
# (register/login/logout/me); permission enforcement on item routes is Phase 3.
if os.environ.get("PLANNER_MULTIUSER") == "1":
    from agentoon.planner import auth_api, manage_api
    auth_api.attach(app)
    manage_api.attach(app)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def main() -> None:
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
