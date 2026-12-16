"""Request-time enforcement facade (Phase 3). Framework-free: it raises
`AccessError(status, detail)` which the web layer maps to an HTTP response.

ONE place that turns a request into an `Access` object. When PLANNER_MULTIUSER is
off, Access is a permissive no-op so single-user behavior is byte-identical. When
on, every read/write resolves through the single `effective_level()`:

  - list = only cards the principal can VIEW; the dependency/priority graph is
    derived over the VISIBLE set and references are redacted to it (no hidden-card
    ids/scores leak).
  - get/history/comments/upsert = 404 if not visible, 403 if under-permitted.
  - create stamps project_id from the active context (never the body) + mints the id;
    update authorizes against the existing card's project.
  - mutations require a valid CSRF token + same-origin.

`request` is duck-typed (anything with `.cookies` and `.headers`) so this module
never imports the web framework.
"""
from __future__ import annotations

import hmac
import os
import uuid
from typing import Any

from agentoon.planner.repos.sqlite_cards import SqliteCardRepo
from agentoon.planner.repos.sqlite_repos import SqliteGrantRepo, SqliteMembershipRepo, SqliteProjectRepo
from agentoon.planner.services import cards as card_svc
from agentoon.planner.services.access import load_project_access
from agentoon.planner.services.authz import effective_level
from agentoon.planner.services.derive import attach_derived
from agentoon.planner.domain.values import Level, REQUIRED
from agentoon.planner.wiring import build_principal

COOKIE_SESSION = "psid"
COOKIE_CSRF = "pcsrf"
HEADER_CSRF = "x-csrf-token"
DEFAULT_TEAM = "default"


class AccessError(Exception):
    """Carries an HTTP-ish status the web layer maps to a response (no framework dep)."""
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def multiuser_on() -> bool:
    return os.environ.get("PLANNER_MULTIUSER") == "1"


def access(request, conn) -> "Access":
    if not multiuser_on():
        return Access(conn, None)
    from agentoon.planner import auth_api
    resolved = auth_api.resolve_session(conn, request)
    if not resolved:
        raise AccessError(401, "not authenticated")
    user, _sess = resolved
    members = SqliteMembershipRepo(conn)
    active_team = request.cookies.get("pteam") or request.headers.get("x-team") or DEFAULT_TEAM
    active_project = request.cookies.get("pproj") or request.headers.get("x-project")
    principal = build_principal(members, user.user_id, active_team_id=active_team,
                               active_project_id=active_project)
    return Access(conn, principal)


def _redact(rows: list[dict[str, Any]], visible_ids: set[str]) -> None:
    """Per-viewer redaction of cross-card references to the visible set."""
    for r in rows:
        all_deps = r.get("depends_on_ids", []) or []
        deps = [d for d in all_deps if d in visible_ids]
        if len(deps) != len(all_deps):
            r["hidden_deps"] = len(all_deps) - len(deps)
        r["depends_on_ids"] = deps
        r["blocks"] = [b for b in (r.get("blocks") or []) if b in visible_ids]
        r["unmet_deps"] = [d for d in (r.get("unmet_deps") or []) if d in visible_ids]
        if r.get("depends_on"):
            kept = [d.strip() for d in str(r["depends_on"]).split(",") if d.strip() in visible_ids]
            r["depends_on"] = ",".join(kept) if kept else None
        bb = r.get("blocked_by")
        if bb and bb not in visible_ids:
            r["blocked_by"] = None


class Access:
    def __init__(self, conn, principal) -> None:
        self.conn = conn
        self.p = principal
        self.cache: dict = {}

    @property
    def enabled(self) -> bool:
        return self.p is not None

    def _paccess(self, project_id):
        return load_project_access(SqliteProjectRepo(self.conn), SqliteGrantRepo(self.conn), project_id)

    def _level(self, card: dict) -> Level:
        return effective_level(self.p, self._paccess(card.get("project_id")), cache=self.cache)

    # --- reads ---
    def list_rows(self, history_rows: list[dict]) -> list[dict]:
        all_cards = SqliteCardRepo(self.conn).all_cards()
        if not self.enabled:
            attach_derived(all_cards, history_rows)
            return all_cards
        visible = [c for c in all_cards if self._level(c) >= Level.VIEW]
        attach_derived(visible, history_rows)          # derive over the visible set (per-viewer)
        _redact(visible, {c["id"] for c in visible})
        for c in visible:
            lvl = self._level(c)
            c["my_level"], c["can_edit"], c["can_admin"] = lvl.name, lvl >= Level.EDIT, lvl >= Level.ADMIN
        return visible

    def visible_ids(self) -> set[str] | None:
        """The set of card ids the principal can VIEW, or None when disabled (=all)."""
        if not self.enabled:
            return None
        return {c["id"] for c in SqliteCardRepo(self.conn).all_cards() if self._level(c) >= Level.VIEW}

    def require(self, card_id: str, action: str) -> dict | None:
        """Enabled: 404 if not visible, 403 if under-permitted. Disabled: no-op."""
        if not self.enabled:
            return None
        card = SqliteCardRepo(self.conn).get(card_id)
        if card is None:
            raise AccessError(404, "not found")
        lvl = self._level(card)
        if lvl < Level.VIEW:
            raise AccessError(404, "not found")
        if lvl < REQUIRED[action]:
            raise AccessError(403, "forbidden")
        return card

    # --- writes ---
    def upsert(self, payload: dict[str, Any]) -> dict:
        repo = SqliteCardRepo(self.conn)
        try:
            if not self.enabled:
                return card_svc.upsert_card(repo, payload)
            item_id = str(payload.get("id") or "").strip()
            existing = repo.get(item_id) if item_id else None
            if existing is None:
                return self._create(repo, payload)
            lvl = self._level(existing)                 # authorize against EXISTING project
            if lvl < Level.VIEW:
                raise AccessError(404, "not found")
            if lvl < Level.EDIT:
                raise AccessError(403, "forbidden")
            saved = card_svc.upsert_card(repo, payload, edited_by=self.p.user_id)
            from agentoon.planner.services import audit
            audit.log_card(self.conn, self.p.user_id, saved, "item.update")
            return saved
        except card_svc.CardValidationError as e:
            raise AccessError(400, str(e))

    def _create(self, repo, payload: dict[str, Any]) -> dict:
        from agentoon.planner.domain.cards import STATUS_CODE_BY_NAME
        proj = self.p.active_project_id
        if not proj:
            raise AccessError(400, "no active project selected")
        pa = self._paccess(proj)
        if pa is None:
            raise AccessError(400, "unknown active project")
        if effective_level(self.p, pa, cache=self.cache) < Level.EDIT:
            raise AccessError(403, "forbidden")
        status = payload.get("status")
        if status is not None and status not in STATUS_CODE_BY_NAME:
            raise AccessError(400, f"unknown status: {status}")
        # server-mint the id (ignore any body id/project_id), stamp anchor + owner
        row: dict[str, Any] = {"id": f"{proj}:{uuid.uuid4().hex[:8]}",
                               "project_id": proj, "created_by": self.p.user_id}
        for f in card_svc.EDITABLE_FIELDS:
            if f in payload:
                row[f] = card_svc.coerce_field(f, payload[f])
        saved = repo.save(row, edited_by=self.p.user_id)
        from agentoon.planner.services import audit
        audit.log_card(self.conn, self.p.user_id, saved, "item.create")
        return saved

    # --- sprints ---
    def require_team_write(self) -> None:
        if not self.enabled:
            return
        if self.p.team_roles.get(self.p.active_team_id or DEFAULT_TEAM) not in ("admin", "editor"):
            raise AccessError(403, "forbidden")

    # --- CSRF / origin ---
    def check_csrf(self, request) -> None:
        if not self.enabled:
            return
        cookie = request.cookies.get(COOKIE_CSRF) or ""
        header = request.headers.get(HEADER_CSRF) or ""
        if not cookie or not hmac.compare_digest(cookie, header):
            raise AccessError(403, "bad csrf token")
        origin = request.headers.get("origin")
        if origin:
            host = request.headers.get("host") or ""
            if host and host not in origin:
                raise AccessError(403, "bad origin")
