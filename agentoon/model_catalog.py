import http.client
import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import ID_PATTERN

MAX_CATALOG_BYTES = 4 * 1024 * 1024
HTTP_TIMEOUT_SECONDS = 5.0
HTTP_CACHE_SECONDS = 5.0
_MODEL_ID = re.compile(ID_PATTERN)
_EFFORT = re.compile(r"[a-z]+")
_CODEX_FAMILY = re.compile(r"gpt-([0-9]+(?:\.[0-9]+)*)-(luna|terra|sol|astra)")
_CLAUDE_FAMILY = re.compile(r"claude-(haiku|sonnet|opus|fable)(?:-([0-9]+(?:-[0-9]+)*))?")
_desktop_models: dict[tuple[int, str], dict[str, list[str]]] = {}
_http_cache: dict[tuple[int, str], tuple[float, dict[str, list[str]] | None]] = {}


def _rows(payload: Any, *, codex_cache: bool) -> dict[str, list[str]] | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        return None
    rows = payload["models"]
    result: dict[str, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict) or (codex_cache and row.get("visibility") != "list"):
            continue
        model = row.get("slug" if codex_cache else "id")
        levels = row.get("supported_reasoning_levels" if codex_cache else "reasoning_efforts")
        if not isinstance(model, str) or not _MODEL_ID.fullmatch(model) or not isinstance(levels, list):
            continue
        efforts: list[str] = []
        for level in levels:
            effort = level.get("effort" if codex_cache else "value") if isinstance(level, dict) else None
            if isinstance(effort, str) and _EFFORT.fullmatch(effort) and effort not in efforts:
                efforts.append(effort)
        if efforts:
            existing = result.setdefault(model, [])
            existing.extend(effort for effort in efforts if effort not in existing)
    if result or (not codex_cache and not rows):
        return result
    return None


@lru_cache(maxsize=32)
def _read_codex(path: Path, stat_key: tuple[int, int, int, int, int]) -> dict[str, list[str]] | None:
    try:
        with path.open("rb") as source:
            data = source.read(MAX_CATALOG_BYTES + 1)
        if len(data) > MAX_CATALOG_BYTES:
            return None
        return _rows(json.loads(data), codex_cache=True)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return None


def _codex_catalog(path: Path) -> dict[str, list[str]] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    if stat.st_size > MAX_CATALOG_BYTES:
        return None
    return _read_codex(path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))


def _termdeck_catalog(provider: str, port: int) -> dict[str, list[str]] | None:
    key = (port, provider)
    now = time.monotonic()
    cached = _http_cache.get(key)
    if cached is not None and now - cached[0] < HTTP_CACHE_SECONDS:
        return cached[1]
    result: dict[str, list[str]] | None = None
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=HTTP_TIMEOUT_SECONDS)
    try:
        connection.request("GET", f"/api/agents/{provider}/models")
        response = connection.getresponse()
        if response.status == 200:
            data = response.read(MAX_CATALOG_BYTES + 1)
            if len(data) <= MAX_CATALOG_BYTES:
                result = _rows(json.loads(data), codex_cache=False)
    except (OSError, http.client.HTTPException, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        pass
    finally:
        connection.close()
    if len(_http_cache) >= 128:
        _http_cache.clear()
    _http_cache[key] = (time.monotonic(), result)
    return result


def discover(provider: str, *, termdeck_port: int | None, codex_home: Path | None = None) -> dict[str, list[str]] | None:
    if provider not in {"codex", "claude"}:
        return None
    catalog = _desktop_models.get((termdeck_port, provider)) if termdeck_port and codex_home is None else None
    desktop = termdeck_port is not None and str(termdeck_port) == os.getenv("AGENTOON_DESKTOP_PORT")
    if desktop and catalog is None and codex_home is None:
        catalog = _termdeck_catalog(provider, termdeck_port)
    if provider == "codex" and catalog is None:
        home = codex_home if codex_home is not None else Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        catalog = _codex_catalog(home / "models_cache.json")
    if catalog is None and termdeck_port is not None:
        catalog = _termdeck_catalog(provider, termdeck_port)
    return {model: efforts.copy() for model, efforts in catalog.items()} if catalog is not None else None


def latest_by_family(available: Mapping[str, Sequence[str]]) -> dict[str, str]:
    winners: dict[str, tuple[tuple[int, ...], str]] = {}
    for exact in available:
        provider, separator, model = exact.partition(":")
        if not separator:
            continue
        if provider == "codex":
            match = _CODEX_FAMILY.fullmatch(model)
            if not match:
                continue
            version, family = match.groups()
            parts = version.split(".")
            if any(len(part) >= 8 for part in parts):
                continue
            rank = tuple(int(part) for part in parts)
        elif provider == "claude":
            match = _CLAUDE_FAMILY.fullmatch(model)
            if model in {"haiku", "sonnet", "opus", "fable"}:
                family, version = model, None
            elif match:
                family, version = match.groups()
            else:
                continue
            parts = version.split("-") if version else []
            if any(len(part) >= 8 for part in parts):
                continue
            rank = tuple(int(part) for part in parts)
        else:
            continue
        key = f"{provider}:{family}"
        candidate = (rank, exact)
        if key not in winners or candidate > winners[key]:
            winners[key] = candidate
    return {family: candidate[1] for family, candidate in winners.items()}
