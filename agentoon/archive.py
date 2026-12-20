import fcntl
import json
import os
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from agentoon.config import CONFIG, ROOT_SPECIALISTS, Schema, Text
from agentoon.instructions import Instructions
from agentoon.project_map import ProjectMap
from agentoon.providers import Providers
from agentoon.responses import Result
from agentoon.task_description import DESCRIPTION, TICKET
from agentoon.workspace import GOAL, KNOWLEDGE, LEGACY_NAMES, MEMORY, Workspace


class Candidate(Schema):
    domain: Text
    lesson: Text


class Review(Schema):
    candidates: list[Candidate] = Field(max_length=8)


class Selection(Schema):
    lessons: list[int]
    future: list[int]


class TaskArchive:


    def __init__(self, project: Workspace) -> None:
        self.project = project

    def domains(self) -> dict[str, Path]:
        return {
            str(folder.relative_to(self.project.root)): folder
            for folder, files in self.project.folders()
            if not self.project.task_base(folder) and (
                CONFIG in files or KNOWLEDGE in files or LEGACY_NAMES[KNOWLEDGE] in files
            )
        }

    def notes(self, folder: Path) -> dict[str, str]:
        pair: dict[str, str] = {}
        for name in (KNOWLEDGE, MEMORY):
            file = self.project.memory_path(folder, name)
            pair[name] = self.project.read(file) if file.is_file() else ""
        return pair

    def snapshot(self, task: Path, finishing: bool = False) -> dict[Path, dict[str, str]] | None:
        scopes: dict[Path, dict[str, str]] = {}
        for directory, children, files in os.walk(task, onerror=self.unreadable):
            folder = Path(directory)
            children[:] = [child for child in children if not child.startswith(".")]
            if GOAL not in files:
                if DESCRIPTION in files or TICKET in files:
                    return None
                continue
            if (folder / GOAL).is_symlink():
                raise ValueError(f"Symlinked task brief in {folder}")
            if (".question.json" in files or ".follow-up" in files or ".termdeck.json" in files or ProjectMap.pending_follow_up(folder)
                    or any(file.endswith(".reply") for file in files)):
                return None
            if ProjectMap.running(folder) or (folder != task and ProjectMap.locked(folder)):
                return None
            description, _ = self.project.task_description(folder)
            if not (folder == task and finishing):
                if "result.json" not in files or (description and description.status not in {"done", "auto"}):
                    return None
                Result.model_validate_json(self.project.read(folder / "result.json"))
            scopes[folder] = self.notes(folder)
        return scopes if task in scopes else None

    @staticmethod
    def unreadable(error: OSError) -> None:
        raise error

    def finish(self, task: Path, summary: str) -> None:
        if (not (task / GOAL).is_file()
                or self.project.task_ownership(task)[0] != "task"):
            raise ValueError("Finish a coordinator task")
        result = Result(answer=summary)
        with (self.project.top_task(task) / ".agentoon.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (task / ".run.json").exists() or self.snapshot(task, finishing=True) is None:
                raise ValueError("Finish only interactive tasks with no pending work")
            path = task / "result.json"
            if path.exists():
                Result.model_validate_json(self.project.read(path))
                (task / f".result-{uuid4().hex}.json").hardlink_to(path)
            self.project.save(path, result.model_dump_json(indent=2) + "\n")
            self.project.mark(task, "done")

    async def ask(self, instructions: str, payload: dict[str, object]) -> str:
        route = self.project.config.select(self.project.config.digestion)
        prompt = json.dumps(payload, ensure_ascii=False)
        raw = await Providers.direct(self.project.root, route, prompt, False, verbose=self.project.verbose,
                                     settings=self.project.config.prompt, role_instructions=instructions)
        return raw.removeprefix("```json").removesuffix("```").strip()

    async def extract(self, scopes: dict[Path, dict[str, str]], domains: dict[str, Path]) -> dict[Path, list[str]]:
        grouped: dict[Path, list[str]] = {}
        for folder, pair in scopes.items():
            if not pair[MEMORY] and not any(line.strip() and not line.removeprefix("- ").startswith("Description:")
                                            for line in pair[KNOWLEDGE].splitlines()):
                continue
            kind, packages = self.project.task_ownership(folder)
            if kind in ROOT_SPECIALISTS:
                owners = {kind: self.project.checked(Path(".agentoon", kind))}
            elif packages and kind in {"domain", "code", "reader"}:
                owners = {name: domains[name] for name in packages if name in domains}
            elif (owner := self.project.task_owner(folder)) != self.project.root:
                owners = {str(owner.relative_to(self.project.root)): owner}
            else:
                owners = domains
            if not owners:
                continue
            raw = await self.ask(Instructions.read('extraction', root=self.project.root), {"owners": list(owners), "notes": pair})
            for item in Review.model_validate_json(raw).candidates:
                if item.domain not in owners or len(item.lesson.splitlines()) != 1 or len(item.lesson) > 600:
                    raise ValueError("Invalid completed task candidate")
                grouped.setdefault(owners[item.domain], []).append(item.lesson)
        return grouped

    async def select(self, owner: Path, candidates: list[str], pair: dict[str, str]) -> list[str]:
        raw = await self.ask(Instructions.read('selection', root=self.project.root), {
            "domain": str(owner.relative_to(self.project.root)), "current": pair, "candidates": candidates,
        })
        selected = Selection.model_validate_json(raw)
        indexes = selected.lessons + selected.future
        if len(set(indexes)) != len(indexes) or any(i < 0 or i >= len(candidates) for i in indexes):
            raise ValueError("Invalid completed task selection")
        lines = [f"- {candidates[i]}" for i in selected.lessons]
        lines.extend(f"- Future work: {candidates[i]}" for i in selected.future)
        existing = {line.casefold() for value in pair.values() for line in value.splitlines()}
        return list(dict.fromkeys(line for line in lines if line.casefold() not in existing))

    def revisions(self, scopes: dict[Path, dict[str, str]]) -> dict[Path, int]:
        return {file: file.stat().st_mtime_ns for folder in scopes
                for name in (CONFIG, GOAL, self.project.ticket_file(folder).name if self.project.ticket_file(folder).is_file() else DESCRIPTION, "result.json")
                if (file := folder / name).is_file()}

    def destination(self, task: Path) -> Path:
        destination = task.parent / "archive" / task.name
        self.project.checked(destination.relative_to(self.project.root))
        if destination.exists():
            raise FileExistsError(destination)
        return destination

    async def review(self, task: Path, *, approved: bool) -> None:
        if (approved is not True or task != self.project.top_task(task) or not (task / GOAL).is_file()
                or task != self.project.task(self.project.task_name(task))):
            raise ValueError("Archive requires explicit approval for one top-level task")
        with (task / ".agentoon.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.destination(task)
            scopes = self.snapshot(task)
            if not scopes:
                raise ValueError("Archive only a done task with results and no pending work")
            revisions = self.revisions(scopes)
            candidates = await self.extract(scopes, self.domains())
            previous = {owner: self.notes(owner) for owner in candidates}
            additions = {owner: await self.select(owner, lines, previous[owner]) for owner, lines in candidates.items()}
            if scopes != self.snapshot(task) or revisions != self.revisions(scopes):
                raise RuntimeError("Task changed during archive review. Retry with current records.")
            destination = self.destination(task)
            destination.parent.mkdir(exist_ok=True)
            for owner, lines in additions.items():
                if lines:
                    owner.mkdir(exist_ok=True)
                    self.project.append_memory(owner, "\n".join(lines))
            task.rename(destination)
            print(f"Archived {self.project.task_name(task)}", flush=True)
