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

from agentoon.config import SETTINGS, Schema
from agentoon.storage import ProjectStore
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
        self.request_id = ""
        root = Path(key[0])
        if (root / SETTINGS).is_file() and (directory := ProjectStore(root).paths.get(key[1])):
            self.path = directory / "conversation.jsonl"
            self.request_id = key[1]
            return
        digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        self.path = TermdeckConfig.DATA_DIR / "agentoon-conversations" / f"{digest}.jsonl"

    def descriptor(self, writing: bool) -> int:
        if writing:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.parent.resolve() != self.path.parent:
            raise ValueError("Linked conversation directory")
        mode = os.O_RDWR | os.O_APPEND | os.O_CREAT if writing else os.O_RDONLY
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
                line = self.encode(message)
                if log.write(line) != len(line):
                    raise OSError("Incomplete conversation record")
        except (OSError, ValueError):
            logging.getLogger(__name__).exception("Could not record a delivered conversation event in %s", self.path)

    def encode(self, message: Message) -> bytes:
        data = message.model_dump()
        if self.request_id:
            data["request_id"] = self.request_id
        return (json.dumps(data, ensure_ascii=False) + "\n").encode()

    def decode(self, lines: list[bytes]) -> list[Message]:
        records = (json.loads(line) for line in lines)
        return [Message.model_validate(row) for row in records if row.pop("request_id", "") == self.request_id]

    def capture(self, messages: list[Message]) -> None:
        if not self.request_id or not messages:
            return
        with os.fdopen(self.descriptor(True), "a+b") as log:
            fcntl.flock(log, fcntl.LOCK_EX)
            log.seek(0)
            existing = {self.encode(event) for event in self.decode(log.readlines())}
            log.writelines(line for line in dict.fromkeys(map(self.encode, messages)) if line not in existing)
            log.flush()

    def entries(self) -> list[Message]:
        try:
            descriptor = self.descriptor(False)
        except FileNotFoundError:
            return []
        with os.fdopen(descriptor, "rb") as log:
            fcntl.flock(log, fcntl.LOCK_SH)
            return self.decode(log.readlines())
