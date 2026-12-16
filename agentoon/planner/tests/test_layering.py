"""Boundary guard: the domain and services layers must never import a query
language or the web framework. This is the cheap enforcement that keeps SQL/
Polars out of everything above the repos.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BANNED = {
    "domain": ("polars", "sqlite3", "fastapi"),
    "services": ("polars", "sqlite3", "fastapi"),
}


def _imports(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if l.strip().startswith(("import ", "from ")))


def test_domain_and_services_have_no_forbidden_imports():
    problems = []
    for pkg, banned in BANNED.items():
        for path in (ROOT / pkg).glob("*.py"):
            imports = _imports(path.read_text(encoding="utf-8"))
            for mod in banned:
                if f"import {mod}" in imports or f"from {mod}" in imports:
                    problems.append(f"{pkg}/{path.name} imports {mod}")
    assert not problems, "layering violations: " + "; ".join(problems)
