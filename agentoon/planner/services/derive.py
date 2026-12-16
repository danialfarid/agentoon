"""Per-request derivation for cards: the dependency graph, priority score +
percentile, and the effort-change events read from version history.

Ported verbatim from the original server.py handlers — it operates on plain row
dicts and never depended on Parquet, so it is backend-agnostic.
"""
from __future__ import annotations

from typing import Any

DEFAULT_EFFORT = 3
MIN_EFFORT_REMAINING = 0.5
DONE_STATUSES = ("done", "deprecated", "abandoned")
OPEN_STATUSES_FOR_RANK = ("backlog", "design", "in_progress", "blocked")


def parse_ids(raw: Any) -> list[str]:
    if not raw:
        return []
    return [t.strip() for t in str(raw).split(",") if t.strip()]


def effort_events(history_rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Per-item effort change log derived from version snapshots (ascending):
    a 'burn' when effort_done changed, a 'scope' when the estimate changed."""
    out: dict[str, list[dict[str, Any]]] = {}
    prev: dict[str, dict[str, Any]] = {}
    for rec in history_rows:
        iid = rec["id"]
        ver = rec.get("version_est") or ""
        date = ver[:10]
        cur_done = rec.get("effort_done")
        cur_eff = rec.get("effort")
        p = prev.get(iid)
        if p is not None:
            pd_done, pd_eff = p["effort_done"], p["effort"]
            if cur_done is not None and (pd_done or 0) != cur_done:
                out.setdefault(iid, []).append(
                    {"date": date, "est": ver, "kind": "burn",
                     "delta": int(cur_done) - int(pd_done or 0), "effort_done": int(cur_done)})
            if cur_eff is not None and pd_eff is not None and pd_eff != cur_eff:
                out.setdefault(iid, []).append(
                    {"date": date, "est": ver, "kind": "scope",
                     "delta": int(cur_eff) - int(pd_eff), "effort": int(cur_eff)})
        prev[iid] = {"effort_done": cur_done, "effort": cur_eff}
    return out


def attach_derived(rows: list[dict[str, Any]], history_rows: list[dict[str, Any]]) -> None:
    """Enrich each item in place with the dependency graph + effort events + the
    priority score/percentile the UI needs."""
    by_id = {r["id"]: r for r in rows}
    depends_on = {r["id"]: [d for d in parse_ids(r.get("depends_on")) if d != r["id"]] for r in rows}
    blocks: dict[str, list[str]] = {r["id"]: [] for r in rows}
    for iid, deps in depends_on.items():
        for d in deps:
            if d in blocks:
                blocks[d].append(iid)

    def imp(iid: str) -> int:
        v = by_id.get(iid, {}).get("impact")
        return int(v) if isinstance(v, (int, float)) and v else 1

    def downstream_of(iid: str) -> set[str]:
        seen: set[str] = set()
        stack = list(blocks.get(iid, ()))
        while stack:
            nxt = stack.pop()
            if nxt == iid or nxt in seen:
                continue
            seen.add(nxt)
            stack.extend(blocks.get(nxt, ()))
        seen.discard(iid)
        return seen

    events_by_id = effort_events(history_rows)

    raw_scores: dict[str, float] = {}
    for r in rows:
        iid = r["id"]
        deps = depends_on[iid]
        unmet = [d for d in deps if d in by_id and by_id[d].get("status") not in DONE_STATUSES]
        downstream = downstream_of(iid)
        unblock_weight = 1 + sum(imp(x) for x in downstream)
        effort = r.get("effort")
        effort = int(effort) if isinstance(effort, (int, float)) and effort else DEFAULT_EFFORT
        done = r.get("effort_done") or 0
        eff_remaining = max(effort - int(done), MIN_EFFORT_REMAINING)
        score = imp(iid) * unblock_weight / eff_remaining if r.get("status") not in DONE_STATUSES else 0.0
        raw_scores[iid] = score
        r["depends_on_ids"] = deps
        r["blocks"] = blocks[iid]
        r["unmet_deps"] = unmet
        r["dep_blocked"] = bool(unmet)
        r["unblock_weight"] = round(unblock_weight, 2)
        r["priority_score"] = round(score, 2)
        evs = events_by_id.get(iid, [])
        r["effort_events"] = evs
        burns = [e["date"] for e in evs if e["kind"] == "burn"]
        r["last_effort_date"] = max(burns) if burns else None

    open_scores = sorted(
        (raw_scores[r["id"]] for r in rows
         if r.get("status") in OPEN_STATUSES_FOR_RANK and raw_scores[r["id"]] > 0))
    n = len(open_scores)
    for r in rows:
        s = raw_scores[r["id"]]
        if n == 0 or s <= 0:
            r["priority_norm"] = 0.0
            continue
        below = sum(1 for x in open_scores if x < s)
        r["priority_norm"] = round((below + 0.5) / n, 3) if n else 0.0
