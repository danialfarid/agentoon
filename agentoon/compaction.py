import asyncio
import fcntl
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

from agentoon.memory_log import MemoryConflict
from agentoon.memory_stats import MemoryStats
from agentoon.workspace import MEMORY, Workspace


class Compaction:
    def __init__(self, project: Workspace) -> None:
        self.project = project

    def location(self, folder: Path) -> Path:
        relative = folder.relative_to(self.project.root)
        return self.project.checked(Path(".agentoon", "digests", relative))

    @contextmanager
    def claim(self, folder: Path) -> Iterator[int | None]:
        directory = self.location(folder)
        directory.mkdir(parents=True, exist_ok=True)
        fd = os.open(directory / ".maintenance.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
            else:
                yield fd
        finally:
            os.close(fd)

    def needed(self, folder: Path) -> bool:
        if self.project.archived(folder):
            return False
        settings = self.project.config.memory
        base = settings.scopes.get(folder.relative_to(self.project.root).as_posix(), settings.compact_after_chars)
        if not self.project.record(folder) and self.project.memory_path(folder, MEMORY).stat().st_size < base:
            return False
        snapshot = self.project.memory_log(folder).snapshot()
        if snapshot.operation == "compact" and snapshot.consumed_offset == snapshot.offset:
            return False
        return len(snapshot.text) >= MemoryStats(self.project, folder).threshold

    def request(self, folder: Path) -> None:
        if not self.needed(folder):
            return
        with self.claim(folder) as lock:
            if lock is None:
                return
            log = self.location(folder) / "compaction.log"
            descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "ab") as output:
                worker = subprocess.Popen(
                    [sys.executable, "-I", "-B", "-m", "agentoon.compaction",
                     str(self.project.root), str(folder.relative_to(self.project.root))],
                    cwd=self.project.root, pass_fds=(lock,), start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                )
            Thread(target=worker.wait, daemon=True).start()

    async def run(self, folder: Path) -> None:
        from agentoon.digestion import Digester

        log = self.project.memory_log(folder)
        log.recover()
        while self.needed(folder):
            snapshot = log.snapshot()
            history = MemoryStats(self.project, folder)
            if not await Digester(self.project).compact(folder, snapshot.text, history, snapshot):
                raise MemoryConflict(f"Memory changed during compaction: {folder}")
            print(f"Compacted {folder.relative_to(self.project.root)}", flush=True)

    def start_scan(self) -> None:
        Thread(target=self.scan, daemon=True, name="agentoon-compaction").start()

    def scan(self) -> None:
        from agentoon.digestion import Digester

        for folder in Digester(self.project).scopes():
            try:
                self.request(folder)
            except (ValueError, MemoryConflict, OSError) as error:
                print(f"Cannot schedule compaction in {folder}: {error}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    workspace = Workspace(Path(sys.argv[1]))
    asyncio.run(Compaction(workspace).run(workspace.checked(Path(sys.argv[2]))))
