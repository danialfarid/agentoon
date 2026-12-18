import fcntl
import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentoon.status_log import Milestone, StatusLog
from agentoon.workspace import Workspace


class Activity:
    filename = ".activity.json"
    lockname = ".activity.lock"
    generic = re.compile(r"^(?:working|queued|waiting|waiting for workers|waiting for your answer|reviewing|reviewing child results|continuing|continuing with your answer)[.!…]*$", re.I)
    waiting = re.compile(r"^(?:queued|waiting|waiting for workers|waiting for your answer)[.!…]*$", re.I)
    max_sample_gap = 15.0

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def path(self, name: str) -> Path:
        path = self.folder / name
        if self.folder.resolve() != self.folder or path.is_symlink():
            raise ValueError("Symlinked task activity")
        return path

    @classmethod
    def meaningful(cls, text: str) -> bool:
        return bool(text and not cls.generic.match(text))

    @staticmethod
    def timestamp(seconds: float) -> str:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")

    def read(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path(self.filename).read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, UnicodeError):
            return {}

    def updates(self) -> list[Milestone]:
        return self.legacy_updates(self.read())[:3]

    def legacy_updates(self, record: dict[str, Any]) -> list[Milestone]:
        raw = record.get("updates")
        if isinstance(raw, list):
            return [{"text": item["text"], "at": item["at"]} for item in raw
                    if isinstance(item, dict) and isinstance(item.get("text"), str)
                    and self.meaningful(item["text"]) and isinstance(item.get("at"), str)]
        try:
            path = self.path(".progress")
            text = path.read_text(encoding="utf-8").strip()
            if self.meaningful(text):
                return [{"text": text, "at": self.timestamp(path.stat().st_mtime)}]
        except (OSError, ValueError, UnicodeError, OverflowError):
            pass
        return []

    def history(self, log: StatusLog) -> list[Milestone]:
        entries = self.legacy_updates(self.read()) + log.entries()
        return log.merge([entry for entry in entries if self.meaningful(entry["text"])])

    def milestone(self, text: str, seconds: float, log: StatusLog | None = None) -> None:
        if not self.meaningful(text):
            return
        lockpath = self.path(self.lockname)
        descriptor = os.open(lockpath, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = self.path(self.filename)
            record = self.read()
            updates = self.legacy_updates(record)
            entry: Milestone = {"text": text, "at": self.timestamp(seconds)}
            if log is not None:
                entry["at"] = datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="microseconds")
                backfill = log.merge(updates) if not record.get(log.backfill_flag) else []
                log.append([*reversed(backfill), entry])
                record[log.backfill_flag] = True
            updates.insert(0, entry)
            record["updates"] = updates[:3]
            Workspace.save(path, json.dumps(record))

    def preserve_legacy(self) -> None:
        descriptor = os.open(self.path(self.lockname), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            record = self.read()
            if isinstance(record.get("updates"), list):
                return
            updates = self.updates()
            if updates:
                record["updates"] = updates
                Workspace.save(self.path(self.filename), json.dumps(record))

    @staticmethod
    def number(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    def observe(self, session: str, processing_since: object, now: float) -> float | None:
        valid = bool(session and self.number(processing_since) and 0 < processing_since <= now)
        if not valid and not self.path(self.filename).is_file():
            return None
        descriptor = os.open(self.path(self.lockname), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            record = self.read()
            total = record.get("active_seconds")
            if not self.number(total) or total < 0:
                total = None
            sample = record.get("sample")
            if isinstance(sample, dict) and self.number(sample.get("at")) and sample["at"] > now:
                return total
            if valid:
                if (isinstance(sample, dict) and sample.get("session") == session
                        and sample.get("processing_since") == processing_since
                        and self.number(sample.get("at"))):
                    gap = now - sample["at"]
                    if gap < 0:
                        return total
                    if 0 <= gap <= self.max_sample_gap:
                        total = (total or 0) + gap
                record["sample"] = {"session": session, "processing_since": processing_since, "at": now}
            else:
                if "sample" not in record:
                    return total
                record.pop("sample", None)
            record["active_seconds"] = total
            Workspace.save(self.path(self.filename), json.dumps(record))
            return total
