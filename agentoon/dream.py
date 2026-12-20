from __future__ import annotations

import json
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from agentoon.compaction import Compaction
from agentoon.config import DreamSettings
from agentoon.digestion import Digester, MemoryChanged
from agentoon.dream_review import DreamReview
from agentoon.dream_snapshot import Domain, DreamBatch, DreamSnapshot
from agentoon.dream_tools import DreamConnection, DreamPlan
from agentoon.knowledge_history import KnowledgeHistory
from agentoon.memory_log import MemoryConflict
from agentoon.providers import Providers
from agentoon.storage import ProjectStore


class Dreamer:
    def __init__(self, digester: Digester) -> None:
        self.digester = digester
        self.project = digester.project
        self.maintenance = Compaction(self.project)
        self.settings = self.project.config.dream or DreamSettings(
            model=digester.settings.model, effort=digester.settings.effort)

    def preview(self) -> dict[str, object]:
        batch = DreamBatch(DreamSnapshot(self.digester), self.settings.input_limit)
        return dict(model=self.settings.model, effort=self.settings.effort, sizes=batch.sizes,
                    groups=batch.groups, **batch.summary())

    def due(self, snapshot: DreamSnapshot, now: float) -> bool:
        changes = snapshot.changes()
        if snapshot.answers or (changes and snapshot.progress.backlog):
            return True
        if not changes:
            DreamReview(self.project).sync_alerts({})
            if self.digester.daily_due(now):
                self.project.checked(Path(".agentoon/daily")).touch()
            if not snapshot.progress.knowledge or snapshot.progress.pending_since or snapshot.progress.backlog:
                snapshot.progress.knowledge = {name: Digester.fingerprint(domain.original)
                                               for name, domain in snapshot.domains.items()}
                snapshot.progress.pending_since = 0
                snapshot.progress.backlog = False
                snapshot.save()
            return False
        settings = self.digester.settings
        if not snapshot.progress.pending_since:
            snapshot.progress.pending_since = min(now, min(changes))
            snapshot.save()
        return (self.digester.daily_due(now)
                or now - snapshot.progress.pending_since >= settings.max_hours * 3600
                or (settings.idle_hours is not None and now - max(changes) >= settings.idle_hours * 3600))

    async def run(self, due_only: bool) -> None:
        with self.maintenance.claim(self.project.root / ".agentoon/dreams") as lock:
            if lock is None:
                raise MemoryChanged("Another dream is in progress")
            snapshot = DreamSnapshot(self.digester)
            if due_only and not self.due(snapshot, time.time()):
                return
            batch = DreamBatch(snapshot, self.settings.input_limit)
            DreamReview(self.project).sync_alerts(batch.alerts)
            print(json.dumps(batch.summary()), flush=True)
            if not batch.focus:
                if batch.blocked:
                    print("No complete request fits. Check the Agentoon inbox or dream preview.", flush=True)
                return
            route = self.project.config.select(self.settings)
            with TemporaryDirectory(prefix="agentoon-dream-") as directory:
                connection = DreamConnection(Path(directory).resolve(), batch.scope())
                # Resolved: macOS temp folders sit behind a link, which the prompt file check refuses.
                await Providers.direct(Path(directory).resolve(), route, batch.prompt(), False, tools=connection,
                                       settings=self.project.config.prompt, verbose=self.project.verbose,
                                       role_instructions=connection.instructions(self.project.root, route.provider))
                plan = connection.tools.load()
            try:
                self.apply(batch, plan)
            except MemoryConflict as error:
                raise MemoryChanged("Dream input changed. Retry with current notes.") from error

    def apply(self, batch: DreamBatch, plan: DreamPlan) -> None:
        if not plan.finished:
            raise ValueError("Missing finish_dream. No changes applied.")
        batch.scope().validate(plan)
        snapshot = batch.snapshot
        with ExitStack() as locks:
            folders = {note.folder for note in batch.notes.values()} | {snapshot.domains[name].folder for name in plan.domains}
            for folder in sorted(folders):
                if locks.enter_context(self.maintenance.claim(folder)) is None:
                    raise MemoryChanged(f"Maintenance in progress in {folder}")
            self.check_inputs(batch, plan)
            knowledge = self.replacements(batch, plan)
            for name, files in plan.references.items():
                directory = ProjectStore.checked(snapshot.domains[name].path.parent / "refs")
                directory.mkdir(parents=True, exist_ok=True)
                with ProjectStore.lock(directory):
                    for filename, text in files.items():
                        path = ProjectStore.checked(directory / filename)
                        if path.exists():
                            raise MemoryChanged(f"Reference already exists: {filename}")
                        ProjectStore.write(path, text + "\n")
            source = f"dream {self.settings.model} {self.settings.effort}"
            for name, text in knowledge.items():
                domain = snapshot.domains[name]
                domain.path.parent.mkdir(parents=True, exist_ok=True)
                with ProjectStore.lock(domain.path.parent):
                    if Domain.capture(self.project, snapshot.domains[name].folder).original != domain.original:
                        raise MemoryChanged(f"Knowledge changed in {name}")
                    ProjectStore.write(domain.path, text + "\n" if text else "")
                KnowledgeHistory.record(self.project.root, domain.path, domain.original, text + "\n" if text else "", source)
            DreamReview(self.project).publish(plan.reviews, {})
            for key, note in batch.notes.items():
                text = plan.remaining.get(key, note.captured.text)
                if text != note.captured.text:
                    self.project.memory_log(note.folder).publish(note.captured, text, operation="digest")
                    KnowledgeHistory.record_notes(self.project, note.folder, note.captured.text, text, source)
                if text:
                    snapshot.progress.processed[key] = note.fingerprint(text)
                else:
                    snapshot.progress.processed.pop(key, None)
            DreamReview(self.project).publish([], batch.replies)
            for name, domain in snapshot.domains.items():
                if name in snapshot.changed and name not in batch.focus and name not in knowledge:
                    continue
                current = domain.original if name not in knowledge else (knowledge[name] + "\n" if knowledge[name] else "")
                snapshot.progress.knowledge[name] = Digester.fingerprint(current)
            snapshot.progress.pending_since = 0
            snapshot.progress.backlog = batch.deferred() > 0
            snapshot.save()
            if self.digester.daily_due(time.time()):
                self.project.checked(Path(".agentoon/daily")).touch()

    def check_inputs(self, batch: DreamBatch, plan: DreamPlan) -> None:
        snapshot = batch.snapshot
        if snapshot.read_guidance() != snapshot.guidance:
            raise MemoryChanged("Project guidance changed")
        if self.project.store:
            self.project.store.reload()
        for name in batch.bodies.keys() | set(plan.loaded):
            if Domain.capture(self.project, snapshot.domains[name].folder) != snapshot.domains[name]:
                raise MemoryChanged(f"Knowledge or references changed in {name}")
        for key, note in batch.notes.items():
            if self.project.memory_log(note.folder).snapshot() != note.captured:
                raise MemoryChanged(f"New notes in {key}")
            if note.status != "domain":
                current, _ = self.project.task_description(note.folder)
                if (current.status if current else "unknown") != note.status or self.project.description(note.folder) != note.title:
                    raise MemoryChanged(f"Request changed in {key}")
        for name, edit in plan.domains.items():
            if edit.knowledge is None and edit.description is None:
                raise ValueError(f"Missing edits for {name}")

    @staticmethod
    def replacements(batch: DreamBatch, plan: DreamPlan) -> dict[str, str]:
        changes: dict[str, str] = {}
        for name, edit in plan.domains.items():
            domain = batch.snapshot.domains[name]
            description = edit.description or domain.description
            body = domain.body if edit.knowledge is None else edit.knowledge
            if description == domain.description and body == domain.body:
                continue
            changes[name] = "\n\n".join(filter(None, [f"Description: {description}" if description else "", body]))
        return changes
