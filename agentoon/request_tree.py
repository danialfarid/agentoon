from __future__ import annotations

import hashlib
from pathlib import Path

from agentoon.task_description import DESCRIPTION, TICKET
from agentoon.workspace import GOAL, Workspace


class RequestTree:
    def __init__(self, project: Workspace, *, current: bool = False) -> None:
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
        if current:
            from agentoon.desktop.sessions import Bindings

            for parent, children in self.children.items():
                key = str(project.root), project.task_name(parent)
                binding = Bindings.load(Bindings.path_for_key(key))
                if binding and binding.previous_requests:
                    hidden = set(binding.previous_requests)
                    children[:] = [child for child in children if self.identifier(project, child) not in hidden]

    @staticmethod
    def identifier(project: Workspace, folder: Path) -> str:
        return "r" + hashlib.sha256(project.task_name(folder).encode()).hexdigest()[:12]

    def descendants(self, start: Path, depth: int | None = None, *, open_only: bool = False) -> list[Path]:
        if depth is not None and depth < 0:
            raise ValueError("Depth must be nonnegative")
        queue = [(start, 0)]
        visited: set[Path] = set()
        for folder, level in queue:
            if open_only and folder != start:
                plan, _ = self.project.task_description(folder)
                if plan and plan.status == "done":
                    continue
            if folder in visited:
                raise ValueError("Circular request relationship")
            visited.add(folder)
            if depth is None or level < depth:
                queue.extend((child, level + 1) for child in self.children.get(folder, []))
        return [folder for folder, level in queue if folder in visited]

    def child(self, parent: Path, handle: str) -> Path:
        folder = self.requests.get(handle)
        if folder is None or folder not in self.children.get(parent, []):
            raise ValueError("Use a request ID returned to this requester")
        return folder

    def open_family(self, caller: Path) -> list[Path]:
        chain = self.project.requester_chain(caller)
        root = chain[0] if chain else caller
        plan, _ = self.project.task_description(root)
        family = [] if plan and plan.status == "done" else self.descendants(root, open_only=True)
        if caller not in family:
            raise ValueError("This request is outside the current open request tree")
        return family

    def expert_domain(self, folder: Path) -> Path | None:
        role, _ = self.project.task_ownership(folder)
        return self.project.request_domain(folder) if role in {"domain", "task"} else None

    def open_experts(self, caller: Path, domain: Path) -> list[Path]:
        return [folder for folder in self.open_family(caller)
                if folder != caller and self.expert_domain(folder) == domain]

    def matching_experts(self, caller: Path, domain: Path) -> list[Path]:
        matches = self.open_experts(caller, domain)
        for ancestor in reversed(self.project.requester_chain(caller)):
            if self.expert_domain(ancestor) == domain:
                handle = self.identifier(self.project, ancestor)
                raise ValueError(f'That expert is an ancestor. Use ask(to="{handle}", questions=…).')
        if not domain.is_relative_to(self.project.delegation_root(caller)):
            if matches:
                handle = self.identifier(self.project, matches[0])
                raise ValueError(f'This domain is outside your branch. Ask its expert with ask(to="{handle}", questions=…).')
            raise ValueError('Outside your branch. Use ask(to="requester", questions=…) for this dependency.')
        return matches

    def contact(self, caller: Path, handle: str) -> Path:
        target = self.requests.get(handle)
        if not target or target == caller or target not in self.open_family(caller):
            raise ValueError('Choose another open request in this tree or use ask(to="requester", questions=…).')
        if target in self.children.get(caller, []) or target == self.project.requester(caller):
            return target
        if self.expert_domain(caller) is not None and self.expert_domain(target) is not None:
            return target
        raise ValueError('Only experts can ask across branches. Use ask(to="requester", questions=…) for help.')

    @staticmethod
    def question_path(project: Workspace, sender: Path, recipient: Path, question: str) -> Path:
        if len(question) != 13 or not question.startswith("q") or not question[1:].isalnum():
            raise ValueError("Supply the q ID of a clarification")
        suffix = "" if project.requester(sender) == recipient else "." + RequestTree.identifier(project, recipient)
        return project.checked(project.runtime(sender).relative_to(project.root) / ("." + question + suffix))

    def pending_question(self, caller: Path, question: str, *, outgoing: bool) -> tuple[Path, Path]:
        for other in self.open_family(caller):
            if other == caller:
                continue
            sender, recipient = (caller, other) if outgoing else (other, caller)
            path = self.question_path(self.project, sender, recipient, question)
            if path.is_file():
                return other, path
        raise ValueError("Unknown or withdrawn clarification")

    def outline(self, caller: Path, start: str = "", depth: int | None = None, search: str = "",
                *, open_only: bool = False) -> str:
        root = self.requests.get(start) if start else caller
        if root is None or (start and root not in self.descendants(caller, open_only=open_only)):
            raise ValueError("Choose this request or its descendants")
        rows: list[str] = []
        for folder in self.descendants(root, depth, open_only=open_only):
            plan, _ = self.project.task_description(folder)
            closed = plan is not None and plan.status == "done"
            if open_only and (folder == caller or closed):
                continue
            handle = self.identifier(self.project, folder)
            parent = self.project.requester(folder)
            origin = self.identifier(self.project, parent) if parent else "user"
            domain = str(self.project.task_owner(folder).relative_to(self.project.root))
            kind, packages = self.project.task_ownership(folder)
            role = {"code": "coder", "task": "expert", "domain": "expert"}.get(kind, kind)
            location = packages[0] if packages else domain if domain != "." else "/"
            title = self.project.description(folder) or folder.name
            line = f"{handle} ← {origin}  {role} {location}  {title}"
            if closed:
                line += " [closed]"
            if search.casefold() in line.casefold():
                rows.append(line)
        return "\n".join(rows) or ("" if open_only else "No matches")
