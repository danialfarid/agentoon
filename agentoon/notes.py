import fcntl
import hashlib
from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator

from agentoon.config import Schema, Text
from agentoon.workspace import MEMORY, Workspace


class MemoryEdit(Schema):
    op: Literal["add", "update", "remove"]
    old: Text | None = None
    text: Text | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if (self.old is not None) != (self.op != "add") or (self.text is not None) != (self.op != "remove"):
            raise ValueError("add needs text, update needs old and text, remove needs old")
        if any(len(value.splitlines()) != 1 for value in (self.old, self.text) if value):
            raise ValueError("Memory edits address one complete line at a time")
        return self


class DomainNotes:
    @staticmethod
    def revise(current: str, edits: list[MemoryEdit]) -> str:
        lines = current.splitlines()
        for edit in edits:
            if edit.op == "add":
                if edit.text not in lines:
                    lines.append(edit.text)
                continue
            matches = [index for index, line in enumerate(lines) if line.strip() == edit.old]
            if len(matches) != 1:
                raise ValueError("Expected one exact match in domain memory. Check for duplicate or stale notes.")
            index = matches[0]
            if edit.op == "remove":
                del lines[index]
            else:
                lines[index] = edit.text
        return "\n".join(lines).strip()

    @staticmethod
    def fingerprint(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    @classmethod
    def apply(cls, project: Workspace, folder: Path, edits: list[MemoryEdit], reply: Path) -> None:
        receipt = reply.with_suffix(".memory")
        with (project.root / ".agentoon.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = project.memory_path(folder, MEMORY)
            current = project.read(path) if path.exists() else ""
            request = cls.fingerprint(project.read(reply))
            if receipt.is_file() and project.read(receipt) == request + " " + cls.fingerprint(current):
                return
            updated = cls.revise(current, edits)
            project.create_memory(folder)
            project.save(receipt, request + " " + cls.fingerprint(updated))
            if current != updated:
                project.save_memory(folder, memory=updated)
