from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from time import time

from agentoon.config import Schema
from termdeck.config import TermdeckConfig


class Message(Schema):
    at: str
    speaker: str
    text: str
    kind: str
    echo: str = ""

    @staticmethod
    def fingerprint(text: str) -> str:
        return hashlib.sha256(text.strip().encode()).hexdigest()


class ConversationLog:
    def __init__(self, key: tuple[str, str]) -> None:
        digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        self.path = TermdeckConfig.DATA_DIR / "agentoon-conversations" / f"{digest}.jsonl"

    def descriptor(self, writing: bool) -> int:
        if writing:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.parent.resolve() != self.path.parent:
            raise ValueError("Linked conversation directory")
        mode = os.O_WRONLY | os.O_APPEND | os.O_CREAT if writing else os.O_RDONLY
        descriptor = os.open(self.path, mode | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            os.close(descriptor)
            raise ValueError("Invalid conversation log")
        return descriptor

    def append(self, speaker: str, text: str, kind: str, echo: str = "") -> None:
        try:
            message = Message(at=datetime.fromtimestamp(time(), timezone.utc).isoformat(), speaker=speaker,
                              text=text, kind=kind, echo=Message.fingerprint(echo) if echo else "")
            with os.fdopen(self.descriptor(True), "ab", buffering=0) as log:
                fcntl.flock(log, fcntl.LOCK_EX)
                line = message.model_dump_json().encode() + b"\n"
                if log.write(line) != len(line):
                    raise OSError("Incomplete conversation record")
        except (OSError, ValueError):
            logging.getLogger(__name__).exception("Could not record a delivered conversation event in %s", self.path)

    def entries(self) -> list[Message]:
        try:
            descriptor = self.descriptor(False)
        except FileNotFoundError:
            return []
        with os.fdopen(descriptor, "rb") as log:
            fcntl.flock(log, fcntl.LOCK_SH)
            return [Message.model_validate_json(line) for line in log]
