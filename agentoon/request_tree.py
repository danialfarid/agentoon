from __future__ import annotations

import hashlib
from pathlib import Path

from agentoon.task_description import DESCRIPTION, TICKET
from agentoon.workspace import GOAL, Workspace


class RequestTree:
    def __init__(self, project: Workspace) -> None:
        self.project = project
        self.children: dict[Path, list[Path]] = {}
        self.requests: dict[str, Path] = {}
        for folder, files in project.folders():
            base = project.task_base(folder)
            if not base or base == folder or not {GOAL, DESCRIPTION, TICKET}.intersection(files):
                continue
            handle = self.identifier(project, folder)
            if handle in self.requests:
                raise ValueError("Request ID collision")
            self.requests[handle] = folder
            if parent := project.requester(folder):
                self.children.setdefault(parent, []).append(folder)

    @staticmethod
    def identifier(project: Workspace, folder: Path) -> str:
        return "r" + hashlib.sha256(project.task_name(folder).encode()).hexdigest()[:12]

    def descendants(self, start: Path, depth: int | None = None) -> list[Path]:
        if depth is not None and depth < 0:
            raise ValueError("Depth must be nonnegative")
        queue = [(start, 0)]
        visited: set[Path] = set()
        for folder, level in queue:
            if folder in visited:
                raise ValueError("Circular request relationship")
            visited.add(folder)
            if depth is None or level < depth:
                queue.extend((child, level + 1) for child in self.children.get(folder, []))
        return [folder for folder, level in queue]

    def child(self, parent: Path, handle: str) -> Path:
        folder = self.requests.get(handle)
        if folder is None or folder not in self.children.get(parent, []):
            raise ValueError("Use a request ID returned to this requester")
        return folder

    def outline(self, caller: Path, start: str = "", depth: int | None = None, search: str = "") -> str:
        root = self.requests.get(start) if start else caller
        if root is None or (start and root not in self.descendants(caller)):
            raise ValueError("Choose this request or its descendants")
        rows: list[str] = []
        for folder in self.descendants(root, depth):
            handle = self.identifier(self.project, folder)
            parent = self.project.requester(folder)
            origin = self.identifier(self.project, parent) if parent else "user"
            domain = str(self.project.task_owner(folder).relative_to(self.project.root))
            kind, packages = self.project.task_ownership(folder)
            role = {"code": "coder", "task": "domain"}.get(kind, kind)
            location = packages[0] if packages else domain if domain != "." else "/"
            title = self.project.description(folder) or folder.name
            line = f"{handle} ← {origin}  {role} {location}  {title}"
            if search.casefold() in line.casefold():
                rows.append(line)
        return "\n".join(rows) or "No matches"
