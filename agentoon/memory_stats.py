import os
import time
from pathlib import Path

from agentoon.config import Schema
from agentoon.workspace import MEMORY, Workspace


class MemoryEvent(Schema):
    at: float
    operation: str
    before: int
    after: int
    threshold: int
    growth: int
    digest: str


class MemoryStats:
    def __init__(self, project: Workspace, folder: Path) -> None:
        self.project = project
        self.folder = folder
        self.scope = folder.relative_to(project.root).as_posix()
        self.path = project.checked(Path(".agentoon", "digests", self.scope, "history.jsonl"))
        self.settings = project.config.memory
        self.base = self.settings.scopes.get(self.scope, self.settings.compact_after_chars)
        self.events = [MemoryEvent.model_validate_json(line) for line in project.read(self.path).splitlines()
                       if line] if self.path.is_file() else []
        self.last_compact = next((event for event in reversed(self.events) if event.operation == "compact"), None)
        self.growth = self.last_compact.growth if self.last_compact and self.settings.growth_chars else 0
        self.threshold = min(self.settings.maximum_chars, self.base + self.growth)

    def record(self, operation: str, before: int, after: int, digest: str) -> None:
        now = time.time()
        if operation == "compact" and self.last_compact and now - self.last_compact.at < self.settings.frequent_hours * 3600:
            self.growth = min(self.growth + self.settings.growth_chars, self.settings.maximum_chars - self.base)
        event = MemoryEvent(at=now, operation=operation, before=before, after=after, threshold=self.threshold,
                            growth=self.growth, digest=digest)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = (event.model_dump_json() + "\n").encode("utf-8")
        descriptor = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o666)
        try:
            if os.write(descriptor, data) != len(data):
                raise OSError(f"Short memory history append: {self.path}")
        finally:
            os.close(descriptor)

    def summary(self) -> dict[str, object]:
        path = self.project.memory_path(self.folder, MEMORY)
        return {"scope": self.scope, "characters": len(self.project.memory_log(self.folder).snapshot().text) if path.is_file() or self.project.record(self.folder) else 0,
                "threshold": self.threshold, "history": [event.model_dump(exclude={"digest"}) for event in self.events]}
