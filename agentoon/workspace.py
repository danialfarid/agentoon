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
from agentoon.task_description import DESCRIPTION, Status, TaskDescription

KNOWLEDGE = "knowledge.md"
MEMORY = "memory.md"
LEGACY_NAMES = {KNOWLEDGE: "mem-lt.md", MEMORY: "mem-st.md"}
GOAL = "task.md"
TASKS = "tasks"
TASK_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*")


class DomainSession(Schema):
    package: Text
    route: Route
    backend: Text
    native_memory: bool
    session_id: Text = ""

    def bind(self, session_id: str) -> None:
        if not session_id or (self.session_id and self.session_id != session_id):
            raise ValueError("Provider did not return the expected domain session")
        self.session_id = session_id


SESSION = ".domain.json"
ASSIGNMENT = ".assignment.json"


class Step(Scope):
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


class Workspace:
    def __init__(self, root: Path, verbose: bool = False) -> None:
        self.verbose = verbose
        self.root = root.resolve(strict=True)
        self.config = Config.read(self.root)
        self.interactive = False

    @property
    def backend(self) -> Literal["direct", "termdeck"]:
        return "termdeck" if self.interactive else self.config.backend

    @staticmethod
    def save(path: Path, text: str) -> None:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            temporary.write(text)
        Path(temporary.name).replace(path)

    @staticmethod
    def initialize(root: Path) -> None:
        defaults = Path(__file__).with_name("defaults.toml")
        with (root / CONFIG).open("x", encoding="utf-8") as output:
            output.write(defaults.read_text(encoding="utf-8"))
        (root / TASKS).mkdir(exist_ok=True)
        standards = root / "coding-standards.md"
        if not standards.exists():
            Workspace.save(standards, Path(__file__).with_name(standards.name).read_text(encoding="utf-8"))
        Workspace.create_memory(root)

    @staticmethod
    def memory_path(folder: Path, name: str) -> Path:
        current = folder / name
        legacy = folder / LEGACY_NAMES[name]
        if legacy.exists():
            if current.exists():
                raise ValueError(f"Resolve conflicting memory files: {current} and {legacy}")
            return legacy
        return current

    @staticmethod
    def create_memory(folder: Path) -> None:
        for name in (KNOWLEDGE, MEMORY):
            path = Workspace.memory_path(folder, name)
            if not path.exists():
                path.touch(exist_ok=False)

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
                   for name in (CONFIG, KNOWLEDGE, LEGACY_NAMES[KNOWLEDGE]))

    def task_base(self, folder: Path) -> Path | None:
        relative = folder.relative_to(self.root)
        for index, part in enumerate(relative.parts):
            if part == TASKS:
                owner = self.root.joinpath(*relative.parts[:index])
                if owner == self.root or self.domain_marker(owner):
                    return owner / TASKS
        return None

    def top_task(self, task: Path) -> Path:
        base = self.task_base(task)
        if not base or base == task:
            raise ValueError("Expected a task under a project or domain tasks directory")
        return base / task.relative_to(base).parts[0]

    def task_chain(self, task: Path) -> list[Path]:
        base = self.top_task(task).parent
        return [folder for folder in self.ancestry(task) if folder.is_relative_to(base)]

    def task_name(self, task: Path) -> str:
        base = self.root / TASKS
        if task.is_relative_to(base) and TASKS not in task.relative_to(base).parts:
            return str(task.relative_to(base))
        return str(task.relative_to(self.root))

    def archived(self, folder: Path) -> bool:
        base = self.task_base(folder)
        return bool(base and folder != base and folder.relative_to(base).parts[0].casefold() == "archive")

    def task(self, name: str) -> Path:
        parts = name.split("/")
        if not all(part and not part.startswith(".") for part in parts):
            raise ValueError(f"Invalid task name {name!r}")
        if TASKS not in parts or len(parts) == 1:
            parts.insert(0, TASKS)
        folder = self.checked(Path(*parts))
        base = self.task_base(folder)
        if not base:
            legacy = self.checked(Path(TASKS, name))
            if (legacy / GOAL).is_file():
                folder, base = legacy, self.root / TASKS
        if not base or folder == base:
            raise ValueError("Use NAME or an existing domain's DOMAIN/tasks/NAME")
        if not all(TASK_NAME.fullmatch(part) for part in folder.relative_to(base).parts):
            raise ValueError(f"Invalid task name {name!r}")
        if self.archived(folder):
            raise ValueError("tasks/archive is reserved for archived task trees")
        return folder

    def task_description(self, task: Path) -> tuple[TaskDescription | None, str]:
        path = task / DESCRIPTION
        if not path.is_file():
            return None, ""
        return TaskDescription.parse(self.read(path), path)

    def mark(self, task: Path, status: Status) -> None:
        path = self.checked((task / DESCRIPTION).relative_to(self.root))
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            updated = TaskDescription.changed(text, path, status)
            if updated != text:
                self.save(path, updated)
        elif status == "active" and (task / "result.json").exists():
            self.save(path, TaskDescription.initial(status))

    def package(self, name: str) -> Path:
        path = self.checked(Path(name))
        if self.task_base(path) or not path.is_dir():
            raise ValueError(f"Expected a package directory in the project: {name}")
        return path

    def task_scope(self, task: Path) -> Scope:
        return Scope.model_validate(tomllib.loads(self.read(task / CONFIG)))

    def description(self, folder: Path) -> str:
        knowledge = self.memory_path(folder, KNOWLEDGE)
        if knowledge.is_file() and not knowledge.is_symlink():
            for line in self.read(knowledge).splitlines():
                label, _, text = line.removeprefix("- ").partition(":")
                if label == "Description" and text.strip():
                    return " ".join(text.split())[:DESCRIPTION_LIMIT]
        return ""

    def task_label(self, task: Path, packages: list[str]) -> TaskLabel:
        label = TaskLabel.for_task(self.root, task, packages, self.description(task))
        if not packages and (task / CONFIG).is_file() and self.task_scope(task).kind == "ops":
            return TaskLabel("Ops", label.purpose)
        return label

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
        if not (previous / "result.json").is_file() or not (previous / SESSION).is_file():
            raise ValueError(f"Unknown or unfinished domain agent: {scope.follow_up}")
        if (previous / ".follow-up").exists():
            raise ValueError(f"Resume the pending follow-up to {scope.follow_up} first")
        saved = self.session(previous)
        if scope.packages is not None and scope.packages != [saved.package]:
            raise ValueError("A follow-up must use the original domain")
        return saved.package

    def folders(self) -> Iterator[tuple[Path, list[str]]]:
        excluded = {"node_modules", "__pycache__", "vendor", "build", "dist", *self.config.exclude_dirs}
        for directory, folders, files in os.walk(self.root):
            folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in excluded)
            folder = Path(directory)
            if folder.name == TASKS and folder == self.task_base(folder):
                folders[:] = [name for name in folders if name.casefold() != "archive"]
            yield folder, files

    def directory(self, caller: Path, *, paths: bool = True) -> dict[str, object]:
        domains: list[str] = []
        tasks: list[str] = []
        agents: list[str] = []
        allowed: dict[str, list[str]] = {}
        available = self.config.available()
        base = self.task_base(caller) or self.root / TASKS
        if pool := self.allowed_agents(base):
            allowed[TASKS] = [model for model in available if self.config.allowed(model, pool)]
        for folder, files in self.folders():
            if base := self.task_base(folder):
                if base == folder or GOAL not in files:
                    continue
                if paths:
                    tasks.append(self.task_name(folder))
                if folder.parent == caller and SESSION in files and "result.json" in files:
                    session = DomainSession.model_validate_json(self.read(folder / SESSION))
                    if self.can_resume(session) and ".follow-up" not in files:
                        agents.append(f"{folder.name}={session.package}")
            elif folder != self.root and (CONFIG in files or KNOWLEDGE in files or LEGACY_NAMES[KNOWLEDGE] in files):
                name = str(folder.relative_to(self.root))
                if paths:
                    domains.append(name)
                pool = self.allowed_agents(folder)
                if pool:
                    allowed[name] = [model for model in available if self.config.allowed(model, pool)]
        directory: dict[str, object] = {"follow-up": agents, "available": available}
        if paths:
            directory.update(domains=domains, tasks=tasks)
        if allowed:
            directory["allowed_models"] = allowed
        return directory

    def create_scope(self, folder: Path, scope: Scope, goal: str | None = None, *, requirements: str = "") -> None:
        for name in scope.packages or []:
            self.package(name)
        if goal is not None:
            if not goal.strip():
                raise ValueError("Task goal is empty")
            child = folder != self.top_task(folder)
            if not child and (folder.parent / "archive" / folder.name).exists():
                raise FileExistsError("An archived task already has this name")
            if child and not (folder.parent / GOAL).is_file():
                raise ValueError("Create the parent task first")
            if child and not isinstance(scope, Step):
                TaskLabel.validate_child(folder.name, scope.description)
            assignment = None
            if child or scope.model is not None or scope.effort is not None:
                assignment = self.validate_choice(folder, scope)
            if not child:
                folder.parent.mkdir(exist_ok=True)
            folder.mkdir()
            description = TaskDescription.initial("active" if isinstance(scope, Step) else "backlog",
                                                  requirements if requirements.strip() != goal.strip() else "")
            self.save(folder / DESCRIPTION, description)
            if assignment:
                self.save(folder / ASSIGNMENT, assignment.model_dump_json(exclude_none=True))
            self.save(folder / GOAL, goal.strip() + "\n")
        lines = [f"{key} = {json.dumps(value, ensure_ascii=False)}"
                 for key, value in scope.model_dump(include={"kind", "packages", "agents"}, exclude_none=True).items()]
        with (folder / CONFIG).open("x", encoding="utf-8") as output:
            output.writelines(line + "\n" for line in lines)
        self.create_memory(folder)
        if goal is not None and scope.description:
            self.save_memory(folder, knowledge=f"Description: {scope.description}")

    def save_memory(self, folder: Path, memory: str | None = None, knowledge: str | None = None) -> list[str]:
        changed: list[str] = []
        for name, text in ((KNOWLEDGE, knowledge), (MEMORY, memory)):
            if text is not None:
                path = self.memory_path(folder, name)
                self.save(path, text + "\n" if text else "")
                changed.append(path.name)
        return changed

    def append_memory(self, folder: Path, note: str) -> None:
        with (self.root / ".agentoon.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.create_memory(folder)
            path = self.memory_path(folder, MEMORY)
            existing = self.read(path)
            lines = existing.splitlines()
            for line in note.splitlines():
                if line.strip() and line not in lines:
                    lines.append(line)
            updated = "\n".join(lines)
            if updated != existing:
                self.save_memory(folder, memory=updated)

    def ancestry(self, folder: Path) -> list[Path]:
        return [parent for parent in reversed(folder.parents) if parent.is_relative_to(self.root)] + [folder]

    def read(self, path: Path) -> str:
        return self.checked(path.relative_to(self.root)).read_text(encoding="utf-8").strip()

    def allowed_agents(self, folder: Path) -> list[str] | None:
        for parent in reversed(self.ancestry(folder)[1:]):
            path = parent / CONFIG
            if path.is_file() and (agents := self.task_scope(parent).agents):
                return agents
        return None

    def assignment(self, task: Path, scope: Scope) -> Assignment | None:
        if (task / ASSIGNMENT).is_file():
            return Assignment.model_validate_json(self.read(task / ASSIGNMENT))
        if scope.model is not None and scope.effort is not None:
            return Assignment(model=scope.model, effort=scope.effort)
        return None

    def notes(self, folders: list[Path], names: tuple[str, ...], sources: list[Path] | None = None) -> str:
        blocks: list[str] = []
        for folder in folders:
            for name in names:
                path = self.memory_path(folder, name)
                if not path.is_file():
                    continue
                if sources is not None:
                    sources.append(path)
                if content := self.read(path):
                    blocks.append(f"[{path.relative_to(self.root)}]\n{content}")
        return "\n\n".join(blocks)

    def task_ownership(self, task: Path, local: Scope | None = None) -> tuple[Kind, list[str]]:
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
            if kind == "ops":
                packages = []
            if scope.packages is not None:
                packages = scope.packages
            if kind == "ops" and packages:
                raise ValueError("Ops workers take a goal without package ownership")
        owner = chain[0].parent
        if kind in {"domain", "code"} and not packages and owner != self.root:
            packages = [str(owner.relative_to(self.root))]
        return kind, packages

    def task_settings(self, task: Path, local: Scope) -> tuple[Kind, list[str], list[str] | None]:
        kind, packages = self.task_ownership(task, local)
        if kind in {"domain", "code"} and packages:
            agents = self.allowed_agents(self.package(packages[0]))
        else:
            base = self.root / TASKS if kind == "ops" else self.top_task(task).parent
            agents = local.agents or self.allowed_agents(base)
        return kind, packages, agents

    def validate_choice(self, task: Path, scope: Scope) -> Assignment:
        _, _, agents = self.task_settings(task, scope)
        route = self.config.select(Choice(model=scope.model, effort=scope.effort, agents=agents))
        return Assignment(model=f"{route.provider}:{route.name}", effort=route.effort)

    def context(self, task: Path) -> Context:
        task_dirs = self.task_chain(task)
        owner = task_dirs[0].parent
        local = self.task_scope(task) if (task / CONFIG).is_file() else Scope()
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
        sources = [Path(__file__).with_name("worker.md")]
        project_knowledge = self.notes([self.root], (KNOWLEDGE,), sources)
        role_guidance = ""
        scope_owner = owner
        if kind == "code":
            standards = self.root / "coding-standards.md"
            if standards.is_file():
                sources.append(standards)
                role_guidance = self.read(standards)
        if kind == "ops":
            from agentoon.ops import Operations

            scope_owner = self.checked(Path(".agentoon/ops"))
            role_guidance = Operations.guidance(sources)
        knowledge = ""
        recent = ""
        if kind in {"domain", "code"} and domains:
            scope_owner = domains[0]
            knowledge = self.notes(self.ancestry(domains[0])[1:], (KNOWLEDGE,), sources)
            if kind == "domain":
                recent = self.notes(domains, (MEMORY,), sources)
        elif kind == "task" and owner != self.root:
            knowledge = self.notes(self.ancestry(owner)[1:], (KNOWLEDGE,), sources)
        elif kind == "ops":
            knowledge = self.notes([scope_owner], (KNOWLEDGE, MEMORY), sources)
        shared_notes = "" if kind == "ops" else self.notes([task_dirs[0]], (KNOWLEDGE, MEMORY), sources)
        scopes = [task] if kind == "ops" else task_dirs[1:]
        task_notes = self.notes(scopes, (KNOWLEDGE, MEMORY))
        goal = self.read(task / GOAL)
        for folder in scopes:
            _, requirements = self.task_description(folder)
            if requirements and requirements != goal:
                task_notes += f"\n\n[{folder.relative_to(self.root)}/{DESCRIPTION}]\n{requirements}"
        if not goal:
            raise ValueError(f"Empty goal in {task}")
        owners = [scope_owner, *sorted(domains)] if kind == "task" else [scope_owner]
        cache_scope = (kind, *(f"owner:{path.relative_to(self.root)}" for path in owners),
                       *(f"file:{path}" for path in sources))
        return Context(kind, choice, packages, "\n\n".join(filter(None, (recent, shared_notes, task_notes))), goal,
                       knowledge=knowledge, project_knowledge=project_knowledge, role_guidance=role_guidance,
                       route=assignment.route if assignment else None, cache_scope=cache_scope)
