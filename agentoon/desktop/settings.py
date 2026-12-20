from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import ConfigDict, Field, ValidationError

from agentoon.config import CONFIG, Config, Schema
from agentoon.desktop import core
from agentoon.instructions import Instructions
from agentoon.task_description import DESCRIPTION, TICKET
from agentoon.workspace import GOAL, KNOWLEDGE, LEGACY_NAMES, MEMORY, REQUESTS, TASKS, Workspace

if TYPE_CHECKING:
    from termdeck.server import TermdeckServer


class Preferences(Schema):
    version: int = Field(ge=1, le=1)
    text_size: int = Field(ge=13, le=22)


class Selection(Schema):
    model_config = ConfigDict(str_strip_whitespace=False)
    root: str
    location: Literal["project", "home", "custom"]
    directory: str


class SettingsStore:
    """Only private per-root selections can redirect writes. Exported preferences have no paths."""

    limit: ClassVar[int] = 8192
    marker: ClassVar[str] = ".agentoon-owner"

    def __init__(self, root: Path) -> None:
        self.root: Path = root.resolve(strict=True)
        self.local: Path = self.root / ".agentoon"
        self.identity: str = hashlib.sha256(os.fsencode(self.root)).hexdigest()
        self.home: Path = Path.home().resolve()
        self.state: Path = self.home / core.Desktop.STATE_DIRECTORY / "settings-locations"
        self.selection: Path = self.state / (self.identity + ".json")

    @staticmethod
    def directory(path: Path, *, missing: bool = False) -> Path:
        if not path.is_absolute() or ".." in path.parts or path.resolve() != path or path.is_symlink():
            raise ValueError(f"Expected a direct, absolute directory without links: {path}")
        if not path.is_dir() and (not missing or path.exists()):
            raise ValueError(f"Not a directory: {path}")
        return path

    @staticmethod
    def file(path: Path) -> bool:
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise ValueError(f"Expected a regular, unlinked file: {path}")
        return path.exists()

    @classmethod
    def read(cls, path: Path) -> str:
        if not cls.file(path):
            raise ValueError(f"Missing settings file: {path}")
        if path.stat().st_size > cls.limit:
            raise ValueError(f"Settings file too large: {path}")
        return path.read_text(encoding="utf-8")

    @staticmethod
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return fields

    @classmethod
    def parse(cls, text: str) -> Preferences:
        if len(text.encode()) > cls.limit:
            raise ValueError("Settings file too large")
        try:
            return Preferences.model_validate(json.loads(text, object_pairs_hook=cls.unique))
        except (ValueError, RecursionError) as error:
            raise ValueError("Expected only version: 1 and text_size: 13–22 (integers) in settings.json") from error

    def trusted_state(self) -> None:
        for path in (self.state.parent, self.state):
            self.directory(path, missing=True)
            if path.exists() and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022):
                raise ValueError(f"Unsafe desktop state permissions: {path}")

    def current(self) -> Selection:
        self.trusted_state()
        if not self.file(self.selection):
            return self.project_selection()
        info = self.selection.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("Unsafe settings selection permissions")
        selected = Selection.model_validate_json(self.read(self.selection))
        if selected.root != str(self.root):
            raise ValueError("Settings selection belongs to another project")
        path = Path(selected.directory)
        if not path.is_absolute() or ".." in path.parts or (path == self.local) != (selected.location == "project"):
            raise ValueError("Invalid settings selection")
        return selected

    def project_selection(self) -> Selection:
        return Selection(root=str(self.root), location="project", directory=str(self.local))

    def recovery_revision(self, selected: Selection) -> str:
        info = self.selection.stat()
        identity = [selected.model_dump(), info.st_dev, info.st_ino, info.st_ctime_ns]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def recover(self, revision: str) -> dict[str, object]:
        if self.snapshot(allow_recovery=True).get("recovery_revision") != revision:
            raise ValueError("Storage changed or is available again. Reopen settings to review it.")
        target = self.project_selection()
        result = self.snapshot(target)
        selected = self.current()
        if selected.location == "project" or self.recovery_revision(selected) != revision:
            raise ValueError("Storage changed. Reopen settings to review it.")
        Workspace.save(self.selection, target.model_dump_json())
        return result

    def target(self, selected: Selection, *, claim: bool = False) -> Path:
        local = selected.location == "project"
        path = self.directory(Path(selected.directory), missing=local or claim)
        if local != (path == self.local) or path.is_relative_to(self.state.parent):
            raise ValueError("Choose a separate settings directory")
        self.file(path / "status.md")
        if not local:
            owner = path / self.marker
            if self.file(owner):
                if self.read(owner) != self.identity:
                    raise ValueError("Settings directory belongs to another project")
            elif not claim or self.file(path / "settings.json") or (path / "status.md").exists():
                raise ValueError("Choose a dedicated folder without existing settings or status files")
            else:
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                with owner.open("x", encoding="utf-8") as marker:
                    marker.write(self.identity)
        return path

    def snapshot(self, selected: Selection | None = None, *, allow_recovery: bool = False) -> dict[str, object]:
        selected = selected or self.current()
        try:
            path = self.target(selected) / "settings.json"
        except (OSError, ValueError):
            if not allow_recovery or selected.location == "project":
                raise
            return {"location": selected.location, "directory": selected.directory,
                    "recovery_revision": self.recovery_revision(selected)}
        raw = self.read(path) if self.file(path) else None
        settings = self.parse(raw) if raw is not None else Preferences(version=1, text_size=15)
        revision = hashlib.sha256(json.dumps([selected.model_dump(), raw]).encode()).hexdigest()
        return {"location": selected.location, "directory": selected.directory, "revision": revision,
                "settings": settings.model_dump()}

    def require_revision(self, revision: str) -> Selection:
        selected = self.current()
        if self.snapshot(selected)["revision"] != revision:
            raise ValueError("Settings changed. Reopen settings and review the current values.")
        return selected

    def save(self, revision: str, settings: Preferences) -> dict[str, object]:
        folder = self.target(self.require_revision(revision))
        folder.mkdir(mode=0o700, exist_ok=True)
        Workspace.save(folder / "settings.json", settings.model_dump_json(indent=2) + "\n")
        return self.snapshot()

    def switch(self, revision: str, location: str, custom: Path | None) -> dict[str, object]:
        self.require_revision(revision)
        path = self.local
        if location == "home":
            path = self.home / ".agentoon/projects" / self.root.name
            self.directory(path, missing=True)
            if self.file(path / self.marker) and self.read(path / self.marker) != self.identity:
                path = path.with_name(f"{path.name}-{self.identity[:12]}")
        elif location == "custom":
            if not custom or custom == self.root or custom.name == ".agentoon":
                raise ValueError("Choose a dedicated custom folder")
            path = self.directory(custom)
        target = Selection(root=str(self.root), location=location, directory=str(path))
        self.target(target, claim=True)
        result = self.snapshot(target)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.trusted_state()
        Workspace.save(self.selection, target.model_dump_json())
        return result


def project_settings_dir(root: Path) -> Path:
    store = SettingsStore(root)
    return store.target(store.current())


class FolderPicker:
    """One-use native choices bind a project and operation to a particular directory."""

    excluded: ClassVar[frozenset[str]] = frozenset({
        TASKS, "archive", "node_modules", "__pycache__", "vendor", "build", "dist", CONFIG, KNOWLEDGE, MEMORY,
        *LEGACY_NAMES.values(), GOAL, TICKET, DESCRIPTION, "coding-standards.md",
    })

    def __init__(self, server: TermdeckServer) -> None:
        self.server: TermdeckServer = server
        self.pending: dict[tuple[Path, str], tuple[str, Path, int, int]] = {}

    @staticmethod
    def leaf(name: str) -> str:
        if (not name or name != name.strip() or not name.isprintable() or name.startswith((".", "@"))
                or any(char in name for char in "/\\:") or len(name.encode()) > 255):
            raise ValueError("Use one visible folder name without path separators")
        return name

    @classmethod
    def allowed(cls, workspace: Workspace, name: str) -> bool:
        try:
            cls.leaf(name)
        except ValueError:
            return False
        return name.casefold() not in cls.excluded and all(
            name.casefold() != excluded.casefold() for excluded in workspace.config.exclude_dirs)

    @classmethod
    def parent(cls, workspace: Workspace, path: str) -> Path:
        if path and not all(cls.allowed(workspace, name) for name in path.split("/")):
            raise ValueError("Choose a visible project folder outside tasks and excluded directories")
        return SettingsStore.directory(workspace.checked(Path(path)))

    @classmethod
    def browse(cls, workspace: Workspace, path: str) -> dict[str, object]:
        folder = cls.parent(workspace, path)
        names = sorted(item.name for item in folder.iterdir()
                       if cls.allowed(workspace, item.name) and not item.is_symlink() and item.is_dir())
        return {"folders": names}

    @staticmethod
    def preflight(folder: Path) -> None:
        SettingsStore.file(folder / CONFIG)
        for name in (KNOWLEDGE, MEMORY):
            SettingsStore.file(Workspace.memory_path(folder, name))
        SettingsStore.directory(folder / TASKS, missing=True)
        SettingsStore.directory(folder / REQUESTS, missing=True)

    @classmethod
    def domain(cls, workspace: Workspace, path: str, leaf: str | None) -> dict[str, str]:
        folder = cls.parent(workspace, path)
        if leaf is not None:
            if not cls.allowed(workspace, leaf):
                raise ValueError("Choose a visible, non-reserved domain name")
            folder = workspace.checked(folder.relative_to(workspace.root) / leaf)
            folder.mkdir()
        if folder == workspace.root:
            raise ValueError("Choose a folder below the project root")
        cls.preflight(folder)
        if (folder / CONFIG).exists():
            workspace.task_scope(folder)
        workspace.create_memory(folder)
        return {"domain": str(folder.relative_to(workspace.root))}

    async def choose(self, workspace: Workspace, kind: str) -> dict[str, object]:
        prompts = {"project": "Choose an existing Agentoon project or folder to initialize",
                   "parent": "Choose a parent for the new Agentoon project",
                   "custom": "Choose a dedicated Agentoon settings folder"}
        choice = await self.server._choose_folder(prompts[kind])
        if not choice:
            return {"cancelled": True}
        path = SettingsStore.directory(Path(choice))
        configured = kind == "project" and SettingsStore.file(Config.path(path))
        if configured:
            Workspace(path, termdeck_port=workspace.termdeck_port)
        token = secrets.token_hex(16)
        stat = path.stat()
        self.pending[workspace.root, kind] = token, path, stat.st_dev, stat.st_ino
        return {"cancelled": False, "token": token, "directory": str(path), "configured": configured}

    def take(self, root: Path, kind: str, token: str) -> Path:
        choice = self.pending.get((root, kind))
        if not choice or token != choice[0]:
            raise ValueError("Choose the folder again")
        _, path, device, inode = self.pending.pop((root, kind))
        stat = SettingsStore.directory(path).stat()
        if (stat.st_dev, stat.st_ino) != (device, inode):
            raise ValueError("Folder changed. Choose it again.")
        return path

    def project(self, workspace: Workspace, token: str, leaf: str | None, initialize: bool) -> dict[str, str]:
        path = self.take(workspace.root, "project" if leaf is None else "parent", token)
        if leaf is not None:
            if not initialize:
                raise ValueError("Confirm initialization before creating a project")
            path = path / self.leaf(leaf)
            path.mkdir()
        if path == path.parent:
            raise ValueError("Choose a project folder, not the filesystem root")
        self.preflight(path)
        SettingsStore.directory(path / ".agentoon", missing=True)
        SettingsStore.file(path / "coding-standards.md")
        if not Config.path(path).exists():
            if not initialize:
                raise ValueError("Confirm initialization before adding this project")
            Workspace.initialize(path, portable=True)
        from agentoon.compaction import Compaction

        project = Workspace(path, termdeck_port=workspace.termdeck_port)
        registration = self.server.manager.registry.add_project(path)
        Compaction(project).start_scan()
        return registration


class Fields(Schema):
    model_config = ConfigDict(str_strip_whitespace=False)


class Save(Fields):
    revision: str
    settings: Preferences


class Switch(Fields):
    revision: str
    location: Literal["project", "home", "custom"]
    token: str = ""


class Recover(Fields):
    recovery_revision: str


class Review(Fields):
    source: str


class Choose(Fields):
    kind: Literal["project", "parent", "custom"]


class Project(Fields):
    token: str
    leaf: str | None = None
    initialize: bool = False


class Domain(Fields):
    path: str
    leaf: str | None = None


class EditPrompt(Fields):
    section: str
    revision: str
    content: str | None


class SettingsRoutes:
    def __init__(self, server: TermdeckServer) -> None:
        self.server: TermdeckServer = server
        self.picker: FolderPicker = FolderPicker(server)

    @staticmethod
    async def body(request: Request) -> dict[str, object]:
        if request.headers.get("content-type", "").split(";")[0].lower() != "application/json":
            raise HTTPException(415, "Expected application/json")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 2 * SettingsStore.limit:
                raise HTTPException(413, "Settings request too large")
            raw.extend(chunk)
        try:
            fields = json.loads(raw, object_pairs_hook=SettingsStore.unique)
        except (ValueError, RecursionError) as error:
            raise HTTPException(400, "Invalid JSON or duplicate keys") from error
        if not isinstance(fields, dict):
            raise HTTPException(400, "Expected a JSON object")
        return fields

    async def handle(self, request: Request) -> dict[str, object]:
        projects = request.query_params.getlist("project")
        if len(projects) != 1:
            raise HTTPException(400, "Choose one registered project")
        workspace = core.workspace(self.server, projects[0])
        store = SettingsStore(workspace.root)
        action = request.url.path.rsplit("/", 1)[-1]
        try:
            SettingsStore.file(Config.path(workspace.root))
            if request.method == "GET":
                if action == "folders":
                    return self.picker.browse(workspace, request.query_params.get("path", ""))
                if action == "prompts":
                    section = request.query_params.get("section", "coordinate")
                    return {**Instructions.snapshot(workspace.root, section), "sections": Instructions.sections()}
                return store.snapshot(allow_recovery=True)
            fields = await self.body(request)
            match action:
                case "prompts":
                    edit = EditPrompt.model_validate(fields)
                    return Instructions.save(workspace.root, edit.section, edit.revision, edit.content)
                case "settings":
                    save = Save.model_validate(fields)
                    return store.save(save.revision, save.settings)
                case "switch":
                    switch = Switch.model_validate(fields)
                    custom = self.picker.take(workspace.root, "custom", switch.token) if switch.location == "custom" else None
                    return store.switch(switch.revision, switch.location, custom)
                case "recover":
                    return store.recover(Recover.model_validate(fields).recovery_revision)
                case "review":
                    return SettingsStore.parse(Review.model_validate(fields).source).model_dump()
                case "choose":
                    return await self.picker.choose(workspace, Choose.model_validate(fields).kind)
                case "project":
                    project = Project.model_validate(fields)
                    return self.picker.project(workspace, project.token, project.leaf, project.initialize)
                case "domain":
                    domain = Domain.model_validate(fields)
                    return self.picker.domain(workspace, domain.path, domain.leaf)
            raise HTTPException(404, "Unknown settings action")
        except ValidationError as error:
            raise HTTPException(422, "Invalid settings fields or Agentoon configuration") from error
        except (OSError, ValueError) as error:
            raise HTTPException(409, str(error)) from error


def install(app: FastAPI, server: TermdeckServer) -> None:
    routes = SettingsRoutes(server)
    prefix = "/api/at/settings"
    app.add_api_route(prefix, routes.handle, methods=["GET", "PUT"])
    app.add_api_route(prefix + "/folders", routes.handle, methods=["GET"])
    app.add_api_route(prefix + "/prompts", routes.handle, methods=["GET", "POST"])
    for action in ("choose", "project", "domain", "review", "switch", "recover"):
        app.add_api_route(f"{prefix}/{action}", routes.handle, methods=["POST"])
