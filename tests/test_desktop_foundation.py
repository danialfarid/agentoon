from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir, ExitStack
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx import Response

from agentoon.cli import CommandLine
from agentoon.desktop import core
from agentoon.workspace import Workspace


if TYPE_CHECKING:
    from termdeck.models import SessionRecord
    from termdeck.server import TermdeckServer


SOURCE = Path(__file__).resolve().parents[1]
TRASH = Path("/Volumes/T1/data/trash")


class DesktopFoundationTests(unittest.TestCase):
    @unittest.skipUnless(TRASH.is_dir(), "desktop fixture scratch is unavailable")
    def test_disposable_runtime(self) -> None:
        with tempfile.TemporaryDirectory(prefix="desktop-fixture-", dir=TRASH) as directory:
            fixture = Path(directory)
            home = fixture / "home"
            home.mkdir()
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("TERMDECK_", "AGENTOON_", "PYTHON"))}
            env.update(HOME=str(home), PYTHONPATH=str(SOURCE), PYTHONDONTWRITEBYTECODE="1",
                       TERMDECK_HOME=str(fixture / "legacy"), TERMDECK_DATA_DIR=str(fixture / "legacy"),
                       TERMDECK_HOST="0.0.0.0", TERMDECK_PORT="8530", TERMDECK_LAN_PORT="53",
                       TERMDECK_ACCESS_TOKEN="discard-this", TERMDECK_READ_ONLY="true",
                       TERMDECK_SESSION_URL="http://127.0.0.1:invalid")
            completed = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "fixture", directory],
                env=env, cwd=fixture, text=True, capture_output=True, timeout=45, check=False)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertIn("desktop fixture passed", completed.stdout)
            self.assertFalse((fixture / "legacy").exists())

    def test_plugin_discovery(self) -> None:
        app = FastAPI()
        server = Mock()
        packages = [f"agentoon.desktop.{name}" for name in core.Desktop.PLUGINS]
        present = packages[1], packages[3]
        with patch.object(core, "find_spec", side_effect=lambda name: object() if name in present else None) as find:
            with patch.object(core, "import_module") as importer:
                core.install(app, server)
            self.assertEqual([call.args[0] for call in find.call_args_list], packages)
            self.assertEqual([call.args[0] for call in importer.call_args_list], [packages[1], packages[3]])
            self.assertEqual(importer.return_value.install.call_count, 2)
            importer.return_value.install.assert_called_with(app, server)

        for failure in (ModuleNotFoundError("internal dependency", name="inner_dependency"),
                        ModuleNotFoundError("broken existing plugin", name=packages[0]), RuntimeError("broken init")):
            with patch.object(core, "find_spec", return_value=object()):
                with patch.object(core, "import_module", side_effect=failure):
                    with self.assertRaises(type(failure)) as raised:
                        core.install(app, server)
                    self.assertIs(raised.exception, failure)
        with patch.object(core, "find_spec", return_value=object()):
            with patch.object(core, "import_module") as importer:
                importer.return_value.install.side_effect = ValueError("invalid plugin configuration")
                with self.assertRaisesRegex(ValueError, "invalid plugin"):
                    core.install(app, server)


class DesktopFixture:
    PORT: int = 18550

    @classmethod
    def run(cls, scratch: Path) -> None:
        assert "termdeck.config" not in sys.modules
        root = scratch / "alpha"
        other = scratch / "beta"
        empty = scratch / "uninitialized"
        deleted = scratch / "deleted"
        for directory in (root, other, empty, deleted):
            directory.mkdir()
        for directory in (root, other):
            Workspace.initialize(directory)
        cls.verify_root_arguments(scratch, root, empty)
        state = core.Desktop.state_path()
        assert state == Path.home() / ".agentoon-desktop"
        cls.verify_state_guard(state, scratch)
        with core.Desktop.claim_state(state):
            core.Desktop.configure(state, cls.PORT)
            with patch("termdeck.platform_paths.PlatformPaths.resolve_binary", return_value="/bin/true"):
                from termdeck.config import TermdeckConfig
                from termdeck.environment_check import EnvironmentCheck
                from termdeck.server import TermdeckServer
            config = TermdeckConfig
            assert (config.HOST, config.PORT, config.LAN_PORT, config.ACCESS_TOKEN, config.READ_ONLY) == (
                "127.0.0.1", cls.PORT, 8532, "", False)
            for name in ("DTACH_DIR", "PROJECTS_FILE", "SETTINGS_FILE", "STATE_BACKUP_DIR", "HISTORY_INDEX_FILE",
                         "NOTEBOOK_HISTORY_DATABASE", "DRAFT_HISTORY_DATABASE", "SCROLLBACK_DIR"):
                assert getattr(config, name).is_relative_to(state), name
            assert "TERMDECK_SESSION_URL" not in os.environ
            with cls.runtime_mocks() as stack:
                stack.enter_context(patch.object(EnvironmentCheck, "raise_if_required_missing"))
                stack.enter_context(patch.object(TermdeckServer, "run", autospec=True))
                stack.enter_context(patch.object(core.Desktop, "claim_state", return_value=ExitStack()))
                with chdir(root):
                    CommandLine.execute(CommandLine.parser().parse_args(["desktop", "--port", str(cls.PORT)]))
                CommandLine.execute(CommandLine.parser().parse_args(
                    ["desktop", "--root", str(root), "--port", str(cls.PORT)]))
                manager = TermdeckServer.run.call_args.args[0].manager
                assert manager.registry.list_projects() == [{"name": "alpha", "root": str(root)}]
                cls.verify_mcp()
                cls.verify_server(TermdeckServer(desktop_mode=True), root, other, empty, deleted)
                with patch("termdeck.server.StateBackupManager.recovery_status", return_value={"required": False}):
                    legacy = TermdeckServer()
                ProjectRoutesFixture.verify_legacy(legacy, scratch)
        try:
            core.Desktop.configure(state, cls.PORT + 1)
        except RuntimeError as error:
            assert "already configured" in str(error)
        else:
            raise AssertionError("changed an already initialized configuration")
        print("desktop fixture passed")

    @staticmethod
    def verify_root_arguments(scratch: Path, root: Path, empty: Path) -> None:
        parser = CommandLine.parser()
        defaults = parser.parse_args(["desktop"])
        assert defaults.root == scratch and defaults.port == 8550
        assert parser.parse_args(["--root", str(root), "desktop"]).root == root
        assert parser.parse_args(["desktop", "--root", str(root)]).root == root
        try:
            CommandLine.execute(parser.parse_args(["desktop", "--root", str(empty)]))
        except ValueError as error:
            assert "init" in str(error) and str(empty) in str(error)
        else:
            raise AssertionError("desktop accepted an uninitialized project")
        assert "termdeck.config" not in sys.modules
        assert not any(empty.iterdir())

    @staticmethod
    def verify_state_guard(state: Path, scratch: Path) -> None:
        with patch.dict(os.environ, {"TERMDECK_DATA_DIR": str(state)}):
            try:
                core.Desktop.state_path()
            except ValueError as error:
                assert "overlaps" in str(error)
            else:
                raise AssertionError("desktop accepted shared data")
        state.symlink_to(scratch, target_is_directory=True)
        try:
            core.Desktop.state_path()
        except ValueError as error:
            assert "symlink" in str(error)
        else:
            raise AssertionError("desktop accepted symlinked state")
        finally:
            state.unlink()
        with core.Desktop.claim_state(state):
            try:
                with core.Desktop.claim_state(state):
                    raise AssertionError("desktop state was double-locked")
            except RuntimeError as error:
                assert "Another Agentoon desktop" in str(error)
        with core.Desktop.claim_state(state):
            (state / "dtach").symlink_to(scratch, target_is_directory=True)
        try:
            with core.Desktop.claim_state(state):
                raise AssertionError("desktop accepted symlinked dtach")
        except ValueError as error:
            assert "linked runtime" in str(error)
        finally:
            (state / "dtach").unlink()

    @staticmethod
    def runtime_mocks() -> ExitStack:
        stack = ExitStack()
        for target in ("server.FileHistoryService", "server.WorkspaceFileHistoryService", "server.HistorySearchIndex",
                       "session_manager.FileHistoryService", "session_manager.ClaudeActivityWatcher"):
            stack.enter_context(patch(f"termdeck.{target}"))
        for target in ("server.UpdateInstallService.start", "server.UpdateCheckService.status",
                       "server.RemoteAccessManager.start", "server.LanAccessManager.start",
                       "session_manager.PtyProcess"):
            stack.enter_context(patch(f"termdeck.{target}", side_effect=AssertionError(target)))
        stack.enter_context(patch("termdeck.session_manager.ProcTreeSnapshot.capture", new_callable=AsyncMock))
        stack.enter_context(patch("termdeck.server.TranscriptService.start"))
        stack.enter_context(patch("termdeck.server.TranscriptService.stop"))
        return stack

    @classmethod
    def verify_mcp(cls) -> None:
        from agentoon.providers import TermDeck

        with patch("mcp.Client") as client:
            with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "fixture", "AGENTOON_TERMDECK": "/pretend/termdeck"}):
                TermDeck.client(cls.PORT)
                params = client.call_args.args[0]
                assert params.command == sys.executable
                assert params.args == ["-P", "-m", "termdeck", "--host", "127.0.0.1", "--port", str(cls.PORT), "mcp"]
                assert params.env["TERMDECK_SESSION_ID"] == "fixture"
                with patch.dict(os.environ, {"AGENTOON_DESKTOP_PORT": ""}):
                    TermDeck.client(8530)
                    params = client.call_args.args[0]
                    assert params.command == "/pretend/termdeck" and params.args == ["mcp"]
                    assert params.env["TERMDECK_PORT"] == "8530"

    @classmethod
    def verify_server(cls, server: TermdeckServer, root: Path, other: Path, empty: Path, deleted: Path) -> None:
        from termdeck.config import TermdeckConfig
        from termdeck.models import SessionRecord

        assert server.manager is not None
        registry = server.manager.registry
        for path in (root, other, empty, deleted):
            registry.add_project(path)
        server.desktop_project = "alpha"
        deleted.rmdir()
        assert core.workspace(server, "alpha").root == root
        assert core.workspace(server, "beta").termdeck_port == cls.PORT
        assert core.workspace(server, "beta").root == other
        for project, expected in (("", 400), ("alph", 404), ("deleted", 404), ("uninitialized", 409)):
            try:
                core.workspace(server, project)
            except HTTPException as error:
                assert error.status_code == expected, (project, error)
            else:
                raise AssertionError(f"resolved invalid project {project!r}")
        TermdeckConfig.SETTINGS_FILE.write_text('{"lan_access_enabled":true}', encoding="utf-8")
        stored = SessionRecord("saved", "saved", False, "", str(root), "none", None,
                               "2026-12-16T09:00:00", "", "alpha")
        prepared = SessionRecord("managed", "managed", False, "codex", str(other), "codex", None,
                                 "2026-12-16T09:00:00", "", "alpha")
        server.manager._store.save_all([stored])
        with ExitStack() as stack:
            stack.enter_context(patch.object(core.Desktop, "PLUGINS", ()))
            stack.enter_context(patch.object(server.manager, "_reconcile_session_socket"))
            spawn = stack.enter_context(patch.object(server.manager, "_spawn"))
            detach = stack.enter_context(patch.object(server.manager, "detach_for_shutdown", wraps=server.manager.detach_for_shutdown))
            close = stack.enter_context(patch.object(server.files, "close", wraps=server.files.close))
            client = stack.enter_context(TestClient(server.build_app(), base_url="http://127.0.0.1"))
            cls.verify_routes(client, root)
            ProjectRoutesFixture.verify_desktop(client, server, root.parent)
            assert server.manager.session_summary_by_id("saved")["dormant"]
            cls.verify_managed(client, server, prepared)
            spawn.assert_not_called()
        detach.assert_called_once()
        close.assert_called_once()
        server.history_index.stop.assert_called_once()
        assert server._state_backup_task.cancelled()
        assert server._service_log_task is None
        assert server.lan_access is None

    @staticmethod
    def verify_routes(client: TestClient, root: Path) -> None:
        assert client.get("/", follow_redirects=False).headers["location"] == "/p/alpha"
        assert client.get("/api/files/list", params={"root": str(root)}).status_code == 200
        for asset in ("/llms.txt", "/static/at_core.js", "/static/at_core.css", "/static/vendor/codicons/codicon.ttf",
                      "/static/vendor/monaco/vs/editor/editor.main.js",
                      "/static/vendor/material-icons/icons/file.svg",
                      "/filebrowser/static/file_browser_shared.js", "/filedeck/static/index.html"):
            assert client.get(asset).status_code == 200, asset
        for method, path, body in (
            ("GET", "/api/update/status", None), ("GET", "/api/update/install", None),
            ("POST", "/api/update/install", {}), ("GET", "/api/remote/status", None),
            ("POST", "/api/remote/pair", {}), ("POST", "/api/remote/disconnect", {}),
            ("GET", "/api/lan/status", None), ("PUT", "/api/lan/access", {"enabled": True}),
            ("POST", "/api/server/restart", {}), ("POST", "/api/sessions", {}),
            ("POST", "/api/projects/alpha/sessions", {"command": "echo hi"}),
            ("POST", "/api/sessions", {"model": "codex", "command": "echo hi"}),
            ("POST", "/api/sessions/task", {"command": "echo hi"}),
            ("POST", "/api/terminals/task", {"model": "shell", "prompt": "Hi"}),
            ("POST", "/api/sessions/batch", {"terminals": []}),
            ("POST", "/api/terminals/batch", {"terminals": []}),
            ("POST", "/api/sessions/saved/fork", {"title": "fork"}),
            ("POST", "/api/sessions/saved/restart", {}),
            ("POST", "/api/closed/saved/reopen", {}),
        ):
            response = client.request(method, path, json=body)
            assert response.status_code == 403, (path, response.status_code, response.text)
        for path in ("/api/imports/inspect", "/api/sessions/import", "/api/projects/import"):
            assert client.post(path, files={"file": ("archive.zip", b"not read")}).status_code == 403

    @staticmethod
    def verify_managed(client: TestClient, server: TermdeckServer, prepared: SessionRecord) -> None:
        from termdeck.models import PromptDelivery
        from termdeck.session_manager import ManagedSession

        assert server.manager is not None
        session = ManagedSession(prepared)
        server.manager._sessions[prepared.session_id] = session
        with patch.object(server, "_raise_if_model_dependency_missing"):
            with patch.object(server.manager, "create_session", return_value=session) as create:
                result = client.post("/api/projects/alpha/sessions", json={
                    "model": "codex", "cwd": prepared.cwd, "title": "managed"})
                assert result.status_code == 200 and result.json()["session_id"] == prepared.session_id, result.text
                create.assert_called_once()
                assert create.call_args.args[1:4] == (prepared.cwd, "managed", "alpha")
                with patch.object(server.manager, "ensure_session_running") as ensure:
                    with patch.object(server.manager, "submit_prompt", new_callable=AsyncMock,
                                      return_value=PromptDelivery(False, "confirmed")) as submit:
                        mcp_spawn = client.post("/api/projects/alpha/sessions", json={
                            "model": "codex", "cwd": prepared.cwd, "title": "managed", "prompt": "fixture only"})
                        assert mcp_spawn.status_code == 200 and mcp_spawn.json()["prompt_submitted"], mcp_spawn.text
                        assert mcp_spawn.json()["since"]
                    ensure.assert_called_once_with(prepared.session_id)
                    submit.assert_awaited_once_with(prepared.session_id, "fixture only", True)
        with patch.object(server.manager, "synchronize_agent_api_instructions") as synchronize:
            with patch.object(server.manager.agent_instructions, "synchronize_global_instruction_files") as global_sync:
                assert client.put("/api/settings/agent_api_instructions_enabled", json={"value": False}).status_code == 200
                from termdeck import agents

                assert server.manager._agent_launch_command(agents.agent_cli("codex"), "codex") == "codex"
            global_sync.assert_not_called()
        synchronize.assert_not_called()


class ProjectRoutesFixture:
    ROUTE_PREFIXES: tuple[str, ...] = ("p", "f", "g")
    ROUTE_SUFFIXES: tuple[str, ...] = ("", "/root/src/example.py")

    @classmethod
    def verify_desktop(cls, client: TestClient, server: TermdeckServer, scratch: Path) -> None:
        assert server.manager is not None
        malformed = scratch / "malformed"
        malformed.mkdir()
        (malformed / "agentoon.toml").write_text("[unfinished", encoding="utf-8")
        wrong_schema = scratch / "wrong-schema"
        wrong_schema.mkdir()
        (wrong_schema / "agentoon.toml").write_text("parallelism = 1", encoding="utf-8")
        server.manager.registry.add_project(malformed)

        for prefix in cls.ROUTE_PREFIXES:
            for suffix in cls.ROUTE_SUFFIXES:
                for slug in ("alpha", "beta"):
                    response = client.get(f"/{prefix}/{slug}{suffix}", follow_redirects=False)
                    assert response.status_code == 200 and "data-agentoon-desktop>" in response.text, response.text
                    assert "location" not in response.headers
                for slug, status, hint in (
                    ("deleted", 404, "Project directory is missing"),
                    ("Missing", 404, "Unknown project slug: Missing"),
                    ("Alpha", 404, "Unknown project slug: Alpha"),
                    ("uninitialized", 409, "init"),
                    ("malformed", 409, "valid Agentoon settings"),
                ):
                    response = client.get(f"/{prefix}/{slug}{suffix}", follow_redirects=False)
                    assert response.status_code == status and hint in response.json()["detail"], response.text
        cls.verify_registration(client, server, scratch, wrong_schema)

    @classmethod
    def verify_registration(cls, client: TestClient, server: TermdeckServer, scratch: Path, wrong_schema: Path) -> None:
        assert server.manager is not None
        missing_config = scratch / "not-yet-initialized"
        missing_config.mkdir()
        registry = server.manager.registry
        before = client.get("/api/projects").json()
        with patch.object(registry, "add_project", wraps=registry.add_project) as add_project:
            for path, expected_status, expected_detail in (
                (missing_config, 400, "init"),
                (wrong_schema, 409, "valid Agentoon settings"),
                (scratch / "no-directory", 400, "Project directory is missing"),
            ):
                direct = client.post("/api/projects", json={"root": str(path)})
                picked = cls.pick(client, str(path))
                for response in (direct, picked):
                    assert response.status_code == expected_status, response.text
                    detail = response.json()["detail"]
                    assert expected_detail in detail and str(path) in detail, detail
            assert cls.pick(client, None).json() == {"cancelled": True}
            add_project.assert_not_called()
            assert not any(missing_config.iterdir())
            assert client.get("/api/projects").json() == before

            direct_root = scratch / "direct-project"
            picker_root = scratch / "chosen-project"
            for root in (direct_root, picker_root):
                root.mkdir()
                Workspace.initialize(root)
            alias = scratch / "project-alias"
            alias.symlink_to(direct_root, target_is_directory=True)
            direct = client.post("/api/projects", json={"root": str(alias), "name": "Direct label"})
            picked = cls.pick(client, str(picker_root))
            assert direct.status_code == 200, direct.text
            assert direct.json() == {"name": "direct-label", "root": str(direct_root)}
            assert picked.status_code == 200, picked.text
            assert picked.json() == {"cancelled": False, "project": {"name": "chosen-project", "root": str(picker_root)}}
            assert add_project.call_args_list[0].args == (direct_root, "Direct label")
            assert add_project.call_args_list[1].args == (picker_root, "")

    @staticmethod
    def pick(client: TestClient, folder: str | None) -> Response:
        result = subprocess.CompletedProcess(
            args=[], returncode=1 if folder is None else 0,
            stdout="" if folder is None else folder + "\n", stderr="User canceled. (-128)" if folder is None else "",
        )
        with patch("termdeck.server.PlatformPaths.IS_MACOS", True):
            with patch("termdeck.server.subprocess.run", return_value=result) as picker:
                response = client.post("/api/projects/pick-folder")
        assert picker.call_args.args[0][0] == "/usr/bin/osascript"
        return response

    @classmethod
    def verify_legacy(cls, server: TermdeckServer, scratch: Path) -> None:
        assert server.manager is not None
        with ExitStack() as stack:
            stack.enter_context(patch.object(server.remote_access, "start", new_callable=AsyncMock))
            stack.enter_context(patch.object(server.remote_access, "stop", new_callable=AsyncMock))
            stack.enter_context(patch.object(server.service_log, "trim_if_oversized"))
            stack.enter_context(patch.object(server.settings_store, "load", return_value={}))
            stack.enter_context(patch.object(server.manager, "_reconcile_session_socket"))
            client = stack.enter_context(TestClient(server.build_app(), base_url="http://127.0.0.1"))
            assert client.get("/", follow_redirects=False).status_code == 200
            for prefix in cls.ROUTE_PREFIXES:
                for suffix in cls.ROUTE_SUFFIXES:
                    registered = client.get(f"/{prefix}/uninitialized{suffix}", follow_redirects=False)
                    assert registered.status_code == 200 and "data-agentoon-desktop>" not in registered.text
                    unknown = client.get(f"/{prefix}/unknown{suffix}", follow_redirects=False)
                    assert unknown.status_code == 302 and unknown.headers["location"] == "/"
            plain = scratch / "legacy-project"
            plain.mkdir()
            direct = client.post("/api/projects", json={"root": str(plain)})
            assert direct.status_code == 200 and direct.json()["root"] == str(plain)
            picked = cls.pick(client, str(plain))
            assert picked.status_code == 200 and picked.json()["project"] == direct.json()
            assert cls.pick(client, None).json() == {"cancelled": True}
            assert not any(plain.iterdir())


if __name__ == "__main__":
    if sys.argv[1:2] == ["fixture"]:
        DesktopFixture.run(Path(sys.argv[2]))
    else:
        unittest.main()
