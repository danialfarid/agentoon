import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentoon.config import CONFIG, SETTINGS
from agentoon.desktop.settings import install, project_settings_dir
from agentoon.workspace import Workspace


class DesktopSettingsTest(unittest.TestCase):
    base: ClassVar[str] = "/api/at/settings"
    trash: ClassVar[Path] = Path("/Volumes/T1/data/trash")

    def setUp(self) -> None:
        if not self.trash.is_dir():
            self.skipTest("Requires fixture scratch")
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=self.trash, prefix="at-settings-"))
        self.home: Path = Path(folder).resolve()
        self.enterContext(patch.dict(os.environ, HOME=folder))
        self.one: Path = self.home / "one/sample"
        self.two: Path = self.home / "two/sample"
        for path in (self.one, self.two):
            path.mkdir(parents=True)
            Workspace.initialize(path)
        self.registry: Mock = Mock()
        self.registry.root_for.side_effect = {"one": self.one, "two": self.two}.get
        self.registry.add_project.return_value = {"name": "sample-3"}
        self.chooser: AsyncMock = AsyncMock(return_value=None)
        app = FastAPI()
        install(app, SimpleNamespace(manager=SimpleNamespace(registry=self.registry), _choose_folder=self.chooser))
        self.client: TestClient = self.enterContext(TestClient(app))

    def call(self, action: str = "", *, project: str = "one", code: int = 200, **fields: object) -> dict[str, object]:
        url = self.base + ("/" + action if action else "")
        method = "POST" if action else "PUT" if fields else "GET"
        result = self.client.request(method, url, params={"project": project}, json=fields if fields else None)
        self.assertEqual(result.status_code, code, result.text)
        return result.json()

    def choose(self, path: Path, kind: str = "project") -> str:
        self.chooser.return_value = str(path)
        return self.call("choose", kind=kind)["token"]

    def test_settings_import_save_revision_and_invalid_fields(self) -> None:
        self.call(project="absent", code=404)
        self.assertEqual(self.client.get(self.base + "?project=one&project=two").status_code, 400)
        local = self.one / ".agentoon"
        self.assertEqual(project_settings_dir(self.one), local)
        state = self.call()
        self.assertEqual(state["settings"], {"version": 1, "text_size": 15})
        for source in ('{"version":1,"text_size":22,"directory":"/tmp"}', '{"version":1,"text_size":15,"text_size":16}',
                       '{"version":true,"text_size":14}', '{"version":2,"text_size":14}', '[]', '{}', '1', 'NaN',
                       '{"version":1,"text_size":"14"}', '{"version":1,"text_size":23}', '{"version":1,"text_size":12}'):
            self.call("review", source=source, code=409)
        settings = self.call("review", source='{"version":1,"text_size":19}')
        self.call(settings={**settings, "location": "home"}, revision=state["revision"], code=422)
        self.assertFalse(local.exists())
        self.assertFalse((self.home / ".agentoon-desktop").exists())
        saved = self.call(settings=settings, revision=state["revision"])
        self.assertEqual(settings, self.call("review", source=json.dumps(saved["settings"])))
        self.assertEqual(saved, self.call())
        self.call(settings=state["settings"], revision=state["revision"], code=409)
        self.assertEqual(json.loads((local / "settings.json").read_text()), settings)

    def test_external_switch_round_trip_and_same_basename(self) -> None:
        initial = self.call()
        local = self.call(revision=initial["revision"], settings={"version": 1, "text_size": 17})
        first = self.call("switch", location="home", revision=local["revision"])
        second = self.call("switch", location="home", revision=self.call(project="two")["revision"], project="two")
        self.assertEqual(first["settings"], initial["settings"])
        self.assertNotEqual(first["directory"], second["directory"])
        path = self.home / ".agentoon/projects/sample"
        self.assertEqual(project_settings_dir(self.one), path)
        self.assertFalse((path / "settings.json").exists())
        (path / "status.md").write_text("keep")
        saved = self.call(settings={"version": 1, "text_size": 21}, revision=first["revision"])
        custom = self.home / "custom"
        custom.mkdir()
        target = self.call("switch", location="custom", token=self.choose(custom, "custom"), revision=saved["revision"])
        self.assertEqual(project_settings_dir(self.one), custom)
        self.chooser.return_value = str(custom)
        token = self.call("choose", kind="custom", project="two")["token"]
        self.call("switch", project="two", location="custom", token=token, revision=second["revision"], code=409)
        self.assertEqual(self.call("switch", location="project", revision=target["revision"]), local)
        self.assertEqual(self.call("switch", location="home", revision=local["revision"]), saved)
        self.assertEqual((path / "status.md").read_text(), "keep")
        self.assertEqual(project_settings_dir(self.two), Path(second["directory"]))

    def test_reject_links_and_unrelated_settings(self) -> None:
        current = self.call()
        outsider = self.home / "external"
        outsider.mkdir()
        file = outsider / "settings.json"
        file.write_text("unrelated")
        self.call("switch", location="custom", token=self.choose(outsider, "custom"), revision=current["revision"], code=409)
        local = self.one / ".agentoon"
        local.symlink_to(outsider)
        self.call(code=409)
        local.unlink()
        local.mkdir()
        (local / "settings.json").symlink_to(file)
        self.call(settings=current["settings"], revision=current["revision"], code=409)
        (local / "settings.json").unlink()
        (local / "settings.json").write_text('{"redirect":"somewhere"}')
        self.call(code=409)
        self.assertEqual(project_settings_dir(self.one), local)
        self.assertEqual(file.read_text(), "unrelated")
        (self.home / ".agentoon-desktop").symlink_to(outsider)
        with self.assertRaises(ValueError):
            project_settings_dir(self.one)

    def test_offline_storage_requires_explicit_return_to_project(self) -> None:
        local = self.call(revision=self.call()["revision"], settings={"version": 1, "text_size": 19})
        external = self.home / "drive"
        external.mkdir()
        result = self.call("switch", location="custom", token=self.choose(external, "custom"), revision=local["revision"])
        saved = self.call(revision=result["revision"], settings={"version": 1, "text_size": 16})
        (external / "status.md").write_text("history")
        expected = {path.name: path.read_bytes() for path in external.iterdir()}
        detached = external.rename(self.home / "detached")
        offline = self.call()
        self.assertNotIn("settings", offline)
        self.assertEqual(offline["directory"], str(external))
        self.assertEqual(offline["location"], "custom")
        self.call("switch", location="project", revision=saved["revision"], code=409)
        self.call(revision=saved["revision"], settings=local["settings"], code=409)
        self.call("recover", recovery_revision=saved["revision"], code=409)
        self.call("recover", recovery_revision=offline["recovery_revision"], location="home", code=422)
        with self.assertRaises(ValueError):
            project_settings_dir(self.one)
        self.assertFalse(external.exists())
        result = self.call("recover", recovery_revision=offline["recovery_revision"])
        self.assertEqual(result, local)
        self.assertEqual(self.call(), local)
        self.assertEqual(project_settings_dir(self.one), self.one / ".agentoon")
        self.assertFalse(external.exists())
        self.assertEqual({path.name: path.read_bytes() for path in detached.iterdir()}, expected)
        self.call("recover", recovery_revision=offline["recovery_revision"], code=409)

    def test_recovery_rechecks_selection_availability_and_local_safety(self) -> None:
        first = self.call("switch", location="home", revision=self.call()["revision"])
        external = Path(first["directory"])
        detached = external.rename(self.home / "detached")
        revision = self.call()["recovery_revision"]
        detached.rename(external)
        self.call("recover", recovery_revision=revision, code=409)
        custom = self.home / "custom"
        custom.mkdir()
        self.call("switch", location="custom", token=self.choose(custom, "custom"), revision=first["revision"])
        custom.rename(self.home / "detached-custom")
        custom.symlink_to(external)
        updated = self.call()["recovery_revision"]
        self.call("recover", recovery_revision=revision, code=409)
        self.assertNotEqual(revision, updated)
        local = self.one / ".agentoon"
        local.symlink_to(self.two)
        self.call("recover", recovery_revision=updated, code=409)
        self.assertEqual(self.call()["recovery_revision"], updated)
        local.unlink()
        selection = next((self.home / ".agentoon-desktop/settings-locations").iterdir())
        selection.chmod(0o666)
        self.call(code=409)
        self.call("recover", recovery_revision=updated, code=409)
        selection.chmod(0o600)
        fresh = self.call()["recovery_revision"]
        self.call("recover", recovery_revision=fresh)
        self.assertTrue(custom.is_symlink())
        self.assertEqual([path.name for path in external.iterdir()], [".agentoon-owner"])
        self.assertFalse(local.exists())

    def test_invalid_payloads_and_unsafe_external_switch(self) -> None:
        current = self.call()
        url = self.base + "/review?project=one"
        self.assertEqual(self.client.post(url, content="{}").status_code, 415)
        headers = {"Content-Type": "application/json"}
        for raw in ("null", "[]", '{"source":"a","source":"b"}', "invalid"):
            self.assertEqual(self.client.post(url, headers=headers, content=raw).status_code, 400)
        self.assertEqual(self.client.post(url, json={"source": "x" * 20000}).status_code, 413)
        status = self.home / "status.md"
        status.write_text("not a project log")
        self.call("switch", location="custom", token=self.choose(self.home, "custom"),
                  revision=current["revision"], code=409)
        self.assertEqual(status.read_text(), "not a project log")
        self.assertFalse((self.home / ".agentoon-owner").exists())
        (self.home / ".agentoon").symlink_to(self.two)
        self.call("switch", location="home", revision=current["revision"], code=409)
        self.assertFalse((self.two / "projects").exists())
        self.assertEqual(self.call(), current)

    def test_consent_cancel_identity_and_registry_name(self) -> None:
        self.assertEqual(self.call("choose", kind="project"), {"cancelled": True})
        root = self.home / "existing"
        root.mkdir()
        self.call("project", token=self.choose(root), code=409)
        self.call("project", token="invented", initialize=True, code=409)
        self.assertFalse(list(root.iterdir()))
        self.registry.add_project.assert_not_called()
        (root / "knowledge.md").write_text("preserve")
        token = self.choose(root)
        self.call("project", token=token, project="two", initialize=True, code=409)
        self.assertEqual(self.call("project", token=token, initialize=True)["name"], "sample-3")
        self.assertTrue((root / SETTINGS).is_file())
        self.assertEqual((root / "knowledge.md").read_text(), "preserve")
        self.call("project", token=token, initialize=True, code=409)
        self.registry.add_project.assert_called_once_with(root)
        self.call("project", token=self.choose(root))
        self.assertEqual(self.registry.add_project.call_count, 2)

    def test_project_new_leaf_and_preflight(self) -> None:
        for name in ("", " ", ".", "..", ".hidden", "a/b", "a\\b", "/outside", "one"):
            self.call("project", token=self.choose(self.home, "parent"), initialize=True, leaf=name, code=409)
        self.call("project", token=self.choose(self.home, "parent"), leaf="new root", code=409)
        self.assertFalse((self.home / "new root").exists())
        for conflict in ("tasks", "coding-standards.md", "memory.md", "knowledge.md", ".agentoon"):
            root = self.home / ("bad-" + conflict)
            root.mkdir()
            (root / conflict).symlink_to(self.one)
            self.call("project", token=self.choose(root), initialize=True, code=409)
            self.assertFalse((root / CONFIG).exists())
        broken = self.home / "broken"
        broken.mkdir()
        (broken / CONFIG).write_text("invalid project")
        self.chooser.return_value = str(broken)
        self.call("choose", kind="project", code=409)
        self.registry.add_project.assert_not_called()
        self.call("project", token=self.choose(self.home, "parent"), initialize=True, leaf="new root")
        self.registry.add_project.assert_called_once_with(self.home / "new root")

    def test_domain_browse_and_creation(self) -> None:
        config = self.one / CONFIG
        config.write_text('exclude_dirs = ["skip"]\n' + config.read_text())
        for name in ("skip", "dist", "build", "vendor", ".git", "node_modules", "__pycache__", "@other", "src"):
            (self.one / name).mkdir()
        (self.one / "link").symlink_to(self.two)
        result = self.client.get(self.base + "/folders?project=one")
        self.assertEqual(result.json(), {"folders": ["src"]})
        for name in ("skip", ".git", "tasks", "src/../src", "/tmp", "link", "src//a", "vendor", "src/tasks"):
            self.call("domain", path=name, code=409)
        for leaf in ("", "tasks", "archive", "dist", "../x", "src/test", "skip", "SKIP", "link", "src", "task.yaml"):
            self.call("domain", path="", leaf=leaf, code=409)
        src = self.one / "src"
        (src / "mem-lt.md").write_text("legacy")
        self.call("domain", path="src")
        self.assertEqual((src / "mem-lt.md").read_text(), "legacy")
        self.assertFalse((src / "knowledge.md").exists())
        self.assertTrue((src / "memory.md").is_file())
        self.assertEqual(self.call("domain", path="src", leaf="child"), {"domain": "src/child"})
        self.assertTrue(Workspace.domain_marker(src / "child"))
        bad = src / "bad"
        bad.mkdir()
        (bad / "memory.md").symlink_to(self.two / "memory.md")
        self.call("domain", path="src/bad", code=409)
        self.assertFalse((bad / "knowledge.md").exists())
