"""Phase-2 tenancy backfill: seed the default team/project/admin and anchor every
existing card to the default project. Idempotent; safe to re-run.

    python -m agentoon.planner.backfill_tenancy
    PLANNER_ADMIN_EMAIL=me@co.com PLANNER_ADMIN_PASSWORD=secret python -m agentoon.planner.backfill_tenancy

If no password is given the admin is created passwordless; claim it later by
POSTing the same email + a password to /api/auth/register.
"""
from __future__ import annotations

import os

from agentoon.planner.db import sqlite as db
from agentoon.planner.services.bootstrap import backfill_default_tenant


def main() -> int:
    email = os.environ["PLANNER_ADMIN_EMAIL"]
    password = os.environ.get("PLANNER_ADMIN_PASSWORD") or None
    path = os.environ.get("PLANNER_AUTH_DB") or db.default_db_path()
    conn = db.connect(path)
    db.init_db(conn)
    result = backfill_default_tenant(conn, email=email, password=password)
    n_null = conn.execute("SELECT COUNT(*) FROM cards WHERE project_id IS NULL").fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    print(f"backfilled {path}:")
    print(f"  admin user      : {result['admin']}" + ("" if password else "  (passwordless — claim via /api/auth/register)"))
    print(f"  cards stamped   : project_id={result['project_stamped']} created_by={result['created_by_stamped']}")
    print(f"  verify          : {total} cards, {n_null} still NULL project_id")
    conn.close()
    return 1 if n_null else 0


if __name__ == "__main__":
    raise SystemExit(main())
