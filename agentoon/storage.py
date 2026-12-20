from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterator

from pydantic import BaseModel, ConfigDict, Field

from agentoon.config import Assignment, Scope
from agentoon.memory_log import MemoryConflict, MemoryLog, MemorySnapshot
from agentoon.task_description import TaskDescription


class RequestRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    parent: str | None = None
    scope: Scope
    plan: TaskDescription
    goal: str
    assignment: Assignment | None = None
    response: str = ""
    memory: str = ""
    knowledge: str = ""
    generation: int = 0
    operation: str | None = None
    created: float = Field(default_factory=time.time)
    modified: float = Field(default_factory=time.time)
    noted: float = Field(default_factory=time.time)

    def markdown(self) -> str:
        values = self.model_dump(mode="json", exclude_none=True, exclude={"memory", "knowledge"})
        brief = values["plan"].pop("description", self.goal)
        if self.goal == brief:
            values.pop("goal")
        return "---\n" + json.dumps(values, ensure_ascii=False, indent=2) + "\n---\n" + brief + "\n"

    @classmethod
    def parse_markdown(cls, raw: str) -> RequestRecord:
        header, boundary, body = raw.removeprefix("---\n").partition("\n---\n")
        if not boundary:
            raise ValueError("Invalid request.md header")
        values = json.loads(header)
        values["plan"]["description"] = body.removesuffix("\n")
        values.setdefault("goal", values["plan"]["description"])
        return cls.model_validate(values)


class ProjectStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.base = root / ".oo/requests"
        self.records: dict[str, RequestRecord] = {}
        self.paths: dict[str, Path] = {}
        self.reload()

    @staticmethod
    def checked(path: Path) -> Path:
        if path.resolve() != path or path.is_symlink() or (path.is_file() and path.stat().st_nlink != 1):
            raise ValueError(f"Unsafe request storage path: {path}")
        return path

    @staticmethod
    def write(path: Path, text: str) -> None:
        ProjectStore.checked(path)
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        Path(out.name).replace(path)

    @staticmethod
    @contextmanager
    def lock(folder: Path) -> Iterator[None]:
        fd = os.open(ProjectStore.checked(folder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @staticmethod
    @lru_cache(maxsize=128)
    def parsed(path: Path, stamp: tuple[int, int, int, int]) -> tuple[RequestRecord, ...]:
        raw = path.read_text(encoding="utf-8")
        if path.name == "request.md":
            return (RequestRecord.parse_markdown(raw),)
        return tuple(RequestRecord.model_validate_json(line) for line in raw.splitlines() if line.strip())

    @classmethod
    def read(cls, path: Path) -> tuple[RequestRecord, ...]:
        try:
            info = cls.checked(path).stat()
        except FileNotFoundError:
            return ()
        return cls.parsed(path, (info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size))

    def reload(self) -> None:
        self.records.clear()
        self.paths.clear()
        if not self.checked(self.base).is_dir():
            return
        for directory in sorted(self.base.iterdir()):
            if not directory.is_dir() or directory.name.startswith("."):
                continue
            roots = self.read(directory / "request.md")
            if not roots:
                continue
            main, = roots
            if main.parent:
                raise ValueError("Top-level request cannot have a parent")
            for record in (*roots, *self.read(directory / "requests.jsonl")):
                if not record.id or any(part in ("", ".", "..") for part in record.id.split("/")):
                    raise ValueError("Invalid stored request ID")
                if record.id in self.records or (record != main and self.paths.get(record.parent) != directory):
                    raise ValueError(f"Duplicate or out-of-order request {record.id}")
                self.paths[record.id] = directory
                self.records[record.id] = record

    @classmethod
    def children(cls, directory: Path, rows: list[RequestRecord]) -> None:
        text = "".join(row.model_dump_json(exclude_none=True) + "\n" for row in rows)
        cls.write(directory / "requests.jsonl", text)

    def create(self, record: RequestRecord) -> Path:
        self.checked(self.base).mkdir(exist_ok=True)
        with self.lock(self.base):
            self.reload()
            if record.id in self.records:
                raise FileExistsError(record.id)
            if record.parent:
                directory = self.paths[record.parent]
                with self.lock(directory):
                    self.children(directory, [*self.read(directory / "requests.jsonl"), record])
            else:
                name = Path(record.id).name
                directory = self.base / name
                if directory.exists():
                    directory = self.base / (name + "-" + hashlib.sha256(record.id.encode()).hexdigest()[:10])
                directory.mkdir()
                for filename in ("memory.md", "knowledge.md", "requests.jsonl", "conversation.jsonl"):
                    self.write(directory / filename, "")
                self.write(directory / "request.md", record.markdown())
            self.paths[record.id] = directory
            self.records[record.id] = record
            return directory

    @contextmanager
    def change(self, key: str) -> Iterator[RequestRecord]:
        directory = self.paths[key]
        child = self.records[key].parent is not None
        path = directory / ("requests.jsonl" if child else "request.md")
        with self.lock(directory):
            rows = list(self.read(path))
            index = next((i for i, row in enumerate(rows) if row.id == key), None)
            if index is None:
                raise ValueError(f"Missing request {key}")
            current = rows[index].model_copy(deep=True)
            yield current
            current.modified = time.time()
            rows[index] = current
            if child:
                self.children(directory, rows)
            else:
                self.write(path, current.markdown())
            self.records[key] = current


class PortableMemory(MemoryLog):
    def recover(self) -> None:
        return

    def snapshot(self) -> MemorySnapshot:
        raw = ProjectStore.checked(self.recent).read_bytes()
        return MemorySnapshot(0, len(raw), self.digest(raw), raw.decode().strip(), self.knowledge(), self.identity())

    def append(self, note: str) -> None:
        with ProjectStore.lock(self.recent.parent):
            with ProjectStore.checked(self.recent).open("a", encoding="utf-8") as stream:
                stream.write("\n" + note + "\n")

    def publish(self, captured: MemorySnapshot, summary: str, knowledge: str | None = None,
                *, operation: str | None = None) -> None:
        with ProjectStore.lock(self.recent.parent):
            if self.snapshot() != captured:
                raise MemoryConflict("Memory changed during digestion")
            if knowledge is not None:
                ProjectStore.write(self.durable, knowledge.strip() + "\n" if knowledge else "")
            ProjectStore.write(self.recent, summary.strip() + "\n" if summary else "")


class RequestMemory:
    def __init__(self, store: ProjectStore, key: str) -> None:
        self.store = store
        self.key = key

    def recover(self) -> None:
        return

    def snapshot(self) -> MemorySnapshot:
        rows = self.store.read(self.store.paths[self.key] / "requests.jsonl")
        row = next(record for record in rows if record.id == self.key)
        data = row.memory.encode()
        return MemorySnapshot(row.generation, len(data), MemoryLog.digest(data), row.memory,
                              row.knowledge.encode(), (0, 0), row.operation, len(data) if row.operation == "compact" else 0)

    def publish(self, captured: MemorySnapshot, summary: str, knowledge: str | None = None,
                *, operation: str | None = None) -> None:
        with self.store.change(self.key) as row:
            if (captured.generation != row.generation or captured.text != row.memory
                    or captured.knowledge != row.knowledge.encode()):
                raise MemoryConflict("Request memory changed during digestion")
            row.memory = summary
            row.generation += 1
            row.operation = operation
            row.noted = time.time()
            if knowledge is not None:
                row.knowledge = knowledge
