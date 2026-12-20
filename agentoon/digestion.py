import asyncio
import hashlib
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

from agentoon.config import CONFIG, ROOT_SPECIALISTS, Schema
from agentoon.instructions import Instructions
from agentoon.memory_log import MemoryConflict, MemorySnapshot
from agentoon.memory_stats import MemoryStats
from agentoon.project_map import ProjectMap
from agentoon.providers import Providers
from agentoon.workspace import GOAL, KNOWLEDGE, LEGACY_NAMES, MEMORY, TASKS, Workspace
from agentoon.task_description import TICKET, DESCRIPTION


class Compact(Schema):
    remaining: str


class Digest(Schema):
    knowledge: str
    remaining: str


class MemoryChanged(RuntimeError):
    pass


class Digester:

    def __init__(self, project: Workspace, *, skip_legacy_tasks: bool = False) -> None:
        self.project = project
        self.skip_legacy_tasks = skip_legacy_tasks
        self.settings = project.config.digestion
        self.state = project.root / ".agentoon"

    def scope_instruction(self, relative: Path) -> str:
        if not relative.parts:
            return 'Project root ".": promote only guidance that applies project-wide.'
        if relative.parent == Path(".agentoon") and relative.name in ROOT_SPECIALISTS:
            return f"{ROOT_SPECIALISTS[relative.name]} only. Keep reusable lessons for this role. Individual job details stay local."
        path = json.dumps(relative.as_posix(), ensure_ascii=False)
        folder = self.project.root / relative
        if self.project.record(folder) or self.project.task_base(folder) and any((folder / name).is_file() for name in (GOAL, DESCRIPTION, self.project.ticket_file(folder).name)):
            return f"Task {path}: promote only what remains useful for this task alone."
        return f"Folder {path}: promote only guidance for this folder and its subtree."

    def scopes(self) -> Iterator[Path]:
        for kind in ROOT_SPECIALISTS:
            if self.project.memory_path(self.state / kind, MEMORY).is_file():
                yield self.project.checked(Path(".agentoon", kind))
        for sibling in self.project.config.tools.sibling_sources:
            folder = self.project.checked(Path(".agentoon/sources") / sibling)
            if self.project.memory_path(folder, MEMORY).is_file():
                yield folder
        for directory, files in self.project.folders():
            if LEGACY_NAMES[MEMORY] in files or (
                MEMORY in files and (CONFIG in files or KNOWLEDGE in files or LEGACY_NAMES[KNOWLEDGE] in files
                                     or (self.project.task_base(directory) and any(name in files for name in (GOAL, DESCRIPTION, TICKET))))
            ):
                yield directory

    def daily_due(self, now: float) -> bool:
        if not self.settings.daily_at:
            return False
        hour, minute = map(int, self.settings.daily_at.split(":"))
        today = time.localtime(now)
        trigger = time.mktime((*today[:3], hour, minute, 0, 0, 0, -1))
        last = self.project.checked(Path(".agentoon", "daily"))
        return now >= trigger and (not last.exists() or last.stat().st_mtime < trigger)

    @staticmethod
    def fingerprint(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    def marker(self, folder: Path, modified: float) -> Path:
        path = self.project.checked(Path(".agentoon", "digests", folder.relative_to(self.project.root), ".last"))
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o666)
            except FileExistsError:
                pass
            else:
                try:
                    os.utime(descriptor, (modified, modified))
                finally:
                    os.close(descriptor)
        return path

    def statistics(self) -> list[dict[str, object]]:
        return [MemoryStats(self.project, scope).summary() for scope in self.scopes()]

    async def compact(self, folder: Path, short: str, history: MemoryStats,
                      captured: MemorySnapshot | None = None) -> bool:
        log = self.project.memory_log(folder)
        if captured is None:
            log.recover()
            captured = log.snapshot()
            if captured.text != short:
                return False
        if captured.operation == "compact" and captured.consumed_offset == captured.offset:
            return True
        prompt = json.dumps({MEMORY: short}, ensure_ascii=False)
        route = self.project.config.select(self.settings)
        raw = await Providers.direct(self.project.root, route, prompt,
                                     False, verbose=self.project.verbose, settings=self.project.config.prompt,
                                     role_instructions=Instructions.read("compact", root=self.project.root))
        result = Compact.model_validate_json(raw.removeprefix("```json").removesuffix("```").strip())
        if not result.remaining or len(result.remaining) >= len(short):
            raise ValueError("Compaction must produce a shorter, non-empty summary")
        try:
            log.publish(captured, result.remaining, operation="compact")
        except MemoryConflict:
            return False
        from agentoon.knowledge_history import KnowledgeHistory

        KnowledgeHistory.record_notes(self.project, folder, captured.text, result.remaining,
                                      f"compact {route.provider}:{route.name} {route.effort}")
        history.record("compact", len(short), len(result.remaining), self.fingerprint(result.remaining))
        return True

    async def process(self, folder: Path, scheduled: bool = False) -> bool:
        recent = self.project.memory_path(folder, MEMORY)
        log = self.project.memory_log(folder)
        try:
            log.recover()
            captured = log.snapshot()
        except MemoryConflict:
            return False
        row = self.project.record(folder)
        modified = row.noted if row and row.parent else log.recent.stat().st_mtime
        short = captured.text
        if not short:
            return True
        marker = self.marker(folder, modified)
        history = MemoryStats(self.project, folder)
        now = time.time()
        idle = self.settings.idle_hours
        quiet = idle is not None and now - modified >= idle * 3600
        if scheduled:
            overdue = now - marker.stat().st_mtime >= self.settings.max_hours * 3600
            if not quiet and not overdue:
                if len(short) >= history.threshold:
                    return await self.compact(folder, short, history, captured)
                return True
        if not quiet and captured.operation == "digest" and captured.consumed_offset == captured.offset:
            if len(short) >= history.threshold:
                return await self.compact(folder, short, history, captured)
            return True
        knowledge = captured.knowledge.decode("utf-8").strip() if captured.knowledge is not None else ""
        relative = folder.relative_to(self.project.root)
        files = json.dumps({KNOWLEDGE: knowledge, MEMORY: short}, ensure_ascii=False)
        activity = "idle" if quiet else "active"
        prompt = f"{self.scope_instruction(relative)}\nScope activity: {activity}\n\n{files}"
        route = self.project.config.select(self.settings)
        raw = await Providers.direct(self.project.root, route, prompt, False, verbose=self.project.verbose,
                                     settings=self.project.config.prompt, role_instructions=Instructions.read("digest", root=self.project.root))
        digest = Digest.model_validate_json(raw.removeprefix("```json").removesuffix("```").strip())
        if quiet and digest.remaining.strip():
            raise ValueError("Idle digestion must consolidate all remaining notes")
        if knowledge.strip() and not digest.knowledge:
            raise ValueError("Refusing to erase all existing knowledge")
        changed = digest.knowledge != knowledge
        try:
            log.publish(captured, digest.remaining, digest.knowledge if changed else None, operation="digest")
        except MemoryConflict:
            print(f"Memory changed during digestion in {relative}. Retry with current notes.", flush=True)
            return False
        from agentoon.knowledge_history import KnowledgeHistory

        source = f"digest {route.provider}:{route.name} {route.effort}"
        KnowledgeHistory.record_notes(self.project, folder, captured.text, digest.remaining, source)
        if changed:
            KnowledgeHistory.record(self.project.root, self.project.memory_path(folder, KNOWLEDGE),
                                    (captured.knowledge or b"").decode("utf-8"),
                                    digest.knowledge.strip() + "\n" if digest.knowledge else "", source)
        Workspace.save(self.project.checked(marker.relative_to(self.project.root)), self.fingerprint(digest.remaining))
        history.record("digest", len(short), len(digest.remaining), self.fingerprint(digest.remaining))
        print(f"Digested {relative}", flush=True)
        return True

    async def run(self, due_only: bool, folder: Path | None = None) -> None:
        if folder is None and self.project.config.dream:
            from agentoon.dream import Dreamer

            await Dreamer(self).run(due_only)
            return
        if folder and self.project.archived(folder):
            raise ValueError("Archived task history is read-only")
        self.project.checked(Path(".agentoon")).mkdir(exist_ok=True)
        daily = self.daily_due(time.time())
        complete = True
        from agentoon.compaction import Compaction

        maintenance = Compaction(self.project)
        for scope in [folder] if folder else self.scopes():
            if self.skip_legacy_tasks and (base := self.project.task_base(scope)) and base.name == TASKS:
                if folder:
                    raise ValueError("Explicit legacy task conflicts with --skip-legacy-tasks")
                continue
            with maintenance.claim(scope) as lock:
                if lock is None or not await self.process(scope, scheduled=due_only and not daily):
                    complete = False
        if not complete:
            raise MemoryChanged("Retry digestion with the updated notes")
        if folder is None and daily:
            ProjectMap(self.project).refresh()
            self.project.checked(Path(".agentoon", "daily")).touch()

    async def watch(self) -> None:
        while True:
            try:
                await self.run(True)
            except (MemoryChanged, BlockingIOError) as error:
                print(error, flush=True)
            await asyncio.sleep(60)
