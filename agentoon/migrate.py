from __future__ import annotations

import json
import os
import shutil
import tempfile
import tomllib
from pathlib import Path

from agentoon.config import CONFIG, SETTINGS, Config, Scope
from agentoon.desktop.conversation_log import ConversationLog
from agentoon.request_tree import RequestTree
from agentoon.storage import ProjectStore, RequestRecord
from agentoon.task_description import TaskDescription
from agentoon.workspace import GOAL, KNOWLEDGE, MEMORY, Workspace


class Migration:
    def __init__(self, ws: Workspace) -> None:
        if ws.store:
            raise ValueError("Project already uses .oo/settings.toml")
        self.ws = ws
        self.root = ws.root
        self.tree = RequestTree(ws)
        self.moves: list[Path] = []
        self.stage = ws.checked(Path(".agentoon"))
        self.stage.mkdir(exist_ok=True)
        self.stage = Path(tempfile.mkdtemp(prefix="migration-", dir=self.stage))
        self.new = self.stage / "new"
        (self.new / ".oo/requests").mkdir(parents=True)
        self.store = ProjectStore(self.new)

    def record(self, path: Path) -> RequestRecord:
        ws = self.ws
        scope = ws.task_scope(path) if (path / CONFIG).is_file() else Scope()
        kind, packages = ws.task_ownership(path)
        goal = ws.read(path / GOAL) if (path / GOAL).exists() else ""
        plan, body = ws.task_description(path)
        if plan:
            description, requirements = plan.sections(body, goal)
            plan = plan.model_copy(update={"description": description, "requirements": requirements})
        else:
            plan = TaskDescription(status="auto", title=ws.description(path) or path.name, description=goal)
        parent = ws.requester(path)
        state = path.stat()
        snapshot = ws.memory_log(path).snapshot()
        return RequestRecord(id=ws.task_name(path), parent=ws.task_name(parent) if parent else None,
                             scope=scope.model_copy(update={"kind": kind, "packages": packages}),
                             assignment=ws.assignment(path, scope), plan=plan, goal=goal or plan.description,
                             response=ws.read(path / "response.md") if (path / "response.md").is_file() else "", memory=snapshot.text,
                             knowledge=snapshot.knowledge.decode(), created=getattr(state, "st_birthtime", state.st_mtime),
                             modified=max(item.stat().st_mtime for item in path.iterdir() if item.is_file()),
                             noted=ws.memory_path(path, MEMORY).stat().st_mtime if ws.memory_path(path, MEMORY).exists()
                             else state.st_mtime)

    def settings(self) -> None:
        text = (self.root / CONFIG).read_text()
        for folder, files in self.ws.folders():
            if folder == self.root or self.ws.task_base(folder) or CONFIG not in files:
                continue
            if not self.ws.domain_marker(folder):
                continue
            config = self.ws.checked(folder.relative_to(self.root) / CONFIG)
            self.ws.task_scope(folder)
            if not self.ws.memory_path(folder, KNOWLEDGE).is_file():
                raise ValueError(f"Domain has no knowledge file: {folder}")
            text += f"\n[domains.{json.dumps(str(folder.relative_to(self.root)))}]\n{config.read_text()}\n"
            self.moves.append(config)
        Config.model_validate(tomllib.loads(text))
        ProjectStore.write(self.new / SETTINGS, text)
        self.moves.append(self.root / CONFIG)
        prompts = self.root / ".agentoon/prompts"
        if prompts.exists():
            if (self.root / ".oo/prompts").exists() or prompts.is_symlink() or any(p.is_symlink() for p in prompts.rglob("*")):
                raise ValueError("Resolve project prompt directories before migration")
            shutil.copytree(prompts, self.new / ".oo/prompts")
            self.moves.append(prompts)

    def prepare(self) -> None:
        ws = self.ws
        self.settings()
        folders = set(self.tree.requests.values())
        for base in sorted({ws.top_task(path).parent for path in folders} | {self.root / ".oo/requests"}):
            if not base.exists():
                continue
            if any(path not in folders for path in base.iterdir()) or any(p.is_symlink() for p in base.rglob("*")):
                raise ValueError(f"Review unrelated files or symlinks under {base}")
            self.moves.append(base)
        for top in sorted(folder for folder in folders if not ws.requester(folder)):
            main = self.record(top)
            directory = self.store.create(main)
            ProjectStore.write(directory / MEMORY, main.memory)
            ProjectStore.write(directory / KNOWLEDGE, main.knowledge)
            rows: list[RequestRecord] = []
            messages: list[dict[str, str]] = []
            for path in self.tree.descendants(top):
                if path != top:
                    rows.append(self.record(path))
                name = ws.task_name(path)
                log = ConversationLog((str(self.root), name))
                messages.extend({**event.model_dump(), "request_id": name} for event in log.entries())
                for file in path.glob(".*"):
                    if file.is_file() and file.name.startswith((".activity.", ".q")):
                        runtime = self.new / ".agentoon/runtime" / self.tree.identifier(ws, path)
                        runtime.mkdir(exist_ok=True, parents=True)
                        shutil.copy2(file, runtime / file.name)
            ProjectStore.children(directory, rows)
            ProjectStore.write(directory / "conversation.jsonl", "".join(
                json.dumps(event, ensure_ascii=False) + "\n" for event in sorted(messages, key=lambda e: e["at"])))
        self.store.reload()
        if set(self.store.records) != {ws.task_name(path) for path in folders}:
            raise ValueError("Request inventory mismatch")
        self.moves.sort(key=lambda path: len(path.parts), reverse=True)

    def run(self) -> Path:
        self.prepare()
        backup = self.stage / "original"
        targets = [Path(".oo/requests"), Path(".oo/prompts"), Path(".agentoon/runtime"), Path(SETTINGS)]
        changes: list[tuple[Path, Path]] = []
        try:
            for source in self.moves:
                dest = backup / source.relative_to(self.root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                source.rename(dest)
                changes.append((source, dest))
            for item in targets:
                source = self.new / item
                if not source.exists():
                    continue
                dest = self.ws.checked(item)
                dest.parent.mkdir(exist_ok=True)
                if os.path.lexists(dest):
                    raise FileExistsError(dest)
                source.rename(dest)
                changes.append((source, dest))
            current = RequestTree(Workspace(self.root))
            if current.requests != self.tree.requests or {p: set(v) for p, v in current.children.items()} != {
                    p: set(v) for p, v in self.tree.children.items()}:
                raise ValueError("Request relationships changed during migration")
        except (OSError, ValueError, KeyError, RuntimeError):
            for source, dest in reversed(changes):
                dest.rename(source)
            raise
        return backup
