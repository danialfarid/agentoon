"""Tiny dependency-free test runner (pytest not installed). Discovers every
``test_*`` function in the tests package and runs it.

    python -m agentoon.planner.tests.run_all
"""
from __future__ import annotations

import importlib
import pkgutil
import traceback

import agentoon.planner.tests as tests_pkg


def main() -> int:
    passed = failed = 0
    failures: list[str] = []
    for mod in pkgutil.iter_modules(tests_pkg.__path__):
        if not mod.name.startswith("test_"):
            continue
        module = importlib.import_module(f"agentoon.planner.tests.{mod.name}")
        for name in sorted(dir(module)):
            if not name.startswith("test_"):
                continue
            fn = getattr(module, name)
            if not callable(fn):
                continue
            try:
                fn()
                passed += 1
            except Exception:
                failed += 1
                failures.append(f"{mod.name}.{name}\n{traceback.format_exc()}")
    print(f"\n{'='*60}\n{passed} passed, {failed} failed")
    for f in failures:
        print(f"\n--- FAIL {f}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
