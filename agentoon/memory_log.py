import hashlib
import json
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path


class MemoryConflict(RuntimeError):
    pass


@dataclass(frozen=True)
class MemorySnapshot:
    generation: int
    offset: int
    prefix_hash: str
    text: str
    knowledge: bytes | None
    identity: tuple[int, int]
    operation: str | None = None
    consumed_offset: int = 0


class MemoryLog:
    """Publish scoped summaries while retaining an append-only UTF-8 source log."""

    def __init__(self, folder: Path, recent: Path, durable: Path) -> None:
        self.folder = folder
        self.recent = recent
        self.durable = durable
        self.state = folder / ".memory-log"

    @staticmethod
    def digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def identity(self) -> tuple[int, int]:
        stat = self.folder.stat()
        return stat.st_dev, stat.st_ino

    @staticmethod
    def validate_path(path: Path, *, directory: bool = False, required: bool = True) -> bool:
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if required:
                raise MemoryConflict(f"Missing memory state: {path}") from None
            return False
        if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
            raise MemoryConflict(f"Invalid memory state path: {path}")
        return True

    def generations(self) -> list[int]:
        if not self.validate_path(self.state, directory=True, required=False):
            return []
        numbers: list[int] = []
        for path in self.state.iterdir():
            if path.name.isdigit():
                if str(int(path.name)) != path.name or int(path.name) < 1:
                    raise MemoryConflict(f"Invalid memory generation: {path}")
                self.validate_path(path, directory=True)
                for name in ("state.json", "summary"):
                    self.validate_path(path / name)
                for name in ("installed", "knowledge.pending"):
                    self.validate_path(path / name, required=False)
                numbers.append(int(path.name))
        return sorted(numbers)

    def directory(self, generation: int) -> Path:
        return self.state / str(generation)

    def metadata(self, generation: int) -> dict[str, object]:
        directory = self.directory(generation)
        self.validate_path(directory, directory=True)
        path = directory / "state.json"
        self.validate_path(path)
        meta = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(meta, dict) or type(meta.get("offset")) is not int or meta["offset"] < 0
                or meta.get("previous") != generation - 1 or meta.get("identity") != list(self.identity())
                or meta.get("operation") not in (None, "digest", "compact")):
            raise MemoryConflict(f"Invalid memory metadata: {path}")
        for key in ("prefix_hash", "summary_hash", "knowledge_hash", "knowledge_new_hash"):
            value = meta[key]
            if value is None and key in ("knowledge_hash", "knowledge_new_hash"):
                continue
            if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
                raise MemoryConflict(f"Invalid memory hash: {path}")
        return meta

    def summary(self, generation: int, meta: dict[str, object]) -> str:
        path = self.directory(generation) / "summary"
        self.validate_path(path)
        summary = path.read_bytes()
        if self.digest(summary) != meta["summary_hash"]:
            raise MemoryConflict(f"Memory summary changed: {self.folder}")
        return summary.decode("utf-8")

    def knowledge(self) -> bytes | None:
        return self.durable.read_bytes() if self.durable.exists() else None

    def validate_raw(self, offset: int, expected: str) -> bytes:
        raw = self.recent.read_bytes()
        if offset > len(raw) or self.digest(raw[:offset]) != expected:
            raise MemoryConflict(f"Memory prefix changed or truncated: {self.recent}")
        raw.decode("utf-8")
        return raw

    def visible(self) -> int:
        generations = self.generations()
        if generations != list(range(1, len(generations) + 1)):
            raise MemoryConflict(f"Invalid memory generations: {self.state}")
        if generations and not self.validate_path(self.directory(generations[-1]) / "installed", required=False):
            return generations[-1] - 1
        return generations[-1] if generations else 0

    def snapshot(self) -> MemorySnapshot:
        generation = self.visible()
        raw = self.recent.read_bytes()
        raw.decode("utf-8")
        offset = 0
        summary = ""
        operation: str | None = None
        if generation:
            meta = self.metadata(generation)
            offset = int(meta["offset"])
            if offset > len(raw) or self.digest(raw[:offset]) != meta["prefix_hash"]:
                raise MemoryConflict(f"Memory prefix changed or truncated: {self.recent}")
            summary = self.summary(generation, meta)
            operation = meta.get("operation")
        tail = raw[offset:].decode("utf-8")
        text = "\n".join(part for part in (summary.strip(), tail.strip()) if part)
        return MemorySnapshot(generation, len(raw), self.digest(raw), text, self.knowledge(), self.identity(),
                              operation, offset)

    def mark_installed(self, path: Path) -> None:
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o666)
        except FileExistsError:
            self.validate_path(path)
        else:
            os.close(descriptor)

    def recover(self) -> None:
        generations = self.generations()
        if not generations:
            return
        if generations != list(range(1, len(generations) + 1)):
            raise MemoryConflict(f"Invalid memory generations: {self.state}")
        generation = generations[-1]
        directory = self.directory(generation)
        pending = directory / "knowledge.pending"
        installed = directory / "installed"
        meta = self.metadata(generation)
        self.summary(generation, meta)
        self.validate_raw(int(meta["offset"]), str(meta["prefix_hash"]))
        new_hash = meta["knowledge_new_hash"]
        pending_exists = self.validate_path(pending, required=False)
        if pending_exists:
            try:
                data = pending.read_bytes()
            except FileNotFoundError:
                pending_exists = False
            else:
                if self.digest(data) != new_hash:
                    raise MemoryConflict(f"Pending knowledge changed: {pending}")
        if self.validate_path(installed, required=False):
            return
        if new_hash is None:
            raise MemoryConflict(f"Missing installation marker: {directory}")
        current = self.knowledge()
        current_hash = self.digest(current) if current is not None else None
        if not pending_exists or current_hash != meta["knowledge_hash"]:
            if self.validate_path(pending, required=False) or current_hash != new_hash:
                raise MemoryConflict(f"Pending knowledge or durable contents changed: {directory}")
            self.mark_installed(installed)
            return
        try:
            os.replace(pending, self.durable)
        except FileNotFoundError:
            current = self.knowledge()
            if (self.validate_path(pending, required=False) or current is None
                    or self.digest(current) != new_hash):
                raise
        self.mark_installed(installed)

    def publish(self, captured: MemorySnapshot, summary: str, knowledge: str | None = None,
                *, operation: str | None = None) -> None:
        if operation not in (None, "digest", "compact"):
            raise ValueError("Invalid memory operation")
        if self.identity() != captured.identity or self.generations() != list(range(1, captured.generation + 1)):
            raise MemoryConflict(f"Stale memory generation: {self.folder}")
        self.validate_raw(captured.offset, captured.prefix_hash)
        if self.knowledge() != captured.knowledge:
            raise MemoryConflict(f"Durable knowledge changed: {self.durable}")
        self.state.mkdir(exist_ok=True)
        staged = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.state))
        target = self.directory(captured.generation + 1)
        new = (knowledge + "\n" if knowledge else "").encode("utf-8") if knowledge is not None else None
        meta = {"previous": captured.generation, "offset": captured.offset, "prefix_hash": captured.prefix_hash,
                "identity": list(captured.identity), "operation": operation,
                "summary_hash": self.digest(summary.encode("utf-8")),
                "knowledge_hash": self.digest(captured.knowledge) if captured.knowledge is not None else None,
                "knowledge_new_hash": self.digest(new) if new is not None else None}
        try:
            (staged / "state.json").write_text(json.dumps(meta), encoding="utf-8")
            (staged / "summary").write_text(summary, encoding="utf-8")
            if new is not None:
                (staged / "knowledge.pending").write_bytes(new)
            else:
                (staged / "installed").touch()
            self.validate_raw(captured.offset, captured.prefix_hash)
            if self.knowledge() != captured.knowledge or self.identity() != captured.identity:
                raise MemoryConflict(f"Scope or durable knowledge changed: {self.folder}")
            try:
                os.rename(staged, target)
            except OSError as error:
                if target.exists():
                    raise MemoryConflict(f"Stale memory generation: {self.folder}") from error
                raise
            if new is not None:
                self.recover()
        finally:
            if staged.exists():
                for path in staged.iterdir():
                    path.unlink()
                staged.rmdir()
