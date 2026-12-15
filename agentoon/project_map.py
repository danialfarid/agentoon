import fcntl
import json
import re
from collections import Counter
from functools import cache
from pathlib import Path

from agentoon.complexity import SourceMetrics
from agentoon.config import CONFIG
from agentoon.task_description import TaskDescription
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

    def overview(self) -> str:
        cached = self.workspace.read(self.path) if self.path.is_file() else ""
        return self.render(dict(self.metrics_row.findall(cached)))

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
    def locked(folder: Path) -> bool:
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
        if description:
            return description.status
        if "result.json" in files:
            return "done"
        if self.locked(folder):
            return "active"
        if self.checkpoints.intersection(files) or any(f.endswith(".reply") for f in files):
            return "pending"
        return "unknown"

    def tasks(self, owner: str | None) -> list[dict[str, object]]:
        root = self.workspace.root
        selected = self.workspace.package(owner) if owner is not None else None
        if selected and not self.workspace.domain_marker(selected):
            raise ValueError("Expected an existing domain or .")
        rows: list[dict[str, object]] = []
        workers: dict[Path, list[dict[str, object]]] = {}
        for folder, files in self.workspace.folders():
            base = self.workspace.task_base(folder)
            if not base or folder == base or GOAL not in files or (selected and selected != base.parent):
                continue
            top = self.workspace.top_task(folder)
            description, _ = self.workspace.task_description(folder)
            status = self.status(folder, files, description)
            if folder == top:
                metadata = description.model_dump(exclude_none=True) if description else {}
                agents: list[dict[str, object]] = []
                rows.append({**metadata, "name": self.workspace.task_name(top), "description": self.workspace.description(top),
                             "owner": str(base.parent.relative_to(root)), "status": status, "working_agents": agents})
                if self.locked(top):
                    workers[top] = agents
            if top in workers and status in {"active", "pending"}:
                kind, packages = self.workspace.task_ownership(folder)
                label = self.workspace.task_label(folder, packages)
                record: dict[str, object] = {"name": self.workspace.task_name(folder), "title": label.title,
                                             "kind": kind, "packages": packages}
                if ".termdeck.json" in files:
                    try:
                        record["termdeck_session_id"] = json.loads(self.workspace.read(folder / ".termdeck.json"))["session_id"]
                    except FileNotFoundError:
                        continue
                workers[top].append(record)
        return rows

    def render(self, cached: dict[str, str]) -> str:
        root = self.workspace.root
        domains = ["# Project map", "", "|Domain|Max CC|Backlog|Purpose|", "|---|---:|---:|---|"]
        summaries: dict[Path, tuple[str, str]] = {}
        backlog: Counter[Path] = Counter()
        tasks = ["", "|Task|Status|Scope|Purpose|", "|---|---|---|---|"]
        for folder, files in self.workspace.folders():
            name = str(folder.relative_to(root))
            if base := self.workspace.task_base(folder):
                if folder == base or GOAL not in files:
                    continue
                description, _ = self.workspace.task_description(folder)
                status = self.status(folder, files, description)
                if status == "backlog":
                    backlog[base.parent] += 1
                elif status != "done":
                    name = self.workspace.task_name(folder)
                    tasks.append(f"|{self.cell(name)}|{status}|{self.task_scope(folder)}|")
            elif folder == root or CONFIG in files or KNOWLEDGE in files or LEGACY_NAMES[KNOWLEDGE] in files:
                metrics = cached.get(name) or self.measure(folder)
                purpose = self.workspace.description(folder) or "No description"
                summaries[folder] = (metrics, purpose)
        for folder, (metrics, purpose) in summaries.items():
            name = str(folder.relative_to(root))
            domains.append(f"|{self.cell(name)}|{metrics}|{backlog[folder]}|{self.cell(purpose)}|")
        return "\n".join(domains + tasks)
