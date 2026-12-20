from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pydantic import Field

from agentoon.config import ROOT_SPECIALISTS, Schema
from agentoon.digestion import Digester
from agentoon.dream_groups import DreamGroups
from agentoon.dream_review import DreamReview
from agentoon.dream_tools import DreamScope, Review
from agentoon.memory_log import MemorySnapshot
from agentoon.request_tree import RequestTree
from agentoon.storage import ProjectStore
from agentoon.workspace import KNOWLEDGE, TASKS, Workspace


class Progress(Schema):
    processed: dict[str, str] = Field(default_factory=dict)
    knowledge: dict[str, str] = Field(default_factory=dict)
    pending_since: float = 0
    backlog: bool = False


@dataclass
class Domain:
    folder: Path
    path: Path
    original: str
    description: str
    body: str
    references: list[str]

    @classmethod
    def capture(cls, project: Workspace, folder: Path) -> Domain:
        path = ProjectStore.checked(project.memory_path(folder, KNOWLEDGE))
        original = path.read_text() if path.exists() else ""
        match = re.search(r"(?m)^(?:- )?Description:[ \t]*(.*)$", original)
        description = match[1].strip() if match else ""
        body = (original[:match.start()] + original[match.end():] if match else original).strip()
        refs = ProjectStore.checked(path.parent / "refs")
        names = sorted(p.name for p in refs.glob("*.md") if ProjectStore.checked(p).is_file())
        return cls(folder, path, original, description, body, names)


@dataclass
class Note:
    folder: Path
    domain: str
    status: str
    captured: MemorySnapshot
    modified: float
    title: str = ""
    parent: str = ""
    origin: str = ""

    def fingerprint(self, text: str) -> str:
        return Digester.fingerprint(json.dumps([self.domain, self.status, self.title, self.parent, text]))


class DreamSnapshot:
    def __init__(self, digester: Digester) -> None:
        self.project = project = digester.project
        self.directory = project.checked(Path(".agentoon/dreams"))
        self.state = ProjectStore.checked(self.directory / "progress.json")
        self.progress = Progress.model_validate_json(self.state.read_bytes()) if self.state.exists() else Progress()
        self.guidance = self.read_guidance()
        self.layout = self.current_layout()
        self.domains: dict[str, Domain] = {}
        self.notes: dict[str, Note] = {}
        self.skipped: dict[str, str] = {}
        self.siblings = {project.checked(Path(".agentoon/sources", name)): "@" + name
                         for name in project.config.tools.sibling_sources}
        self.changed: dict[str, float] = {}
        self.reviews = {k: item for k, item in DreamReview(project).read().items() if item.to != "oversize"}
        for folder, _ in project.folders(include_requests=False):
            if not project.task_base(folder) and (folder == project.root or project.domain_marker(folder)):
                self.add_domain(folder)
        for role in ROOT_SPECIALISTS:
            folder = project.checked(Path(".agentoon", role))
            if project.domain_marker(folder):
                self.add_domain(folder)
        for folder in self.siblings:
            self.add_domain(folder)
        for folder in digester.scopes():
            base = project.task_base(folder)
            if base and (project.archived(folder) or (digester.skip_legacy_tasks and base.name == TASKS)):
                continue
            if base and project.task_ownership(folder)[0] not in {"task", "domain"}:
                continue
            self.add_note(folder, base)
        self.answers = {k: item for k, item in self.reviews.items() if item.answer and item.domain in self.domains}

    def current_layout(self) -> dict[str, str | list[str]]:
        layout: dict[str, str | list[str]] = {}
        if self.project.store:
            layout["agentoon_requests"] = ".oo/requests/<root>/request.md and requests.jsonl for descendants. task.yaml is legacy."
        names = sorted(path.name for path in self.project.root.iterdir()
                       if not path.name.startswith(".") and path.is_dir())
        if sum(len(name) + 3 for name in names) <= 4096:
            layout["visible_root_directories"] = names
        return layout

    def read_guidance(self) -> str:
        path = self.project.checked(Path("AGENTS.md"))
        return path.read_text() if path.is_file() else ""

    def add_domain(self, folder: Path) -> None:
        name = self.siblings.get(folder, str(folder.relative_to(self.project.root)))
        if name in self.domains:
            raise ValueError(f"Ambiguous dream domain {name}")
        domain = self.domains[name] = Domain.capture(self.project, folder)
        previous = self.progress.knowledge.get(name)
        if self.progress.knowledge and previous != Digester.fingerprint(domain.original) and folder.is_dir():
            self.changed[name] = domain.path.stat().st_mtime if domain.path.exists() else folder.stat().st_mtime

    def add_note(self, folder: Path, base: Path | None) -> None:
        project = self.project
        row = project.record(folder)
        log = project.memory_log(folder)
        if not (row and row.parent) and not log.recent.exists():
            return
        captured = log.snapshot()
        if not captured.text.strip():
            return
        modified = row.noted if row and row.parent else log.recent.stat().st_mtime
        if base:
            key = RequestTree.identifier(project, folder)
            plan, _ = project.task_description(folder)
            parents = project.requester_chain(folder)
            packages = project.task_ownership(folder)[1]
            domain = packages[0] if len(packages) == 1 else str(project.task_owner(folder).relative_to(project.root))
            if domain not in self.domains:
                self.skipped[key] = domain
                return
            note = Note(folder, domain, plan.status if plan else "unknown", captured, modified,
                        project.description(folder), RequestTree.identifier(project, parents[-1]) if parents else "",
                        RequestTree.identifier(project, parents[0]) if parents else key)
        else:
            domain = self.siblings.get(folder, str(folder.relative_to(project.root)))
            if domain not in self.domains:
                self.add_domain(folder)
            key = "domain:" + domain
            note = Note(folder, domain, "domain", captured, modified)
        if key in self.notes:
            raise ValueError(f"Duplicate memory identifier {key}")
        if note.fingerprint(captured.text) != self.progress.processed.get(key):
            self.notes[key] = note

    def changes(self) -> list[float]:
        return [*self.changed.values(), *(note.modified for note in self.notes.values())]

    def save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        ProjectStore.write(self.state, self.progress.model_dump_json())


class DreamBatch:
    def __init__(self, snapshot: DreamSnapshot, limit: int) -> None:
        self.snapshot = snapshot
        self.limit = limit
        self.notes: dict[str, Note] = {}
        self.replies: dict[str, Review] = {}
        self.focus: set[str] = set()
        self.bodies: dict[str, str] = {}
        self.blocked: list[str] = []
        self.alerts: dict[str, str] = {}
        self.directory = {name: domain.description for name, domain in snapshot.domains.items()}
        self.groups: list[dict[str, object]] = []
        oldest = sorted(snapshot.notes.items(), key=lambda pair: (pair[1].modified, pair[0]))
        self.units = {**{key: note.domain for key, note in oldest},
                      **{key: item.domain for key, item in sorted(snapshot.answers.items())},
                      **{"knowledge:" + name: name for name in sorted(snapshot.changed)}}
        self.select()

    def ancestors(self, name: str) -> list[str]:
        path = Path(name)
        return [str(p) for p in [*reversed(path.parents), path] if str(p) in self.directory]

    def measure(self, keys: list[str]) -> int:
        self.bodies.clear()
        self.notes.clear()
        self.replies.clear()
        self.focus.clear()
        for key in keys:
            name = self.units[key]
            self.focus.add(name)
            for parent in self.ancestors(name):
                self.bodies[parent] = self.snapshot.domains[parent].body
            if key in self.snapshot.notes:
                self.notes[key] = self.snapshot.notes[key]
            if key in self.snapshot.answers:
                self.replies[key] = self.snapshot.answers[key]
        return len(self.prompt())

    def select(self) -> None:
        groups: dict[str, list[str]] = {}
        for key, name in self.units.items():
            if name not in self.directory:
                self.blocked.append(key)
            else:
                groups.setdefault(name, []).append(key)
        self.sizes = {name: dict(knowledge_chars=len(domain.body), changed=name in groups,
                                knowledge_changed=name in self.snapshot.changed,
                                changed_memory_chars=sum(len(self.snapshot.notes[k].captured.text)
                                                         for k in groups.get(name, []) if k in self.snapshot.notes))
                      for name, domain in self.snapshot.domains.items()}
        self.mode = "oversized" if self.blocked else "idle"
        if not groups:
            return
        eligible = {key: name for key, name in self.units.items() if name in self.directory}
        scopes = DreamGroups(set(self.directory), self.snapshot.notes).partition(eligible)
        selected: list[str] = []
        self.mode = "oversized"
        for keys in scopes:
            size = self.measure(keys)
            self.groups.append(dict(focus=sorted(self.focus), notes=len(self.notes), snapshot_chars=size))
            if size <= self.limit:
                if not selected:
                    self.mode = "project" if len(scopes) == 1 else "scope"
                    selected = keys
                continue
            domains: dict[str, list[str]] = {}
            for key in keys:
                domains.setdefault(eligible[key], []).append(key)
            selected = self.fit_domains(domains, selected)
        self.measure(selected)

    def fit_domains(self, groups: dict[str, list[str]], selected: list[str]) -> list[str]:
        for name, keys in groups.items():
            if self.measure(keys) <= self.limit:
                if not selected:
                    self.mode = "domain"
                    selected = keys
                    for ancestor in self.ancestors(name)[1:]:
                        branch = [k for child, items in groups.items()
                                  if Path(child).is_relative_to(ancestor) for k in items]
                        if len(branch) > len(keys) and self.measure(branch) <= self.limit:
                            selected = branch
                            self.mode = "branch"
                            break
                continue
            chunk: list[str] = []
            for key in keys:
                size = self.measure([key])
                if size > self.limit:
                    self.blocked.append(key)
                    self.alerts[name] = (
                        f"Dream skipped oversized input in {name}. A single item with its required context needs "
                        f"{size:,} characters against a {self.limit:,} limit. Review the knowledge, notes or budget. "
                        "Acknowledging leaves the work pending."
                    )
                elif not selected and self.measure([*chunk, key]) <= self.limit:
                    chunk.append(key)
            if chunk:
                self.mode = "requests"
                selected = chunk
        return selected

    def prompt(self) -> str:
        return json.dumps(dict(directory=self.directory, knowledge=self.bodies, guidance=self.snapshot.guidance,
                               current_layout=self.snapshot.layout, focus=sorted(self.focus),
                               notes={key: dict(domain=n.domain, status=n.status, title=n.title,
                                                parent=n.parent, last_modified=date.fromtimestamp(n.modified).isoformat() if n.modified else None,
                                                memory=n.captured.text) for key, n in self.notes.items()},
                               clarifications=[item.model_dump() for key, item in self.snapshot.reviews.items()
                                               if key in self.replies or (not item.answer and item.domain in self.focus)]),
                          ensure_ascii=False, separators=(",", ":"))

    def scope(self) -> DreamScope:
        return DreamScope(requests={key: len(note.captured.text) for key, note in self.notes.items() if note.status != "domain"},
                          domains={name: d.references for name, d in self.snapshot.domains.items()},
                          linked={name: d.body for name, d in self.snapshot.domains.items() if name not in self.bodies},
                          lookup_chars=max(0, self.limit - len(self.prompt())),
                          focus=sorted(self.focus))

    def deferred(self) -> int:
        return len(self.units) - len(self.notes) - len(self.replies) - len(self.focus.intersection(self.snapshot.changed))

    def summary(self) -> dict[str, object]:
        return dict(mode=self.mode, focus=sorted(self.focus), domains=len(self.directory), knowledge_included=len(self.bodies),
                    notes=len(self.notes), replies=len(self.replies), deferred=self.deferred(), blocked=self.blocked, alerts=self.alerts,
                    excluded_or_unknown=self.snapshot.skipped,
                    snapshot_chars=len(self.prompt()) if self.focus else 0, limit_chars=self.limit)
