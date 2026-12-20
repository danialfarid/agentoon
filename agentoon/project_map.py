import fcntl
import json
import re
from collections import Counter
from functools import cache
from pathlib import Path

import psutil

from agentoon.complexity import SourceMetrics
from agentoon.config import CONFIG
from agentoon.progress import Progress
from agentoon.task_description import DESCRIPTION, TICKET, TaskDescription
from agentoon.work_tools import Question
from agentoon.workspace import GOAL, KNOWLEDGE, LEGACY_NAMES, SESSION, Workspace


class ProjectMap:
    metrics_row: re.Pattern[str] = re.compile(
        r"^\|([^|\n]+)\|(\d+)\|", re.MULTILINE
    )
    checkpoints: frozenset[str] = frozenset({
        ".run.json", ".delegate.json", ".termdeck.json", SESSION, "plan.json", "follow-up.json",
    })

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.path = workspace.checked(Path("project-map.md"))

    def overview(self, current: Path | None = None) -> str:
        cached = self.workspace.read(self.path) if self.path.is_file() else ""
        return self.render(dict(self.metrics_row.findall(cached)), current)

    def refresh(self) -> str:
        self.measure.cache_clear()
        overview = self.render({})
        self.workspace.save(self.path, overview + "\n")
        return overview

    @staticmethod
    @cache
    def measure(folder: Path) -> str:
        try:
            metrics = SourceMetrics.measure(folder)
        except (SyntaxError, UnicodeDecodeError, FileNotFoundError, PermissionError):
            return "?"
        return str(metrics.max_ccn)

    @staticmethod
    def cell(text: str) -> str:
        return text.replace("|", "&#124;").replace("\n", " ")

    def task_scope(self, folder: Path) -> str:
        try:
            kind, packages = self.workspace.task_ownership(folder)
        except ValueError:
            return f"?|{self.cell(self.workspace.description(folder))}"
        label = self.workspace.task_label(folder, packages)
        scope = f"{kind} {label.scope}" if packages else kind
        return f"{self.cell(scope)}|{self.cell(label.purpose)}"

    @staticmethod
    def running(folder: Path) -> bool:
        for active in folder.glob(".agentoon-run-*-*"):
            pid = active.name.split("-", 3)[2]
            if pid.isdecimal() and psutil.pid_exists(int(pid)):
                return True
        return False

    @staticmethod
    def locked(folder: Path) -> bool:
        return ProjectMap.running(folder) or ProjectMap.archiving(folder)

    @staticmethod
    def archiving(folder: Path) -> bool:
        path = folder / ".agentoon.lock"
        if not path.is_file() or path.is_symlink():
            return False
        with path.open("r") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    @staticmethod
    def pending_follow_up(folder: Path) -> bool:
        turns = folder / ".turns"
        if turns.is_symlink() or not turns.is_dir():
            return False
        return any(
            not turn.is_symlink() and (turn / GOAL).is_file() and not (turn / "result.json").is_file()
            for turn in turns.iterdir()
        )

    def status(self, folder: Path, files: list[str], description: TaskDescription | None) -> str:
        if ".follow-up" in files or self.pending_follow_up(folder):
            return "active" if self.locked(self.workspace.top_task(folder)) else "blocked"
        if description and description.status != "auto":
            return description.status
        if "result.json" in files:
            return "done"
        if self.locked(folder):
            return "active"
        if self.checkpoints.intersection(files) or any(f.endswith(".reply") for f in files):
            return "pending"
        return "unknown"

    def pending_session(self, folder: Path) -> str | None:
        receipts = [folder / ".termdeck.json"]
        turns = folder / ".turns"
        if turns.is_dir() and not turns.is_symlink():
            receipts.extend(turn / ".termdeck.json" for turn in turns.iterdir()
                            if not turn.is_symlink() and not (turn / "result.json").exists())
        for receipt in receipts:
            if receipt.is_file():
                try:
                    return json.loads(self.workspace.read(receipt))["session_id"]
                except FileNotFoundError:
                    continue
        return None

    def tasks(self, owner: str | None) -> list[dict[str, object]]:
        root = self.workspace.root
        selected = self.workspace.package(owner) if owner is not None else None
        if selected and not self.workspace.domain_marker(selected):
            raise ValueError("Expected an existing domain or .")
        rows: list[dict[str, object]] = []
        children: dict[Path, list[dict[str, object]]] = {}
        workers: dict[Path, list[dict[str, object]]] = {}
        links: dict[Path, Path] = {}
        by_folder: dict[Path, dict[str, object]] = {}
        for folder, files in self.workspace.folders():
            base = self.workspace.task_base(folder)
            if not base or folder == base or (GOAL not in files and DESCRIPTION not in files and TICKET not in files) or (selected and selected != self.workspace.storage_owner(base)):
                continue
            top = self.workspace.top_task(folder)
            description, _ = self.workspace.task_description(folder)
            status = self.status(folder, files, description)
            kind, packages = self.workspace.task_ownership(folder)
            metadata = description.model_dump(exclude_none=True, exclude={"description", "requirements"}) if description else {}
            children[folder] = []
            row = {**metadata, "name": self.workspace.task_name(folder), "description": self.workspace.description(folder),
                   "owner": str(self.workspace.storage_owner(base).relative_to(root)), "kind": kind, "status": status,
                   "file": str(self.workspace.stored(folder).relative_to(root)) if self.workspace.record(folder) else
                   str(folder.relative_to(root) / (self.workspace.ticket_file(folder).name if TICKET in files else DESCRIPTION if description else GOAL)),
                   "subtasks": children[folder]}
            if Question.filename in files and (question := Question.load(self.workspace, folder)):
                row["question"] = question.model_dump(exclude={"answer"})
                row["answer_pending"] = bool(question.answer)
            if ".coordinator.json" in files:
                row["coordinator"] = json.loads(self.workspace.read(folder / ".coordinator.json"))["session_id"]
            if Progress.filename in files and status == "active":
                row["progress"] = self.workspace.read(folder / Progress.filename)
            if folder == top:
                agents: list[dict[str, object]] = []
                row["working_agents"] = agents
                by_folder[folder] = row
                if requester := self.workspace.requester(folder):
                    links[folder] = requester
                if self.locked(top):
                    workers[top] = agents
            elif folder.parent in children:
                children[folder.parent].append(row)
            if top in workers and status in {"active", "pending"}:
                label = self.workspace.task_label(folder, packages)
                record: dict[str, object] = {"name": self.workspace.task_name(folder), "title": label.title,
                                             "kind": kind, "packages": packages}
                if Progress.filename in files:
                    record["progress"] = self.workspace.read(folder / Progress.filename)
                if session_id := self.pending_session(folder):
                    record["termdeck_session_id"] = session_id
                workers[top].append(record)
        for folder, row in by_folder.items():
            parent = links.get(folder)
            if parent in children:
                children[parent].append(row)
            else:
                rows.append(row)
        return rows

    def render(self, cached: dict[str, str], current: Path | None = None) -> str:
        root = self.workspace.root
        domains = ["# Project map", "", "|Domain|Max CC|Backlog|Purpose|", "|---|---:|---:|---|"]
        summaries: dict[Path, tuple[str, str]] = {}
        backlog: Counter[Path] = Counter()
        tasks = ["", "|Task|Status|Scope|Purpose|", "|---|---|---|---|"]
        for folder, files in self.workspace.folders():
            name = str(folder.relative_to(root))
            if base := self.workspace.task_base(folder):
                if folder == base or (GOAL not in files and DESCRIPTION not in files and TICKET not in files):
                    continue
                if current and (folder.parent != base or folder == self.workspace.top_task(current)):
                    continue
                description, _ = self.workspace.task_description(folder)
                status = self.status(folder, files, description)
                if current and status not in {"active", "blocked"}:
                    continue
                if status == "backlog":
                    backlog[self.workspace.storage_owner(base)] += 1
                elif status != "done":
                    name = self.workspace.task_name(folder)
                    tasks.append(f"|{self.cell(name)}|{status}|{self.task_scope(folder)}|")
            elif folder == root or CONFIG in files or KNOWLEDGE in files or LEGACY_NAMES[KNOWLEDGE] in files:
                metrics = cached.get(name) or self.measure(folder)
                purpose = self.workspace.description(folder) or "No description"
                summaries[folder] = (metrics, purpose)
        for folder, (metrics, purpose) in summaries.items():
            name = str(folder.relative_to(root))
            count = "" if current else f"{backlog[folder]}|"
            domains.append(f"|{self.cell(name)}|{metrics}|{count}{self.cell(purpose)}|")
        if current:
            domains[2:4] = ["|Domain|Max CC|Purpose|", "|---|---:|---|"]
        return "\n".join(domains + tasks)
