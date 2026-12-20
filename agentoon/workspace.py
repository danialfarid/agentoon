import fcntl
import json
import os
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, ValidationInfo, model_validator

from agentoon.config import (
    CONFIG,
    DESCRIPTION_LIMIT,
    SETTINGS,
    ROOT_SPECIALISTS,
    Assignment,
    Choice,
    Config,
    Kind,
    Route,
    Schema,
    Scope,
    Text,
)
from agentoon.labels import TaskLabel
from agentoon.storage import PortableMemory, ProjectStore, RequestMemory, RequestRecord
from agentoon.memory_log import MemoryLog
from agentoon.task_description import DESCRIPTION, TICKET, CalendarDate, Size, Status, TaskDescription

PROJECT_INSTRUCTIONS = "AGENTS.md"
KNOWLEDGE = "knowledge.md"
MEMORY = "memory.md"
LEGACY_NAMES = {KNOWLEDGE: "mem-lt.md", MEMORY: "mem-st.md"}
GOAL = "task.md"
TASKS = "tasks"
METADATA = ".oo"
REQUEST_FOLDER = "requests"
REQUESTS = f"{METADATA}/{REQUEST_FOLDER}"
LEGACY_REQUESTS = ".oo-requests"
REQUEST_TICKET = "request.yaml"
REQUESTER = ".requester"
DOMAIN_DIRECTORY_LIMIT = 4000
TEST_DIRECTORIES = frozenset({"test", "tests", "__tests__"})
TASK_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*")


class DomainSession(Schema):
    package: Text
    route: Route
    backend: Text
    native_memory: bool
    session_id: Text = ""
    coder_permissions: dict[str, bool] | None = None

    def bind(self, session_id: str) -> None:
        if not session_id or (self.session_id and self.session_id != session_id):
            raise ValueError("Provider did not return the expected domain session")
        self.session_id = session_id


SESSION = ".domain.json"
ASSIGNMENT = ".assignment.json"


class Step(Scope):
    points: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    impact: int | None = Field(default=None, ge=1, le=5)
    size: Size | None = None
    eta_date: CalendarDate | None = None
    name: Annotated[str, Field(pattern="^" + TASK_NAME.pattern + "$")] | None = None
    follow_up: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$",
                                  validation_alias=AliasChoices("follow_up", "follow-up"),
                                  serialization_alias="follow-up")
    goal: Text

    @model_validator(mode="after")
    def check_target(self, info: ValidationInfo) -> "Step":
        if self.agents is not None:
            raise ValueError("Only folder configuration can define allowed agents")
        if (self.name is None) == (self.follow_up is None):
            raise ValueError("Specify name for a new agent or follow-up for an existing one, never both")
        if self.follow_up:
            if info.context != "checkpoint" and self.model_fields_set != {"follow_up", "goal"}:
                raise ValueError("Supply only follow-up and goal for a named conversation")
        elif info.context not in ("checkpoint", "delegate"):
            TaskLabel.validate_child(self.target, self.description)
            if self.effort is not None or not isinstance(self.model, str) or ":" not in self.model:
                self.explicit()
        return self

    @property
    def target(self) -> str:
        return self.follow_up or self.name


@dataclass
class Context:
    kind: Kind
    choice: Choice
    packages: list[str]
    memory: str
    goal: str
    follow_up: str | None = None
    knowledge: str = ""
    project_knowledge: str = ""
    route: Route | None = None
    role_guidance: str = ""
    cache_scope: tuple[str, ...] = ()
    project_instructions: str = ""


class Workspace:
    store: ProjectStore | None = None

    def __init__(self, root: Path, verbose: bool = False, termdeck_port: int | None = None) -> None:
        self.verbose = verbose
        self.root = root.resolve(strict=True)
        self.config = Config.read(self.root)
        self.store = ProjectStore(self.root) if (self.root / SETTINGS).exists() else None
        self.interactive = False
        from agentoon.deck import Deck
        self.termdeck_port = Deck(self.root, termdeck_port).port

    @property
    def backend(self) -> Literal["direct", "termdeck"]:
        return "termdeck" if self.interactive else self.config.backend

    @staticmethod
    def save(path: Path, text: str) -> None:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            temporary.write(text)
        Path(temporary.name).replace(path)

    @staticmethod
    def initialize(root: Path, *, legacy_tasks: bool = False, portable: bool = False) -> None:
        defaults = Path(__file__).with_name("defaults.toml")
        if Config.path(root).exists():
            raise FileExistsError(Config.path(root))
        path = root / (SETTINGS if portable else CONFIG)
        path.parent.mkdir(exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            output.write(defaults.read_text(encoding="utf-8"))
        if legacy_tasks:
            (root / TASKS).mkdir(exist_ok=True)
        standards = root / "coding-standards.md"
        if not standards.exists():
            Workspace.save(standards, (Path(__file__).with_name("prompts") / standards.name).read_text(encoding="utf-8"))
        Workspace.create_memory(root)

    def record(self, folder: Path) -> RequestRecord | None:
        if not self.store or folder.parts[:len(self.root.parts)] != self.root.parts:
            return None
        candidate = self.store.records.get(self.task_name(folder))
        return candidate if candidate and self.task_base(folder) else None

    def runtime(self, folder: Path, create: bool = False) -> Path:
        if not self.record(folder):
            return folder
        from agentoon.request_tree import RequestTree

        path = self.checked(Path(".agentoon/runtime") / RequestTree.identifier(self, folder))
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def stored(self, folder: Path) -> Path:
        if self.store and (record := self.record(folder)):
            return self.store.paths[record.id] / ("requests.jsonl" if record.parent else "request.md")
        return self.ticket_file(folder)

    @staticmethod
    def memory_path(folder: Path, name: str) -> Path:
        metadata = folder / METADATA
        if metadata.is_symlink() or (metadata.exists() and not metadata.is_dir()):
            raise ValueError(f"Invalid Agentoon metadata directory: {metadata}")
        paths = [metadata / name, folder / name, folder / LEGACY_NAMES[name]]
        if any(path.is_symlink() for path in paths):
            raise ValueError(f"Symlinked memory file in {folder}")
        existing = [path for path in paths if path.exists()]
        if len(existing) > 1:
            raise ValueError(f"Resolve conflicting memory files: {existing}")
        if existing:
            return existing[0]
        if (Workspace.request_storage(folder.parent) or (folder / REQUEST_TICKET).is_file()
                or (folder / GOAL).is_file() or (folder / TICKET).is_file()
                or any((folder / key).is_file() for key in (*LEGACY_NAMES, *LEGACY_NAMES.values()))):
            return folder / name
        return metadata / name

    @staticmethod
    def create_memory(folder: Path) -> None:
        paths = [Workspace.memory_path(folder, name) for name in (KNOWLEDGE, MEMORY)]
        for name, path in zip((KNOWLEDGE, MEMORY), paths):
            path.parent.mkdir(exist_ok=True)
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
            except FileExistsError:
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f"Invalid memory file: {path}")
            else:
                os.close(descriptor)
            Workspace.memory_path(folder, name)

    def checked(self, relative: Path) -> Path:
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Expected a project-relative path, got {relative}")
        path = self.root / relative
        if path.resolve() != path:
            raise ValueError(f"Symlinked scope or file: {relative}")
        return path

    @staticmethod
    def domain_marker(folder: Path) -> bool:
        return any((folder / name).is_file() and not (folder / name).is_symlink()
                   for name in (CONFIG, KNOWLEDGE, LEGACY_NAMES[KNOWLEDGE])) or (
            not (folder / METADATA).is_symlink() and (folder / METADATA / KNOWLEDGE).is_file()
            and not (folder / METADATA / KNOWLEDGE).is_symlink())

    @staticmethod
    def request_storage(folder: Path) -> bool:
        return folder.name == LEGACY_REQUESTS or folder.parts[-2:] == (METADATA, REQUEST_FOLDER)

    @staticmethod
    def storage_owner(base: Path) -> Path:
        return base.parent.parent if base.parent.name == METADATA else base.parent

    def is_request(self, task: Path) -> bool:
        base = self.task_base(task)
        return base is not None and self.request_storage(base)

    def task_owner(self, task: Path) -> Path:
        base = self.task_base(task)
        if base is None:
            raise ValueError("Expected a request or task path")
        return self.storage_owner(base)

    def task_base(self, folder: Path) -> Path | None:
        parts = self.project_parts(folder)
        for index, part in enumerate(parts):
            if part == METADATA and index + 1 < len(parts) and parts[index + 1] == REQUEST_FOLDER:
                storage = REQUESTS
            elif part in {TASKS, LEGACY_REQUESTS}:
                storage = part
            else:
                continue
            owner = self.root.joinpath(*parts[:index])
            if owner == self.root or self.domain_marker(owner):
                return owner / storage
        return None

    def top_task(self, task: Path) -> Path:
        base = self.task_base(task)
        if not base or base == task:
            raise ValueError("Expected a task under a project or domain tasks directory")
        return base / task.relative_to(base).parts[0]

    def task_chain(self, task: Path) -> list[Path]:
        base = self.top_task(task).parent
        return [folder for folder in self.ancestry(task) if folder.is_relative_to(base)]

    def project_parts(self, path: Path) -> tuple[str, ...]:
        prefix = self.root.parts
        if path.parts[:len(prefix)] != prefix:
            raise ValueError(f"Outside project: {path}")
        return path.parts[len(prefix):]

    def task_name(self, task: Path) -> str:
        parts = self.project_parts(task)
        if parts and parts[0] == TASKS and TASKS not in parts[1:]:
            parts = parts[1:]
        return "/".join(parts) or "."

    def archived(self, folder: Path) -> bool:
        base = self.task_base(folder)
        return bool(base and folder != base and folder.relative_to(base).parts[0].casefold() == "archive")

    def ticket_file(self, folder: Path) -> Path:
        base = self.task_base(folder)
        return folder / (REQUEST_TICKET if base and self.request_storage(base) else TICKET)

    def requester(self, folder: Path) -> Path | None:
        if record := self.record(folder):
            return self.task(record.parent) if record.parent else None
        link = self.checked(folder.relative_to(self.root) / REQUESTER)
        if link.is_file():
            parent = self.task(self.read(link))
            if parent == folder:
                raise ValueError("Self-referencing request")
            return parent
        return folder.parent if folder != self.top_task(folder) else None

    def requester_chain(self, folder: Path) -> list[Path]:
        visited = {folder}
        parents: list[Path] = []
        while parent := self.requester(folder):
            if parent in visited:
                raise ValueError("Circular request relationship")
            visited.add(parent)
            parents.append(parent)
            folder = parent
        return parents[::-1]

    def task(self, name: str) -> Path:
        parts = name.split("/")
        if not all(part and (not part.startswith(".") or part == LEGACY_REQUESTS
                             or part == METADATA and i + 1 < len(parts) and parts[i + 1] == REQUEST_FOLDER)
                   for i, part in enumerate(parts)):
            raise ValueError(f"Invalid request name {name!r}")
        if METADATA not in parts and LEGACY_REQUESTS not in parts and (TASKS not in parts or len(parts) == 1):
            storage = TASKS if self.store and name in self.store.records else next((key for key in (TASKS, REQUESTS, LEGACY_REQUESTS)
                            if (self.root / key / parts[0]).is_dir()), TASKS)
            parts.insert(0, storage)
        folder = self.checked(Path(*parts))
        base = self.task_base(folder)
        if not base:
            legacy = self.checked(Path(TASKS, name))
            if (legacy / GOAL).is_file():
                folder, base = legacy, self.root / TASKS
        if not base or folder == base:
            raise ValueError("Use NAME or an existing domain’s DOMAIN/.oo/requests/NAME")
        if not all(TASK_NAME.fullmatch(part) for part in folder.relative_to(base).parts):
            raise ValueError(f"Invalid task name {name!r}")
        if self.archived(folder):
            raise ValueError("tasks/archive is reserved for archived task trees")
        return folder

    def task_description(self, task: Path) -> tuple[TaskDescription | None, str]:
        if record := self.record(task):
            return record.plan.model_copy(deep=True), ""
        ticket = self.checked(self.ticket_file(task).relative_to(self.root))
        if ticket.is_symlink():
            raise ValueError(f"Symlinked ticket: {ticket}")
        if ticket.exists():
            if not ticket.is_file():
                raise ValueError(f"Invalid ticket: {ticket}")
            return TaskDescription.parse_yaml(ticket.read_text(encoding="utf-8"), ticket), ""
        path = task / DESCRIPTION
        if not path.is_file():
            return None, ""
        return TaskDescription.parse(self.read(path), path)

    def save_task_description(self, task: Path, plan: TaskDescription, body: str) -> Path:
        if self.store and (record := self.record(task)):
            with self.store.change(record.id) as updated:
                if updated.plan != record.plan:
                    raise ValueError("Request changed. Reload before editing.")
                if record.goal == record.plan.description and plan.description:
                    updated.goal = plan.description
                updated.plan = plan
            return self.stored(task)
        ticket = self.checked(self.ticket_file(task).relative_to(self.root))
        if ticket.is_symlink():
            raise ValueError(f"Symlinked ticket: {ticket}")
        legacy_goal = self.read(task / GOAL) if (task / GOAL).is_file() else ""
        brief, requirements = plan.sections(body, legacy_goal)
        values = plan.model_dump()
        values.update(title=plan.title or self.description(task) or task.name,
                      description=brief, requirements=requirements)
        self.save(ticket, TaskDescription.model_validate(values).render_yaml())
        return ticket

    def migrate_task(self, folder: Path, *, priority: int = 3) -> Path:
        folder = self.checked(folder.relative_to(self.root))
        base = self.task_base(folder)
        if (not base or folder == base or not folder.is_dir() or self.archived(folder)
                or not all(TASK_NAME.fullmatch(part) for part in folder.relative_to(base).parts)):
            raise ValueError("Expected an existing unarchived task")
        ticket = self.checked(self.ticket_file(folder).relative_to(self.root))
        with self.checked((folder / ".state.lock").relative_to(self.root)).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            plan, body = self.task_description(folder)
            if ticket.exists():
                return ticket
            legacy = folder / DESCRIPTION if (folder / DESCRIPTION).is_file() else folder / GOAL
            if not legacy.is_file():
                raise ValueError("Expected an existing task ticket or assignment")
            stamp = legacy.stat()
            plan = plan or TaskDescription(status="auto")
            values = plan.model_dump()
            values["priority"] = priority
            if values["size"] is None and values["points"] is not None:
                points = values["points"]
                values["size"] = "XS" if points <= 1 else "S" if points <= 2 else "M" if points <= 3 else "L" if points <= 5 else "XL"
            result = self.save_task_description(folder, TaskDescription.model_validate(values), body)
            os.utime(result, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return result

    def mark(self, task: Path, status: Status, *, locked: bool = False) -> None:
        if not locked:
            with self.checked((self.runtime(task, True) / ".state.lock").relative_to(self.root)).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.mark(task, status, locked=True)
            return
        plan, body = self.task_description(task)
        if plan and plan.status != status:
            reason = plan.blocked_reason if status == "blocked" else None
            self.save_task_description(task, TaskDescription.model_validate(
                {**plan.model_dump(), "status": status, "blocked_reason": reason}), body)
        elif not plan:
            self.save_task_description(task, TaskDescription(status=status), "")

    def package(self, name: str) -> Path:
        if name.startswith("@"):
            self.source_root(name)
            return self.checked(Path(".agentoon/sources") / name[1:])
        path = self.checked(Path(name))
        if METADATA in path.relative_to(self.root).parts or self.task_base(path) or not path.is_dir():
            raise ValueError(f"Expected a package directory in the project: {name}")
        return path

    def source_root(self, name: str) -> Path:
        if not name.startswith("@"):
            return self.package(name)
        sibling = name[1:]
        if sibling not in self.config.tools.sibling_sources:
            raise ValueError(f"Unlisted sibling source: {name}")
        source = self.root.parent / sibling
        if source.resolve() != source or source == self.root or not source.is_dir():
            raise ValueError(f"Expected a sibling checkout: {source}")
        return source

    def task_scope(self, task: Path) -> Scope:
        if record := self.record(task):
            return record.scope.model_copy(deep=True)
        if (domain := self.config.domains.get(str(task.relative_to(self.root)))) is not None:
            return Scope.model_validate(domain.model_dump(include=set(Scope.model_fields), exclude_none=True))
        return Scope.model_validate(tomllib.loads(self.read(task / CONFIG)))

    def description(self, folder: Path) -> str:
        if record := self.record(folder):
            title = record.plan.title
            if (record.parent and record.plan.description and folder.name.startswith("r-")
                    and title == " ".join(record.plan.description.split())[:DESCRIPTION_LIMIT]):
                return TaskLabel.request_title(record.plan.description)
            return title or folder.name
        if self.task_base(folder) and ((folder / DESCRIPTION).is_file() or self.ticket_file(folder).exists() or self.ticket_file(folder).is_symlink()):
            plan, _ = self.task_description(folder)
            if plan and plan.title:
                if (plan.description and folder.name.startswith("r-")
                        and plan.title == " ".join(plan.description.split())[:DESCRIPTION_LIMIT]
                        and (folder / REQUESTER).is_file()):
                    return TaskLabel.request_title(plan.description)
                return plan.title
        knowledge = self.memory_path(folder, KNOWLEDGE)
        if knowledge.is_file() and not knowledge.is_symlink():
            for line in self.read(knowledge).splitlines():
                label, _, text = line.removeprefix("- ").partition(":")
                if label == "Description" and text.strip():
                    return " ".join(text.split())[:DESCRIPTION_LIMIT]
        return ""

    def task_label(self, task: Path, packages: list[str]) -> TaskLabel:
        kind, _ = self.task_ownership(task)
        scopes = [TaskLabel.display_package(name) for name in packages]
        label = TaskLabel.for_task(self.root, task, scopes, self.description(task))
        role = kind if task != self.top_task(task) else ""
        return TaskLabel(ROOT_SPECIALISTS.get(kind, label.scope), label.purpose, role)

    def can_resume(self, saved: DomainSession) -> bool:
        backend_matches = saved.backend == self.backend or (self.interactive and saved.backend == "direct")
        return backend_matches and saved.native_memory == self.config.native_memory

    def session(self, task: Path) -> DomainSession:
        saved = DomainSession.model_validate_json(self.read(task / SESSION))
        if not saved.session_id:
            raise ValueError("Missing provider session ID")
        if not self.can_resume(saved):
            raise ValueError("Resume with the original backend and native_memory setting")
        return saved

    def resolve_follow_up(self, parent: Path, scope: Step) -> str:
        if not scope.follow_up:
            raise ValueError("Missing conversation name")
        if scope.kind not in (None, "domain") or scope.model is not None or scope.effort is not None:
            raise ValueError("Follow-ups use the original domain, model and effort")
        previous = self.checked((parent / scope.follow_up).relative_to(self.root))
        if (previous / ".termdeck.json").is_file() and not (previous / "result.json").exists():
            raise ValueError(f"Worker {scope.follow_up} is still running; reattach with agentoon resume first")
        if not (previous / "result.json").is_file() or not (previous / SESSION).is_file():
            raise ValueError(f"Unknown or unfinished worker: {scope.follow_up}")
        if (previous / ".follow-up").exists():
            raise ValueError(f"Resume the pending follow-up to {scope.follow_up} first")
        saved = self.session(previous)
        kind, packages = self.task_ownership(previous)
        if kind == "code":
            if (not saved.coder_permissions or self.task_ownership(parent) != ("domain", [saved.package])
                    or packages != [saved.package] or self.context(previous).route != saved.route):
                raise ValueError("Coder follow-ups require the original owning domain and route")
        elif kind != "domain" or saved.coder_permissions is not None:
            raise ValueError("Unknown worker role for follow-up")
        if scope.packages is not None and scope.packages != [saved.package]:
            raise ValueError("A follow-up must use the original domain")
        return saved.package

    def folders(self, *, include_requests: bool = True) -> Iterator[tuple[Path, list[str]]]:
        excluded = {"node_modules", "__pycache__", "vendor", "build", "dist", *self.config.exclude_dirs}
        if include_requests and self.store:
            self.store.reload()
            for record in tuple(self.store.records.values()):
                path = self.task(record.id)
                if self.task_name(path) != record.id:
                    raise ValueError(f"Invalid request identity: {record.id}")
                metadata = [GOAL, CONFIG, TICKET, KNOWLEDGE, MEMORY]
                runtime = self.runtime(path)
                if runtime.is_dir():
                    metadata.extend(os.listdir(runtime))
                yield path, metadata
        for directory, folders, files in os.walk(self.root):
            folder = Path(directory)
            if self.store and folder == self.store.base:
                folders.clear()
                continue
            if folder != self.root and folder.name == METADATA:
                folders[:] = [name for name in folders if name == REQUEST_FOLDER]
                continue
            if METADATA in folders:
                metadata = self.checked(folder.relative_to(self.root) / METADATA)
                files.extend(name for name in (KNOWLEDGE, MEMORY) if (metadata / name).is_file())
            folders[:] = sorted(name for name in folders if (name in {METADATA, LEGACY_REQUESTS}
                                or not name.startswith(".")) and name not in excluded)
            base = self.task_base(folder)
            if base:
                ticket = REQUEST_TICKET if self.request_storage(base) else TICKET
                if ticket in folders:
                    folders.remove(ticket)
                    files.append(ticket)
                if REQUEST_TICKET in files:
                    files.append(TICKET)
            if folder == base:
                folders[:] = [name for name in folders if name.casefold() != "archive"]
            yield folder, files

    def request_domain(self, folder: Path) -> Path:
        _, packages = self.task_ownership(folder)
        return self.package(packages[0]) if len(packages) == 1 else self.task_owner(folder)

    def delegation_root(self, caller: Path) -> Path:
        return self.request_domain(caller) if self.requester(caller) else self.root

    def directory(self, caller: Path, *, for_prompt: bool = False) -> dict[str, object]:
        domains: list[str] = []
        tasks: list[str] = []
        agents: list[str] = []
        allowed: dict[str, list[str]] = {}
        from agentoon.model_catalog import latest_by_family

        available = self.config.fresh_available(self.termdeck_port)
        base = self.task_base(caller) or self.root / TASKS
        _, packages = self.task_ownership(caller)
        owners = [self.package(name) for name in packages] or [self.storage_owner(base)]
        routing_root = self.delegation_root(caller) if for_prompt and self.is_request(caller) else None
        if (pool := self.allowed_agents(base)) is not None:
            allowed[TASKS] = [model for model in available if self.config.fresh_allowed(model, pool, available)]
        for folder, files in self.folders():
            if base := self.task_base(folder):
                if not folder.is_relative_to(caller) or folder == base:
                    continue
                if GOAL not in files and DESCRIPTION not in files and TICKET not in files:
                    continue
                tasks.append(self.task_name(folder))
                if folder.parent == caller and SESSION in files and "result.json" in files:
                    session = DomainSession.model_validate_json(self.read(folder / SESSION))
                    if self.can_resume(session) and ".follow-up" not in files:
                        agents.append(f"{folder.name}={session.package}")
            elif folder != self.root and (CONFIG in files or KNOWLEDGE in files or LEGACY_NAMES[KNOWLEDGE] in files):
                relative = folder.relative_to(self.root)
                if any(part.casefold() in TEST_DIRECTORIES for part in relative.parts):
                    continue
                if routing_root is not None:
                    if not folder.is_relative_to(routing_root):
                        continue
                elif not any(folder.is_relative_to(owner) or owner.is_relative_to(folder) for owner in owners):
                    continue
                name = str(relative)
                domains.append(name)
                pool = self.allowed_agents(folder)
                if pool is not None:
                    allowed[name] = [model for model in available if self.config.fresh_allowed(model, pool, available)]
        siblings = ["@" + name for name in self.config.tools.sibling_sources
                    if routing_root == self.root or self.root in owners or "@" + name in packages]
        for name in siblings:
            pool = self.allowed_agents(self.checked(Path(".agentoon/sources") / name[1:]))
            if pool is not None:
                allowed[name] = [model for model in available if self.config.fresh_allowed(model, pool, available)]
        directory: dict[str, object] = {"available": available,
                                        "latest": latest_by_family(available), "allowed_models": allowed,
                                        "latest_allowed": {name: latest_by_family({model: available[model] for model in models})
                                                           for name, models in allowed.items()}}
        if siblings:
            directory["sibling_sources"] = siblings
        if for_prompt and self.is_request(caller):
            domains = [name for name in domains if self.root / name not in owners]
        directory["domains"] = self.domain_outline(domains, DOMAIN_DIRECTORY_LIMIT) if for_prompt else domains
        directory["tasks"] = tasks
        directory["follow-up"] = agents
        return directory

    def outline(self, start: Path, depth: int | None, search: str, *, tasks: bool) -> str:
        if depth is not None and depth < 0:
            raise ValueError("Depth must be nonnegative")
        needle = search.strip().casefold()
        rows: list[str] = []
        for folder, files in self.folders():
            if not folder.is_relative_to(start):
                continue
            if depth is not None and len(folder.relative_to(start).parts) > depth:
                continue
            if tasks:
                if not self.task_base(folder) or not {GOAL, DESCRIPTION, TICKET}.intersection(files):
                    continue
                name = self.task_name(folder)
            else:
                relative = folder.relative_to(self.root)
                if folder == self.root or self.task_base(folder) or not self.domain_marker(folder):
                    continue
                if any(part.casefold() in TEST_DIRECTORIES for part in relative.parts):
                    continue
                name = str(relative)
            description = self.description(folder)
            line = f"{name} — {description}" if description else name
            if needle in line.casefold():
                rows.append(line)
        return "\n".join(rows) or "No matches"

    def domain_outline(self, domains: list[str], limit: int | None = None) -> str:
        lines: list[str] = []
        used = 0
        for name in sorted(domains, key=lambda path: (path.count("/"), path)):
            description = self.description(self.root / name)
            line = f"{name} — {description}" if description else name
            if limit is not None and used + len(line) + 2 > limit:
                lines.append("…")
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def prompt_identity(self, caller: Path) -> str:
        if self.is_request(caller):
            from agentoon.request_tree import RequestTree

            parent = self.requester(caller)
            return json.dumps({"request": RequestTree.identifier(self, caller),
                               "requester": RequestTree.identifier(self, parent) if parent else "user"},
                              separators=(",", ":"))
        identity = {"task_id": self.task_name(caller), "path": str(caller.relative_to(self.root))}
        if parent := self.requester(caller):
            identity["requester"] = self.task_name(parent)
        else:
            identity["requester"] = "user"
        return json.dumps(identity, ensure_ascii=False, separators=(",", ":"))

    def prompt_directory(self, caller: Path) -> str:
        directory = self.directory(caller, for_prompt=True)
        if self.is_request(caller):
            from agentoon.request_tree import RequestTree

            directory.pop("tasks", None)
            directory.pop("follow-up", None)
            directory["requests"] = RequestTree(self).outline(caller, open_only=True)
        directory["available"] = list(directory["available"])
        return json.dumps(directory, ensure_ascii=False, separators=(",", ":"))

    def create_scope(self, folder: Path, scope: Scope, goal: str | None = None, *, requirements: str = "",
                     plan: TaskDescription | None = None, assignment: Assignment | None = None,
                     manual_board_task: bool = False, requester: str | None = None) -> None:
        for name in scope.packages or []:
            self.package(name)
        if self.store and goal is None:
            if scope.agents is not None:
                relative = str(folder.relative_to(self.root))
                settings = self.root / SETTINGS
                with self.store.lock(settings.parent):
                    raw = settings.read_text()
                    if relative in tomllib.loads(raw).get("domains", {}):
                        raise FileExistsError(f"Edit the existing domain in {settings}")
                    raw += f"\n[domains.{json.dumps(relative)}]\nagents = {json.dumps(scope.agents)}\n"
                    config = Config.model_validate(tomllib.loads(raw))
                    self.store.write(settings, raw)
                    self.config = config
            self.create_memory(folder)
            return
        if goal is not None:
            if not goal.strip():
                raise ValueError("Task goal is empty")
            if scope.kind == "reader":
                self.task_settings(folder, scope)
            child = folder != self.top_task(folder)
            if not child and (folder.parent / "archive" / folder.name).exists():
                raise FileExistsError("An archived task already has this name")
            if child and not (self.record(folder.parent) or (folder.parent / GOAL).is_file() or (folder.parent / DESCRIPTION).is_file() or self.ticket_file(folder.parent).is_file()):
                raise ValueError("Create the parent task first")
            if manual_board_task and (scope.kind != "task" or plan is None or assignment is not None):
                raise ValueError("Manual board creation requires a planned task")
            if child and not isinstance(scope, Step) and not manual_board_task:
                TaskLabel.validate_child(folder.name, scope.description)
            if assignment is not None:
                if assignment != self.exact_assignment(scope):
                    raise ValueError("Pinned assignment disagrees with child scope")
                self.task_settings(folder, scope)
            elif (child and plan is None) or scope.model is not None or scope.effort is not None:
                assignment = self.validate_choice(folder, scope)
            portable = self.store is not None and self.is_request(folder)
            if not portable:
                if not child:
                    folder.parent.mkdir(parents=True, exist_ok=True)
                folder.mkdir()
            if isinstance(scope, Step):
                fields = {key: getattr(scope, key) for key in ("points", "impact", "size", "eta_date") if key in scope.model_fields_set}
                plan = TaskDescription.model_validate({"status": "active", **fields})
            initial = plan or TaskDescription(status="backlog")
            values = initial.model_dump()
            for key in ("priority", "impact"):
                if key not in initial.model_fields_set:
                    values[key] = 3
            if values["size"] is None and values["points"] is None:
                values["size"] = "M"
            values["title"] = scope.description or folder.name
            values["description"] = goal
            values["requirements"] = requirements if requirements.strip() != goal.strip() else ""
            plan = TaskDescription.model_validate(values)
            if portable and self.store:
                owner = self.task_owner(folder)
                if scope.kind in {"domain", "reader", "code"} and not scope.packages and owner != self.root:
                    scope = scope.model_copy(update={"packages": [str(owner.relative_to(self.root))]})
                self.store.create(RequestRecord(id=self.task_name(folder), parent=requester, plan=plan, goal=goal,
                                                scope=scope, assignment=assignment))
                return
            self.save_task_description(folder, plan, "")
            if assignment:
                self.save(folder / ASSIGNMENT, assignment.model_dump_json(exclude_none=True))
            self.save(folder / GOAL, goal.strip() + "\n")
        lines = [f"{key} = {json.dumps(value, ensure_ascii=False)}"
                 for key, value in scope.model_dump(include={"kind", "packages", "agents", "permission"}, exclude_none=True).items()]
        with (folder / CONFIG).open("x", encoding="utf-8") as output:
            output.writelines(line + "\n" for line in lines)
        self.create_memory(folder)

    def save_memory(self, folder: Path, memory: str | None = None, knowledge: str | None = None) -> list[str]:
        if memory is not None:
            raise ValueError("Memory is append-only")
        changed: list[str] = []
        for name, text in ((KNOWLEDGE, knowledge), (MEMORY, memory)):
            if text is not None:
                path = self.memory_path(folder, name)
                self.save(path, text + "\n" if text else "")
                changed.append(path.name)
        return changed

    def append_memory(self, folder: Path, note: str) -> None:
        addition = note.strip()
        if not addition:
            return
        folder = self.checked(folder.relative_to(self.root))
        if folder.parent == self.root / ".agentoon/sources":
            folder.mkdir(parents=True, exist_ok=True)
        if self.store and (row := self.record(folder)):
            if row.parent:
                from agentoon.compaction import Compaction
                import time

                with self.store.change(row.id) as updated:
                    updated.memory = (updated.memory.rstrip() + "\n" + addition).strip()
                    updated.noted = time.time()
                    updated.operation = None
                Compaction(self).request(folder)
                return
            target = self.store.paths[row.id]
        else:
            target = folder
        self.create_memory(target)
        if self.store and isinstance(log := self.memory_log(folder), PortableMemory):
            from agentoon.compaction import Compaction

            log.append(addition)
            Compaction(self).request(folder)
            return
        path = self.memory_path(target, MEMORY)
        data = ("\n" + addition + "\n").encode("utf-8")
        descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o666)
        try:
            if os.write(descriptor, data) != len(data):
                raise OSError(f"Short memory append: {path}")
        finally:
            os.close(descriptor)

        from agentoon.compaction import Compaction

        Compaction(self).request(folder)

    def memory_log(self, folder: Path) -> MemoryLog | RequestMemory:
        folder = self.checked(folder.relative_to(self.root))
        if self.store and (row := self.record(folder)):
            if row.parent:
                return RequestMemory(self.store, row.id)
            folder = self.store.paths[row.id]
        kind = PortableMemory if self.store and not (folder / ".memory-log").exists() else MemoryLog
        return kind(folder, self.memory_path(folder, MEMORY), self.memory_path(folder, KNOWLEDGE))

    def ancestry(self, folder: Path) -> list[Path]:
        return [parent for parent in reversed(folder.parents) if parent.is_relative_to(self.root)] + [folder]

    def read(self, path: Path) -> str:
        path = self.checked(path.relative_to(self.root))
        if (record := self.record(path.parent)) and path.name == GOAL:
            return record.goal
        if path.name in (MEMORY, LEGACY_NAMES[MEMORY]):
            folder = path.parent.parent if path.parent.name == METADATA else path.parent
            return self.memory_log(folder).snapshot().text.strip()
        return path.read_text(encoding="utf-8").strip()

    def allowed_agents(self, folder: Path) -> list[str] | None:
        for parent in reversed(self.ancestry(folder)[1:]):
            path = parent / CONFIG
            if (path.is_file() or str(parent.relative_to(self.root)) in self.config.domains or self.record(parent)) and (
                    agents := self.task_scope(parent).agents) is not None:
                return agents
        return self.config.defaults.agents

    def role_defaults(self, folder: Path, role: str) -> tuple[str | None, str | None]:
        model = effort = None
        for settings in (self.config.defaults, *(self.config.domains.get(str(path.relative_to(self.root)))
                                                for path in self.ancestry(folder))):
            if settings:
                model = getattr(settings, role, None) or model
                if isinstance(settings.effort, str):
                    effort = settings.effort
        return model, effort

    def assignment(self, task: Path, scope: Scope) -> Assignment | None:
        if record := self.record(task):
            return record.assignment
        if (task / ASSIGNMENT).is_file():
            assignment = Assignment.model_validate_json(self.read(task / ASSIGNMENT))
            if assignment.route and (assignment.model != f"{assignment.route.provider}:{assignment.route.name}"
                                     or assignment.effort != assignment.route.effort):
                raise ValueError("Saved assignment disagrees with its route")
            return assignment
        if scope.model is not None and scope.effort is not None:
            return Assignment(model=scope.model, effort=scope.effort)
        return None

    def context_label(self, folder: Path, category: str, current: Path | None = None) -> str:
        if folder == self.root:
            return f"Project {category}"
        if self.task_base(folder):
            from agentoon.request_tree import RequestTree

            if folder == current:
                return f"Request {category}"
            return f"Request {category}: {RequestTree.identifier(self, folder)}"
        if folder.parent == self.root / ".agentoon" and folder.name in ROOT_SPECIALISTS:
            return f"{ROOT_SPECIALISTS[folder.name]} {category}"
        return f"Domain {category}: {folder.relative_to(self.root)}"

    def notes(self, folders: list[Path], names: tuple[str, ...], sources: list[Path] | None = None,
              *, current: Path | None = None) -> str:
        blocks: list[str] = []
        for folder in folders:
            for name in names:
                row = self.record(folder)
                if row and row.parent:
                    content = row.knowledge if name == KNOWLEDGE else row.memory
                else:
                    location = self.store.paths[row.id] if row and self.store else folder
                    path = self.memory_path(location, name)
                    if not path.is_file():
                        continue
                    if sources is not None:
                        sources.append(path)
                    content = self.read(path)
                if content:
                    category = "knowledge" if name == KNOWLEDGE else "memory"
                    blocks.append(f"[{self.context_label(folder, category, current)}]\n{content}")
        return "\n\n".join(blocks)

    def task_ownership(self, task: Path, local: Scope | None = None) -> tuple[Kind, list[str]]:
        if record := self.record(task):
            scope = local or record.scope
            return scope.kind or "task", list(scope.packages or [])
        if self.ticket_file(task).exists() or self.ticket_file(task).is_symlink():
            self.task_description(task)
        if ((local is None or local.kind is None) and ((task / DESCRIPTION).is_file() or self.ticket_file(task).is_file())
                and not (task / GOAL).is_file() and not (task / CONFIG).is_file()):
            return "task", []
        kind: Kind = "task"
        packages: list[str] = []
        chain = self.task_chain(task)
        for folder in chain:
            if folder == task and local is not None:
                scope = local
            elif (folder / CONFIG).is_file():
                scope = self.task_scope(folder)
            else:
                continue
            kind = scope.kind or kind
            if kind in ROOT_SPECIALISTS:
                packages = []
            if scope.packages is not None:
                packages = scope.packages
            if kind in ROOT_SPECIALISTS and packages:
                raise ValueError("Project-wide specialists take a goal without package ownership")
        owner = self.storage_owner(chain[0])
        if kind in {"domain", "code", "reader"} and not packages and owner != self.root:
            packages = [str(owner.relative_to(self.root))]
        return kind, packages

    def task_settings(self, task: Path, local: Scope) -> tuple[Kind, list[str], list[str] | None]:
        kind, packages = self.task_ownership(task, local)
        if kind == "reader" and len(packages) != 1:
            raise ValueError("A reader needs exactly one source package")
        if kind in {"domain", "code", "reader"} and packages:
            agents = self.allowed_agents(self.package(packages[0]))
        else:
            base = self.root / TASKS if kind in ROOT_SPECIALISTS else self.top_task(task).parent
            agents = local.agents if local.agents is not None else self.allowed_agents(base)
        return kind, packages, agents

    def validate_choice(self, task: Path, scope: Scope, available: dict[str, list[str]] | None = None) -> Assignment:
        _, _, agents = self.task_settings(task, scope)
        if available is None:
            available = self.config.fresh_available(self.termdeck_port)
        route = self.config.select_fresh(Choice(model=scope.model, effort=scope.effort, agents=agents), available)
        return Assignment(model=f"{route.provider}:{route.name}", effort=route.effort, route=route)

    @staticmethod
    def exact_assignment(scope: Scope) -> Assignment:
        model, effort = scope.explicit()
        provider, name = model.split(":", 1)
        route = Route.model_validate({"provider": provider, "name": name, "effort": effort})
        if not name:
            raise ValueError("Missing model ID")
        return Assignment(model=model, effort=effort, route=route)

    def pinned_task_goal(self, task: Path) -> bool:
        if task == self.top_task(task) or not (task / ASSIGNMENT).is_file():
            return False
        parent = task.parent
        plans = [parent / "plan.json", parent / "follow-up.json"]
        turns = parent / ".turns"
        if turns.is_dir() and not turns.is_symlink():
            plans.extend(path / name for path in turns.iterdir() if path.is_dir() and not path.is_symlink()
                         for name in ("plan.json", "follow-up.json"))
        for path in plans:
            if path.is_file() and not path.is_symlink():
                plan = json.loads(self.read(path))
                if any(child.get("name") == task.name for child in plan.get("children", [])):
                    return True
        return False

    def context(self, task: Path, *, include_ticket_requirements: bool = True) -> Context:
        task_dirs = self.task_chain(task)
        owner = self.storage_owner(task_dirs[0])
        local = self.task_scope(task) if self.record(task) or (task / CONFIG).is_file() else Scope()
        kind, packages, agents = self.task_settings(task, local)
        domains = [self.package(name) for name in packages]
        if len(set(domains)) != len(domains):
            raise ValueError("Each domain must be listed once")
        if kind == "task" and domains:
            if len(domains) > self.config.max_children:
                raise ValueError("Increase max_children to fit the requested domains")
            if len(task_dirs) - 2 >= self.config.max_depth:
                raise ValueError("Increase max_depth to allow domain workers for this task")
        if kind == "domain" and len(domains) != 1:
            raise ValueError("A domain agent needs exactly one package")
        if kind == "code" and len(domains) > 1:
            raise ValueError("Assign one implementation owner per code task")

        assignment = self.assignment(task, local)
        choice = Choice(agents=agents)
        if assignment:
            choice.model, choice.effort = assignment.model, assignment.effort
        sources = [Path(__file__).with_name("prompts") / "worker.md"]
        instructions_path = self.checked(Path(PROJECT_INSTRUCTIONS))
        project_instructions = ""
        if instructions_path.is_file() and (rules := self.read(instructions_path)):
            sources.append(instructions_path)
            project_instructions = f"[Project instructions from {PROJECT_INSTRUCTIONS}]\n{rules}"
        project_knowledge = self.notes([self.root], (KNOWLEDGE,), sources)
        role_guidance = ""
        scope_owner = owner
        if kind == "code":
            standards = self.root / "coding-standards.md"
            if standards.is_file():
                sources.append(standards)
                role_guidance = self.read(standards)
        if kind in ROOT_SPECIALISTS:
            scope_owner = self.checked(Path(".agentoon", kind))
            if kind == "ops":
                from agentoon.ops import Operations

                role_guidance = Operations.guidance(sources)
            else:
                from agentoon.instructions import Instructions

                role_guidance = Instructions.design_skills() if kind == "ux" else Instructions.browser_tools(self.root)
        knowledge = ""
        recent = ""
        if kind == "reader":
            scope_owner = domains[0]
            knowledge = self.notes(self.ancestry(domains[0])[1:], (KNOWLEDGE,), sources)
        elif kind in {"domain", "code"} and domains:
            scope_owner = domains[0]
            knowledge = self.notes(self.ancestry(domains[0])[1:], (KNOWLEDGE,), sources)
            if kind == "domain":
                recent = self.notes(domains, (MEMORY,), sources)
        elif kind == "task":
            domain = domains[0] if len(domains) == 1 else owner
            knowledge = self.notes(self.ancestry(domain)[1:], (KNOWLEDGE,), sources)
            if self.request_storage(task_dirs[0]):
                recent = self.notes(self.ancestry(domain), (MEMORY,), sources)
        elif kind in ROOT_SPECIALISTS:
            knowledge = self.notes([scope_owner], (KNOWLEDGE, MEMORY), sources)
        isolated = kind in ROOT_SPECIALISTS or kind == "reader"
        shared = [task_dirs[0]]
        if kind in {"domain", "task"} and self.request_storage(task_dirs[0]):
            shared.extend(self.requester_chain(task))
        shared_notes = "" if isolated else self.notes(shared, (KNOWLEDGE, MEMORY), sources, current=task)
        scopes = [task] if isolated else task_dirs[1:]
        task_notes = self.notes(scopes, (KNOWLEDGE, MEMORY), current=task)
        goal = self.read(task / GOAL) if self.record(task) or (task / GOAL).is_file() else ""
        for folder in scopes:
            plan, body = self.task_description(folder)
            if not plan:
                continue
            brief, notes = plan.sections(body, self.read(folder / GOAL) if (folder / GOAL).is_file() else "")
            if folder == task and kind == "task" and plan.title and not self.pinned_task_goal(folder):
                goal = brief
            content = notes
            if content and content != goal and (folder != task or include_ticket_requirements):
                task_notes += f"\n\n[{self.context_label(folder, 'requirements', task)}]\n{content}"
        if not goal:
            raise ValueError(f"Empty goal in {task}")
        owners = [scope_owner, *sorted(domains)] if kind == "task" else [scope_owner]
        cache_scope = (kind, *(f"owner:{path.relative_to(self.root)}" for path in owners),
                       *(f"file:{path}" for path in sources))
        return Context(kind, choice, packages, "\n\n".join(filter(None, (recent, shared_notes, task_notes))), goal,
                       knowledge=knowledge, project_knowledge=project_knowledge, role_guidance=role_guidance,
                       route=assignment.route if assignment else None, cache_scope=cache_scope,
                       project_instructions=project_instructions)
