"""Regenerate the planner scoreboard at memory/planner/PLANNER.md.

Reads from the PlannerItem parquet store and emits a markdown scoreboard:
  - status counts table
  - top-priority queue (top 20 by score among backlog/design/in_progress)
  - in-flight items (status=in_progress)
  - blocked items (status=blocked)
  - recently completed (status=done, top 15 by done_date desc, then last_updated_est desc)

Re-run after any change to MD frontmatter or after `_seed_initial_items.py`:
  python -m agentoon.planner.scoreboard

The PLANNER.md output is not auto-loaded into Claude context — only the index
pointer in MEMORY.md and the per-item MD files are. PLANNER.md is for the user
+ for me to consult during planning conversations.
"""
from __future__ import annotations

from datetime import date as _date
from pathlib import Path

import polars as pl

from agentoon.planner.db import sqlite as _db
from agentoon.planner.repos.sqlite_cards import SqliteCardRepo
from agentoon.planner._compat import get_current_est

STATUS_IN_PROGRESS = "in_progress"
STATUS_BLOCKED = "blocked"
STATUS_DONE = "done"


PLANNER_DIR = Path.home() / ".claude" / "projects" / "-Users-dan-workspace-stock" / "memory" / "planner"
SCOREBOARD_PATH = PLANNER_DIR / "PLANNER.md"

PRIORITY_QUEUE_LIMIT = 25
RECENT_DONE_LIMIT = 15

EFFORT_LABEL = {1: "XS", 2: "S", 3: "M", 4: "L", 5: "XL"}
IMPACT_LABEL = {1: "1", 2: "2", 3: "3", 4: "4", 5: "5"}


class ScoreboardGenerator:
    @classmethod
    def regenerate(cls) -> Path:
        conn = _db.connect()
        _db.init_db(conn)
        rows = SqliteCardRepo(conn).all_cards()
        conn.close()
        SCOREBOARD_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not rows:
            SCOREBOARD_PATH.write_text("# Planner\n\n_(empty)_\n", encoding="utf-8")
            return SCOREBOARD_PATH
        # infer_schema_length=None: scan all rows (a column null in the first 100
        # rows then int later otherwise fails to build).
        body = cls._render_scoreboard(pl.DataFrame(rows, infer_schema_length=None))
        SCOREBOARD_PATH.write_text(body, encoding="utf-8")
        return SCOREBOARD_PATH

    @classmethod
    def _render_scoreboard(cls, df: pl.DataFrame) -> str:
        now_iso = get_current_est().strftime("%Y-%m-%d %H:%M EST")
        lines: list[str] = []
        lines.append("# Planner Scoreboard")
        lines.append("")
        lines.append(f"_Auto-generated from `PlannerItem` parquet store at {now_iso}. "
                     f"Edit MD files under this dir and re-run `scoreboard.py` to refresh._")
        lines.append("")
        lines.append("> End goal: ship a profitable live trader. Items below are the moving parts. "
                     "Score = `impact * (6 - effort)`, range 1-25.")
        lines.append("")
        lines.append(cls._render_status_counts(df))
        lines.append("")
        lines.append(cls._render_priority_queue(df))
        lines.append("")
        lines.append(cls._render_in_progress(df))
        lines.append("")
        lines.append(cls._render_blocked(df))
        lines.append("")
        lines.append(cls._render_recently_done(df))
        lines.append("")
        lines.append(cls._render_by_tag_summary(df))
        lines.append("")
        return "\n".join(lines)

    @classmethod
    def _render_status_counts(cls, df: pl.DataFrame) -> str:
        counts = (df.group_by("status").agg(pl.len().alias("n"))
                  .sort("status").to_dicts())
        out = ["## Status counts", "", "| Status | Count |", "| --- | --- |"]
        total = 0
        for r in counts:
            out.append(f"| `{r['status']}` | {r['n']} |")
            total += int(r["n"])
        out.append(f"| **total** | **{total}** |")
        return "\n".join(out)

    @classmethod
    def _render_priority_queue(cls, df: pl.DataFrame) -> str:
        queue = (df.filter(pl.col("status").is_in(["backlog", "design", "in_progress"]))
                 .sort(["score", "status_code", "id"], descending=[True, False, False])
                 .head(PRIORITY_QUEUE_LIMIT)).to_dicts()
        out = [f"## Top priority queue (top {PRIORITY_QUEUE_LIMIT})", "",
               "| Score | Status | Effort | Impact | ID | Title |",
               "| --- | --- | --- | --- | --- | --- |"]
        for r in queue:
            out.append(cls._render_row(r, include_score=True))
        return "\n".join(out)

    @classmethod
    def _render_in_progress(cls, df: pl.DataFrame) -> str:
        rows = (df.filter(pl.col("status") == STATUS_IN_PROGRESS)
                .sort(["score", "id"], descending=[True, False])).to_dicts()
        out = [f"## In-progress ({len(rows)})", "",
               "| Score | Effort | Impact | ID | Title | ETA | Started |",
               "| --- | --- | --- | --- | --- | --- | --- |"]
        for r in rows:
            score = r.get("score") or ""
            out.append(f"| {score} | {EFFORT_LABEL.get(r.get('effort') or 0, '?')} | "
                       f"{r.get('impact') or '?'} | `{r['id']}` | {cls._safe(r.get('title'))} | "
                       f"{cls._fmt_date(r.get('eta_date'))} | {cls._fmt_date(r.get('started_date'))} |")
        return "\n".join(out)

    @classmethod
    def _render_blocked(cls, df: pl.DataFrame) -> str:
        rows = (df.filter(pl.col("status") == STATUS_BLOCKED)
                .sort(["score", "id"], descending=[True, False])).to_dicts()
        out = [f"## Blocked ({len(rows)})", "",
               "| Score | Effort | Impact | ID | Title |",
               "| --- | --- | --- | --- | --- |"]
        for r in rows:
            score = r.get("score") or ""
            out.append(f"| {score} | {EFFORT_LABEL.get(r.get('effort') or 0, '?')} | "
                       f"{r.get('impact') or '?'} | `{r['id']}` | {cls._safe(r.get('title'))} |")
        return "\n".join(out)

    @classmethod
    def _render_recently_done(cls, df: pl.DataFrame) -> str:
        rows = (df.filter(pl.col("status") == STATUS_DONE)
                .sort(["done_date", "last_updated_est"], descending=[True, True])
                .head(RECENT_DONE_LIMIT)).to_dicts()
        out = [f"## Recently done (top {RECENT_DONE_LIMIT})", "",
               "| Done | Impact | ID | Title |",
               "| --- | --- | --- | --- |"]
        for r in rows:
            out.append(f"| {cls._fmt_date(r.get('done_date'))} | "
                       f"{r.get('impact') or '?'} | `{r['id']}` | {cls._safe(r.get('title'))} |")
        return "\n".join(out)

    @classmethod
    def _render_by_tag_summary(cls, df: pl.DataFrame) -> str:
        all_tags: dict[str, int] = {}
        for tags_str in df["tags"].to_list():
            if not tags_str:
                continue
            for t in str(tags_str).split(","):
                t = t.strip()
                if t:
                    all_tags[t] = all_tags.get(t, 0) + 1
        ordered = sorted(all_tags.items(), key=lambda kv: -kv[1])
        out = ["## Items by tag", "", "| Tag | Count |", "| --- | --- |"]
        for tag, n in ordered:
            out.append(f"| `{tag}` | {n} |")
        return "\n".join(out)

    @classmethod
    def _render_row(cls, r: dict, include_score: bool) -> str:
        score = r.get("score") or ""
        effort_lbl = EFFORT_LABEL.get(r.get("effort") or 0, "?")
        impact_lbl = r.get("impact") or "?"
        title = cls._safe(r.get("title"))
        if include_score:
            return (f"| {score} | `{r.get('status', '?')}` | {effort_lbl} | "
                    f"{impact_lbl} | `{r['id']}` | {title} |")
        return f"| `{r.get('status', '?')}` | {effort_lbl} | {impact_lbl} | `{r['id']}` | {title} |"

    @classmethod
    def _safe(cls, s: str | None) -> str:
        if not s:
            return ""
        return str(s).replace("|", "\\|")

    @classmethod
    def _fmt_date(cls, d) -> str:
        if d is None:
            return ""
        if isinstance(d, _date):
            return d.isoformat()
        return str(d)


def main() -> None:
    path = ScoreboardGenerator.regenerate()
    print(f"Wrote scoreboard: {path}")


if __name__ == "__main__":
    main()
