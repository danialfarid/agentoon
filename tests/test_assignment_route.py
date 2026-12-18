import tempfile
import unittest
import asyncio
import json
from pathlib import Path
from unittest.mock import Mock, patch

from agentoon.completion import Completion
from agentoon.config import Choice, Config, Route, Scope
from agentoon.runner import Runner
from agentoon.workspace import ASSIGNMENT, Workspace


class AssignmentRouteTest(unittest.TestCase):
    def test_choice_saves_exact_selected_route(self) -> None:
        workspace = Workspace.__new__(Workspace)
        workspace.config = Mock()
        workspace.task_settings = Mock(return_value=("code", ["example"], None))
        route = Route(provider="codex", name="exact-model", effort="low")
        workspace.termdeck_port = 1234
        catalog = {"codex:exact-model": ["low"]}
        workspace.config.fresh_available.return_value = catalog
        workspace.config.select_fresh.return_value = route

        assignment = workspace.validate_choice(Path("child"), Scope(model="codex:exact-model", effort="low"))
        workspace.config.fresh_available.assert_called_once_with(1234)
        workspace.config.select_fresh.assert_called_once_with(
            Choice(model="codex:exact-model", effort="low"), catalog)

        self.assertEqual(assignment.route, route)
        self.assertEqual(assignment.model, "codex:exact-model")

    def test_inconsistent_saved_route_is_rejected(self) -> None:
        workspace = Workspace.__new__(Workspace)
        with tempfile.TemporaryDirectory() as directory:
            task = Path(directory).resolve()
            workspace.root = task
            (task / ASSIGNMENT).write_text(
                '{"model":"codex:one","effort":"low",'
                '"route":{"provider":"codex","name":"two","effort":"low"}}', encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "disagrees"):
                workspace.assignment(task, Scope())

    def test_legacy_receipt_without_task_config_uses_saved_route(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            Workspace.initialize(root, legacy_tasks=True)
            task = root / "tasks" / "legacy"
            task.mkdir()
            (task / "task.md").write_text("goal", encoding="utf-8")
            route = Route(provider="codex", name="retired-model", effort="high")
            (task / ".termdeck.json").write_text(json.dumps({"route": route.model_dump()}), encoding="utf-8")
            workspace = Workspace(root)
            runner = Runner(workspace)
            with patch.object(Config, "fresh_available", side_effect=AssertionError("unexpected discovery")):
                self.assertEqual(runner.route(task, workspace.context(task)), route)

    def test_checkpoint_and_bound_reply_survive_catalog_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            Workspace.initialize(root, legacy_tasks=True)
            package = root / "example"
            package.mkdir()
            (package / "knowledge.md").write_text("domain", encoding="utf-8")
            task = root / "tasks" / "parent"
            task.mkdir()
            (task / "task.md").write_text("goal", encoding="utf-8")
            (task / "agentoon.toml").write_text('kind = "domain"\npackages = ["example"]\n', encoding="utf-8")
            workspace = Workspace(root)
            runner = Runner(workspace, write=True)
            context = runner.project.context(task)
            raw = {"children": [{"name": "implement-feature", "description": "Implement feature", "kind": "code",
                                  "packages": ["example"], "model": "codex:exact-model", "effort": "low",
                                  "goal": "implement"}]}
            route = Route(provider="codex", name="exact-model", effort="low")
            catalog = {"codex:exact-model": ["low"]}
            with patch.object(Config, "fresh_available", return_value=catalog):
                alias = {"children": [{**raw["children"][0], "model": "codex:family"}]}
                with self.assertRaisesRegex(ValueError, "Unavailable model"):
                    runner.validate_response(task, context, alias, False, False)
                plan = runner.validate_response(task, context, raw, False, False)
                injected = {"children": [{**raw["children"][0], "route": route.model_dump()}]}
                with self.assertRaises(ValueError):
                    runner.validate_response(task, context, injected, False, False)
            self.assertEqual(plan.children[0].model, "codex:exact-model")
            reply = task / ".plan.json.reply"
            binding = Completion(version=1, request="a" * 32, owner="parent", reply=reply.name,
                                 first=False, final=False, write=True)
            receipt = {"completion": binding.model_dump(), "route": route.model_dump(),
                       "session_id": "terminal", "since": "stamp"}
            (task / ".termdeck.json").write_text(json.dumps(receipt), encoding="utf-8")
            with patch.object(Config, "fresh_available", return_value=catalog):
                binding.submit(workspace, task, raw)
            payload = reply.read_text(encoding="utf-8")
            with patch.object(Config, "fresh_available", side_effect=ValueError("catalog changed")):
                with self.assertRaisesRegex(ValueError, "catalog changed"):
                    runner.validate_response(task, context, raw, False, False)
                self.assertTrue(Completion.accepted(workspace, task, reply, payload, False, False, True))
                accepted = asyncio.run(runner.ask(task, reply, results={"prior": "answer"}))
                checkpoint = task / "plan.json"
                runner.validate_plan(task, context, accepted, checkpoint=checkpoint)
                child = runner.prepare_child(task, accepted.children[0])
                self.assertEqual(runner.route(child, runner.project.context(child)), route)
                (child / ASSIGNMENT).write_text(json.dumps({"model": "codex:exact-model", "effort": "low"}),
                                                 encoding="utf-8")
                self.assertEqual(runner.route(child, runner.project.context(child)), route)
                (task / ".termdeck.json").rename(reply.with_suffix(".agent.json"))
                self.assertTrue(Completion.accepted(workspace, task, reply, payload, False, False, True))
                receipt["completion"]["request"] = "b" * 32
                reply.with_suffix(".agent.json").write_text(json.dumps(receipt), encoding="utf-8")
                self.assertFalse(Completion.accepted(workspace, task, reply, payload, False, False, True))
                self.assertFalse(Completion.accepted(workspace, task, reply, payload + " ", False, False, True))


if __name__ == "__main__":
    unittest.main()
