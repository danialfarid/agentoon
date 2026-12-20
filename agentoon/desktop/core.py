from __future__ import annotations

import fcntl
import os
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager, ExitStack
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from fastapi import FastAPI, HTTPException

from agentoon.compaction import Compaction
from agentoon.config import CONFIG, Config
from agentoon.workspace import Workspace

if TYPE_CHECKING:
    from termdeck.server import TermdeckServer


class Desktop:
    """Foreground launcher and exact native-project resolver for desktop plugins."""

    HOST: str = "127.0.0.1"
    STATE_DIRECTORY: str = ".agentoon-desktop"
    PLUGINS: tuple[str, ...] = ("tickets", "sessions", "usage", "settings", "questions")
    _configured_state: Path | None = None
    ISOLATED_ENV: tuple[str, ...] = (
        "TERMDECK_LAN_PORT", "TERMDECK_ACCESS_TOKEN", "TERMDECK_READ_ONLY", "TERMDECK_ALLOWED_HOSTS",
        "TERMDECK_REMOTE_URL",
        "TERMDECK_REMOTE_PUBLIC_URL", "TERMDECK_DEFAULT_CWD", "TERMDECK_FILE_ROOT",
        "TERMDECK_SESSION_ID", "TERMDECK_SESSION_NAME", "TERMDECK_PROJECT", "TERMDECK_CWD", "TERMDECK_SESSION_URL",
    )

    @classmethod
    def serve(cls, root: Path, port: int, *, with_dreamer: bool = False) -> None:
        root = root.expanduser().resolve()
        cls.require_project(root)
        state = cls.state_path()
        with cls.claim_state(state):
            cls.configure(state, port)
            from termdeck.environment_check import EnvironmentCheck
            from termdeck.server import TermdeckServer

            project = Workspace(root, termdeck_port=port)
            EnvironmentCheck.raise_if_required_missing()
            server = TermdeckServer(desktop_mode=True)
            if server.manager is None:
                raise RuntimeError(f"Desktop state needs recovery: {state}. Restore an isolated backup with the server stopped.")
            server.desktop_project = server.manager.registry.add_project(root)["name"]
            if with_dreamer and project.config.dream:
                from agentoon.desktop.dream_schedule import DreamSchedule

                server.desktop_dreamer = DreamSchedule(root)
            project_path = quote(server.desktop_project, safe="")
            print(f"Agentoon desktop: http://{cls.HOST}:{port}/p/{project_path}", flush=True)
            Compaction(project).start_scan()
            server.run()

    @classmethod
    def state_path(cls) -> Path:
        state = Path.home().resolve() / cls.STATE_DIRECTORY
        inherited = os.environ.get("TERMDECK_DATA_DIR")
        legacy = [Path.home() / ".termdeck"]
        if inherited and not (cls._configured_state == state and Path(inherited) == state):
            legacy.append(Path(inherited).expanduser())
        for directory in legacy:
            resolved = directory.resolve()
            if state.is_relative_to(resolved) or resolved.is_relative_to(state):
                raise ValueError(f"Desktop state overlaps TermDeck state: {resolved}")
        if state.is_symlink():
            raise ValueError(f"Desktop state cannot be a symlink: {state}")
        return state

    @staticmethod
    @contextmanager
    def claim_state(state: Path) -> Iterator[None]:
        state.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        with ExitStack() as cleanup:
            cleanup.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError(f"Desktop state must be owned by you and not group/world writable: {state}")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError(f"Another Agentoon desktop is using {state}") from error
            Desktop.check_state_links(state)
            yield

    @staticmethod
    def check_state_links(state: Path) -> None:
        for directory, directories, files in os.walk(state):
            base = Path(directory)
            for name in (*directories, *files):
                entry = base / name
                if entry.is_symlink() or (entry.is_file() and entry.stat().st_nlink != 1):
                    raise ValueError(f"Desktop state cannot reuse linked runtime files: {entry}")
            if base == state and "worktrees" in directories:
                directories.remove("worktrees")

    @classmethod
    def configure(cls, state: Path, port: int) -> None:
        if not 1 <= port <= 65535:
            raise ValueError("Desktop port must be from 1 to 65535")
        loaded = sys.modules.get("termdeck.config")
        if loaded is not None:
            config = loaded.TermdeckConfig
            if (config.DATA_DIR, config.HOST, config.PORT, config.ACCESS_TOKEN, config.READ_ONLY,
                cls._configured_state) != (state, cls.HOST, port, "", False, state):
                raise RuntimeError("TermDeck was already configured differently; start desktop in a fresh process")
        for key in cls.ISOLATED_ENV:
            os.environ.pop(key, None)
        os.environ.update(TERMDECK_HOST=cls.HOST, TERMDECK_PORT=str(port), TERMDECK_DATA_DIR=str(state),
                          AGENTOON_DESKTOP_PORT=str(port))
        executables = Path(sys.executable).parent
        if (executables / "agentoon").is_file():
            paths = os.get_exec_path()
            os.environ["PATH"] = os.pathsep.join([str(executables), *(path for path in paths if path != str(executables))])
        cls._configured_state = state

    @staticmethod
    def require_project(root: Path) -> None:
        if not root.is_dir():
            raise FileNotFoundError(f"Project directory is missing: {root}")
        if not Config.path(root).is_file():
            raise ValueError(f"No .oo/settings.toml or {CONFIG} in {root}. Run `agentoon --root {shlex.quote(str(root))} init` first.")

    @classmethod
    def project_root(cls, server: TermdeckServer, project: str) -> Path:
        if not project:
            raise HTTPException(400, "Choose a registered Agentoon project.")
        registered = server.manager.registry.root_for(project) if server.manager is not None else None
        if registered is None:
            raise HTTPException(404, f"Unknown project slug: {project}")
        root = Path(registered)
        if not root.is_absolute():
            raise HTTPException(409, f"Project {project} has no absolute registered root; register it again.")
        try:
            resolved = root.resolve()
            if resolved != root:
                raise ValueError(f"Registered project root now resolves elsewhere: {root}. Register the new root explicitly.")
            cls.require_project(root)
        except FileNotFoundError as error:
            raise HTTPException(404, str(error)) from error
        except (ValueError, RuntimeError, OSError) as error:
            raise HTTPException(409, str(error)) from error
        return root

    @classmethod
    def workspace(cls, server: TermdeckServer, project: str) -> Workspace:
        from termdeck.config import TermdeckConfig

        root = cls.project_root(server, project)
        try:
            return Workspace(root, termdeck_port=TermdeckConfig.PORT)
        except (ValueError, OSError) as error:
            raise HTTPException(409, f"Cannot read Agentoon configuration in {root}: {error}") from error

    @classmethod
    def install(cls, app: FastAPI, server: TermdeckServer) -> None:
        from agentoon.desktop.catalog import DesktopCatalog
        from termdeck.config import TermdeckConfig

        server.desktop_catalog = DesktopCatalog(server, TermdeckConfig.PORT)
        for name in cls.PLUGINS:
            qualified = f"{__package__}.{name}"
            if find_spec(qualified) is not None:
                import_module(qualified).install(app, server)


workspace = Desktop.workspace
install = Desktop.install
