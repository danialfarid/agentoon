"""Auth HTTP layer (Phase 1): register-bootstrap, login, logout, me, and the
session-resolution dependency. Mounted only when PLANNER_MULTIUSER=1 so the
single-user app is untouched by default.

Sessions are opaque server-side rows; only sha256(token) is stored. Resolution
rejects when the user is deactivated or has no active membership, and enforces
both a sliding idle expiry and a hard absolute cap. CSRF uses a double-submit
token (helper provided for the mutation routes added in later phases).

NOTE: this phase ships identity + the permission engine; it does NOT yet enforce
permissions on the existing /api/items routes (that is Phase 3, which needs the
Parquet project_id evolution + handler rewrite).
"""
from __future__ import annotations

import datetime as _dt
import json as _json
import os
import urllib.parse
import urllib.request
from typing import Any

from fastapi import Body, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from agentoon.planner._compat import get_current_est
from agentoon.planner.db import sqlite as db
from agentoon.planner.domain.models import Membership
from agentoon.planner.services import auth as auth_svc
from agentoon.planner.services import bootstrap

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_TOKENINFO = "https://oauth2.googleapis.com/tokeninfo"

COOKIE_SESSION = "psid"
COOKIE_CSRF = "pcsrf"
IDLE_DAYS = 7
ABSOLUTE_DAYS = 30
_TS = "%Y-%m-%dT%H:%M:%S.%f"

_DB_INITED = False


def _db_path():
    return os.environ.get("PLANNER_AUTH_DB") or db.default_db_path()


def _open():
    global _DB_INITED
    conn = db.connect(_db_path())
    if not _DB_INITED:
        db.init_db(conn)
        _DB_INITED = True
    return conn


def _now() -> _dt.datetime:
    return get_current_est()


def _fmt(t: _dt.datetime) -> str:
    return t.strftime(_TS)


def _parse(s: str) -> _dt.datetime:
    return _dt.datetime.strptime(s, _TS)


def _set_cookies(resp: Response, token: str, csrf: str) -> None:
    secure = os.environ.get("PLANNER_HTTPS") == "1"
    resp.set_cookie(COOKIE_SESSION, token, httponly=True, samesite="lax", secure=secure, path="/")
    resp.set_cookie(COOKIE_CSRF, csrf, httponly=False, samesite="lax", secure=secure, path="/")


def _user_payload(conn, user) -> dict[str, Any]:
    from agentoon.planner.repos.sqlite_repos import SqliteMembershipRepo, SqliteTeamRepo
    members = SqliteMembershipRepo(conn)
    teams = SqliteTeamRepo(conn)
    roles = members.memberships_of(user.user_id)
    out_teams = []
    for tid, role in roles.items():
        t = teams.get(tid)
        out_teams.append({"team_id": tid, "role": role, "name": t["name"] if t else tid})
    return {"user_id": user.user_id, "email": user.email, "display_name": user.display_name,
            "teams": out_teams}


def resolve_session(conn, request: Request):
    """Return (user, session) for a valid cookie, or None. Rejects deactivated
    users, users with no active membership, and expired/over-cap sessions."""
    from agentoon.planner.repos.sqlite_repos import SqliteMembershipRepo, SqliteSessionRepo, SqliteUserRepo
    token = request.cookies.get(COOKIE_SESSION)
    if not token:
        return None
    sessions = SqliteSessionRepo(conn)
    s = sessions.get(auth_svc.token_hash(token))
    if not s:
        return None
    now = _now()
    if now > _parse(s.absolute_expires_est) or now > _parse(s.idle_expires_est):
        sessions.delete(s.token_hash)
        return None
    user = SqliteUserRepo(conn).get(s.user_id)
    if not user or not user.is_active:
        return None
    if not SqliteMembershipRepo(conn).memberships_of(s.user_id):
        return None  # no active membership -> no access
    # slide the idle window
    with db.tx(conn):
        sessions.touch(s.token_hash, _fmt(now + _dt.timedelta(days=IDLE_DAYS)), _fmt(now))
    return user, s


def _start_session(conn, user_id: str) -> tuple[str, str]:
    from agentoon.planner.domain.models import Session
    from agentoon.planner.repos.sqlite_repos import SqliteSessionRepo
    token = auth_svc.new_session_token()
    csrf = auth_svc.new_csrf_token()
    now = _now()
    sess = Session(token_hash=auth_svc.token_hash(token), user_id=user_id, csrf_token=csrf,
                   created_est=_fmt(now), idle_expires_est=_fmt(now + _dt.timedelta(days=IDLE_DAYS)),
                   absolute_expires_est=_fmt(now + _dt.timedelta(days=ABSOLUTE_DAYS)), last_seen_est=_fmt(now))
    with db.tx(conn):
        SqliteSessionRepo(conn).create(sess)
    return token, csrf


def register(payload: dict[str, Any] = Body(...)) -> Response:
    """Bootstrap / claim the first admin: allowed until some user has a password
    set. Creates the user (or claims a passwordless one, e.g. seeded by the
    Phase-2 backfill) and ensures the default tenant. Later users come via invite."""
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    if not email or not password:
        return JSONResponse({"detail": "email and password required"}, status_code=400)
    conn = _open()
    try:
        from agentoon.planner.repos.sqlite_repos import SqliteUserRepo
        from agentoon.planner.services import bootstrap
        credentialed = conn.execute("SELECT COUNT(*) FROM users WHERE password_hash IS NOT NULL").fetchone()[0]
        if credentialed > 0:
            return JSONResponse({"detail": "registration closed — invite required"}, status_code=403)
        with db.tx(conn):
            uid = bootstrap.ensure_admin_user(conn, email, password)
            bootstrap.ensure_default_tenant(conn, uid)
        token, csrf = _start_session(conn, uid)
        resp = JSONResponse({"ok": True, "csrf_token": csrf, **_user_payload(conn, SqliteUserRepo(conn).get(uid))},
                            status_code=201)
        _set_cookies(resp, token, csrf)
        return resp
    finally:
        conn.close()


def login(payload: dict[str, Any] = Body(...)) -> Response:
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    conn = _open()
    try:
        from agentoon.planner.repos.sqlite_repos import SqliteUserRepo
        user = SqliteUserRepo(conn).get_by_email(email)
        if not user or not user.is_active or not auth_svc.verify_password(password, user.password_hash):
            return JSONResponse({"detail": "invalid credentials"}, status_code=401)
        token, csrf = _start_session(conn, user.user_id)
        resp = JSONResponse({"ok": True, "csrf_token": csrf, **_user_payload(conn, user)})
        _set_cookies(resp, token, csrf)
        return resp
    finally:
        conn.close()


def logout(request: Request) -> Response:
    conn = _open()
    try:
        from agentoon.planner.repos.sqlite_repos import SqliteSessionRepo
        token = request.cookies.get(COOKIE_SESSION)
        if token:
            with db.tx(conn):
                SqliteSessionRepo(conn).delete(auth_svc.token_hash(token))
    finally:
        conn.close()
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_SESSION, path="/")
    resp.delete_cookie(COOKIE_CSRF, path="/")
    return resp


def me(request: Request) -> Response:
    conn = _open()
    try:
        resolved = resolve_session(conn, request)
        if not resolved:
            return JSONResponse({"detail": "not authenticated"}, status_code=401)
        user, sess = resolved
        return JSONResponse({"csrf_token": sess.csrf_token, **_user_payload(conn, user)})
    finally:
        conn.close()


# ----------------------------- Google SSO (OIDC) -----------------------------
def _google_cfg():
    return (os.environ.get("PLANNER_GOOGLE_CLIENT_ID"),
            os.environ.get("PLANNER_GOOGLE_CLIENT_SECRET"),
            os.environ.get("PLANNER_GOOGLE_REDIRECT")
            or "http://127.0.0.1:8521/api/auth/google/callback")


def google_auto_join_ok(hd, email_verified, domain_policy) -> bool:
    """Auto-join only when the Google HOSTED-DOMAIN (hd) claim is present (never a
    plain email domain — consumer Gmail has no hd), the email is verified, and the
    team domain opted into auto_join."""
    return bool(hd) and bool(email_verified) and domain_policy == "auto_join"


def google_start(request: Request) -> Response:
    cid, _secret, redirect = _google_cfg()
    if not cid:
        return JSONResponse({"detail": "Google SSO not configured"}, status_code=503)
    state = auth_svc.new_csrf_token()
    params = urllib.parse.urlencode({"client_id": cid, "redirect_uri": redirect, "response_type": "code",
                                     "scope": "openid email profile", "state": state,
                                     "access_type": "online", "prompt": "select_account"})
    resp = RedirectResponse(f"{GOOGLE_AUTH}?{params}")
    secure = os.environ.get("PLANNER_HTTPS") == "1"
    resp.set_cookie("goauth_state", state, httponly=True, samesite="lax", secure=secure, max_age=600, path="/")
    return resp


def google_callback(request: Request) -> Response:
    cid, secret, redirect = _google_cfg()
    if not cid:
        return JSONResponse({"detail": "Google SSO not configured"}, status_code=503)
    code = request.query_params.get("code")
    state = request.query_params.get("state")
    if not code or not state or state != request.cookies.get("goauth_state"):
        return JSONResponse({"detail": "bad oauth state"}, status_code=400)
    data = urllib.parse.urlencode({"code": code, "client_id": cid, "client_secret": secret,
                                   "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    try:
        tok = _json.loads(urllib.request.urlopen(urllib.request.Request(GOOGLE_TOKEN, data=data), timeout=10).read())
        info = _json.loads(urllib.request.urlopen(f"{GOOGLE_TOKENINFO}?id_token={tok['id_token']}", timeout=10).read())
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"detail": f"google auth failed: {e}"}, status_code=502)
    if info.get("aud") != cid:
        return JSONResponse({"detail": "token audience mismatch"}, status_code=400)
    conn = _open()
    try:
        uid = _google_provision(conn, info)
        if uid is None:
            return JSONResponse({"detail": "email not verified"}, status_code=403)
        token, csrf = _start_session(conn, uid)
        resp = RedirectResponse("/")
        _set_cookies(resp, token, csrf)
        resp.delete_cookie("goauth_state", path="/")
        return resp
    finally:
        conn.close()


def _google_provision(conn, claims) -> str | None:
    from agentoon.planner.repos.sqlite_repos import SqliteMembershipRepo, SqliteUserRepo
    if str(claims.get("email_verified")).lower() not in ("true", "1"):
        return None
    sub, email, hd = claims.get("sub"), claims.get("email"), claims.get("hd")
    users = SqliteUserRepo(conn)
    row = conn.execute("SELECT user_id FROM external_identities WHERE provider='google' AND external_id=?",
                       (sub,)).fetchone()
    with db.tx(conn):
        if row:
            uid = row["user_id"]
        else:
            existing = users.get_by_email(email)
            if existing:                                  # link Google to an existing account
                uid = existing.user_id
            else:
                uid = bootstrap.slugify(email)
                if users.get(uid):
                    uid = f"{uid}-{str(sub)[-6:]}"
                users.create(uid, email, claims.get("name"), None, auth_provider="google")
            conn.execute("INSERT OR IGNORE INTO external_identities(provider, external_id, user_id)"
                         " VALUES('google',?,?)", (sub, uid))
        if hd:                                            # hd-verified domain auto-join (viewer only)
            dom = conn.execute("SELECT team_id, policy FROM team_domains"
                               " WHERE lower(domain)=lower(?) AND verified=1", (hd,)).fetchone()
            if dom and google_auto_join_ok(hd, True, dom["policy"]):
                SqliteMembershipRepo(conn).add(Membership(dom["team_id"], uid, "viewer"))
    return uid


def attach(app) -> None:
    """Register the auth routes directly on the app (matches server.py's style)."""
    app.post("/api/auth/register")(register)
    app.post("/api/auth/login")(login)
    app.post("/api/auth/logout")(logout)
    app.get("/api/auth/me")(me)
    app.get("/api/auth/google/start")(google_start)
    app.get("/api/auth/google/callback")(google_callback)
