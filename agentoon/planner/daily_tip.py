"""Daily tip generation — the snarky-cofounder voice in the header banner.

Two paths:
  * ``get_tip(date, n, state)`` — synchronous, never blocks on a network call.
    Returns the cached tip for the date if present, else a deterministic
    static tip (project-state-aware) which it also caches. ``n`` lets the UI
    ask for "another for today" without overwriting the canonical cached one.
  * ``generate_and_cache_llm()`` — the cron entry point (``python -m
    agentoon.planner.daily_tip``). Tries the local Claude CLI for a fresh tip, falls
    back to static, and writes the result to the cache so the next page load
    serves it instantly.

Persona is fixed: a snarky-but-fond cofounder who has seen your backlog.
"""
from __future__ import annotations

import datetime
import subprocess
from typing import Any

import polars as pl

from agentoon.planner._compat import get_current_est
from agentoon.planner.daily_tip_store import PlannerDailyTip
from agentoon.planner.planner_store import PlannerItem

PERSONA = "tip of the day"

# Static fallback pool — upbeat, general, phrased only in the positive.
# {points} {pct} are filled from project state; templates needing a value we
# lack are filtered out before the deterministic pick.
STATEFUL_TIPS: tuple[str, ...] = (
    "{points} points yesterday — momentum looks good on you.",
    "Yesterday gave you {points} points. Today is wide open.",
    "{points} points logged and the streak keeps glowing.",
    "{pct}% of the way there. Every step counts.",
)
GENERIC_TIPS: tuple[str, ...] = (
    "Tiny steps stack into mountains. Take one today.",
    "Curiosity is a renewable resource. Spend it freely.",
    "Today is a great day to make something slightly better.",
    "Momentum loves a quick win. Grab one.",
    "Every expert was once a beginner who kept going.",
    "A clear mind ships clean work. Breathe, then build.",
    "Small wins compound. Stack three today.",
    "Ship it, then polish it. Future you will smile.",
    "Great work starts with one honest hour.",
    "Ideas grow when you water them with action.",
    "Done today beats perfect someday.",
    "Make it work, make it pretty, make it fast — in that order.",
    "Your future self is cheering for the work you do now.",
    "Energy follows attention. Point it at one thing.",
    "Every commit is a tiny act of optimism.",
    "Build something today that makes tomorrow lighter.",
    "Progress hides in the quiet, steady hours. Enjoy them.",
    "The best ideas arrive mid-stride. Keep moving.",
    "A walk fixes more bugs than you would expect.",
    "Celebrate the small stuff. It adds up fast.",
)


def compute_project_state() -> dict[str, Any]:
    """Cheap snapshot of the board for tip personalization."""
    try:
        df = PlannerItem.scan_all().collect()
    except Exception:
        return {"points_today": 0, "done": 0, "open": 0, "total": 0, "pct": 0}
    yesterday = (get_current_est().date() - datetime.timedelta(days=1)).isoformat()
    total = df.height
    done = int(df.filter(pl.col("status") == "done").height)
    open_n = int(df.filter(pl.col("status").is_in(["backlog", "design", "in_progress", "blocked"])).height)
    # count-based completion — effort estimates are too sparsely populated for
    # an effort-weighted % to read meaningfully on the whole board
    pct = round(100 * done / total) if total else 0
    # the tips talk about "yesterday" (DESIGN §6), so report the prior day's burn
    points_yesterday = _points_logged_on(yesterday)
    return {"points_yesterday": points_yesterday, "done": done, "open": open_n, "total": total, "pct": pct}


def _points_logged_on(date_iso: str) -> int:
    """Sum of positive effort_done deltas recorded on a given calendar date,
    derived from the item version history."""
    try:
        from agentoon.planner.history_store import PlannerItemHistory
        h = (PlannerItemHistory.scan_all()
             .select(["id", "version_est", "effort_done"]).collect())
    except Exception:
        return 0
    if h.is_empty():
        return 0
    h = h.sort(["id", "version_est"])
    total = 0
    last_by_id: dict[str, int] = {}
    for r in h.iter_rows(named=True):
        iid, ver = r["id"], r["version_est"] or ""
        cur = r["effort_done"] or 0
        prev = last_by_id.get(iid)
        if prev is not None and ver[:10] == date_iso and cur > prev:
            total += cur - prev
        last_by_id[iid] = cur
    return total


def _fill(template: str, state: dict[str, Any]) -> str:
    return template.format(
        points=state.get("points_yesterday", 0),
        pct=state.get("pct", 0),
        leftpct=max(0, 100 - state.get("pct", 0)),
        done=state.get("done", 0),
        open=state.get("open", 0),
    )


def _seed_for(date_iso: str) -> int:
    return int(date_iso.replace("-", "") or "0")


def static_tip(date_iso: str, n: int, state: dict[str, Any]) -> str:
    """Deterministic static tip for a date. ``n`` rotates to 'another for
    today' without changing the date's canonical pick."""
    pool: list[str] = list(GENERIC_TIPS)
    if state.get("points_yesterday", 0) > 0:
        pool = list(STATEFUL_TIPS) + pool
    elif state.get("total", 0) > 0:
        pool = [t for t in STATEFUL_TIPS if "{points}" not in t] + pool
    idx = (_seed_for(date_iso) + max(0, n)) % len(pool)
    return _fill(pool[idx], state)


def _llm_tip(state: dict[str, Any]) -> str | None:
    """Best-effort fresh tip from the local Claude CLI. Returns None on any
    failure (missing binary, timeout, empty output) so callers fall back."""
    prompt = (
        "Write ONE upbeat tip of the day (max 18 words, single line, no quotes, no preamble). "
        "Keep it warm, encouraging, and phrased only in the positive — avoid the words "
        "not, no, never, don't. It can be a fun fact, a bit of wisdom, or a nudge toward momentum; "
        "it need not be about work. You may, if it fits naturally, reference that "
        f"{state.get('points_yesterday', 0)} points were logged yesterday."
    )
    try:
        res = subprocess.run(
            ["claude", "-p", prompt],
            capture_output=True, text=True, timeout=45,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    line = (res.stdout or "").strip().splitlines()
    tip = (line[0] if line else "").strip().strip('"').strip()
    return tip or None


def get_tip(date_iso: str | None = None, n: int = 0,
            state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Synchronous tip for the banner. Never calls the network. ``n>0`` asks
    for an alternate static tip for today (not cached)."""
    date_iso = date_iso or get_current_est().date().isoformat()
    state = state or compute_project_state()
    if n and n > 0:
        return {"tip_date": date_iso, "tip": static_tip(date_iso, n, state),
                "persona": PERSONA, "source": "static"}
    cached = PlannerDailyTip.get_for_date(date_iso)
    if cached and cached.get("tip"):
        return cached
    tip = static_tip(date_iso, 0, state)
    try:
        PlannerDailyTip.put(date_iso, tip, PERSONA, "static")
    except Exception:
        pass
    return {"tip_date": date_iso, "tip": tip, "persona": PERSONA, "source": "static"}


def generate_and_cache_llm(date_iso: str | None = None) -> dict[str, Any]:
    """Cron entry point: try the LLM, fall back to static, overwrite the
    cache for the date so the next page load serves the fresh tip."""
    date_iso = date_iso or get_current_est().date().isoformat()
    state = compute_project_state()
    tip = _llm_tip(state)
    source = "llm" if tip else "static"
    if not tip:
        tip = static_tip(date_iso, 0, state)
    PlannerDailyTip.put(date_iso, tip, PERSONA, source)
    return {"tip_date": date_iso, "tip": tip, "persona": PERSONA, "source": source}


def main() -> None:
    out = generate_and_cache_llm()
    print(f"[daily_tip] {out['tip_date']} ({out['source']}): {out['tip']}")


if __name__ == "__main__":
    main()
