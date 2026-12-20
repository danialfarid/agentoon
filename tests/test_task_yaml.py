import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agentoon.archive import TaskArchive
from agentoon.board import Board
from agentoon.config import Scope
from agentoon.digestion import Digester
from agentoon.planner_tasks import PlannerTasks
from agentoon.project_map import ProjectMap
from agentoon.task_description import TICKET, TaskDescription
from agentoon.work_tools import WorkTools
from agentoon.workspace import Workspace


class TaskYamlTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        Workspace.initialize(self.root, legacy_tasks=True)
        self.project = Workspace(self.root)

    def legacy(self, name: str = "legacy") -> Path:
        folder = self.root / "tasks" / name
        folder.mkdir()
        (folder / "task.md").write_text("Launch goal\n", encoding="utf-8")
        (folder / "desc.md").write_text('+++\nstatus = "auto"\npoints = 2.5\nimpact = 4\n+++\n\nNotes\n', encoding="utf-8")
        return folder

    def test_migrate_is_idempotent_and_preserves_sources(self) -> None:
        folder = self.legacy()
        goal, desc = [(folder / name).read_bytes() for name in ("task.md", "desc.md")]
        stamp = (folder / "desc.md").stat().st_mtime_ns
        ticket = self.project.migrate_task(folder)
        self.assertEqual(ticket.stat().st_mtime_ns, stamp)
        self.assertEqual([goal, desc], [(folder / name).read_bytes() for name in ("task.md", "desc.md")])
        plan, body = self.project.task_description(folder)
        self.assertEqual((plan.status, plan.priority, plan.points, plan.size, plan.impact), ("auto", 3, 2.5, "M", 4))
        self.assertEqual(plan.sections(body), ("Launch goal", "Notes"))
        before = ticket.read_bytes()
        self.assertEqual(self.project.migrate_task(folder, priority=1), ticket)
        self.assertEqual(ticket.read_bytes(), before)
        self.assertEqual(ProjectMap(self.project).status(folder, ["task.md", TICKET], plan), "unknown")

    def test_exact_markdown_board_edits_and_yaml_only(self) -> None:
        folder = self.root / "tasks" / "unicode"
        folder.mkdir()
        brief = "  α\n\n<!-- agentoon:requirements -->\n尾  \n\n"
        notes = "    code\n\n  more\n"
        plan = TaskDescription(status="backlog", title="Unicode", description=brief, requirements=notes)
        (folder / TICKET).write_text(plan.render_yaml(), encoding="utf-8")
        cards = PlannerTasks(self.project)
        card = next(c for c in cards.items() if c.id == "unicode")
        self.assertEqual((card.summary, card.notes), (brief, notes))
        cards.update({"id": "unicode", "impact": 4})
        read, body = self.project.task_description(folder)
        self.assertEqual(read.sections(body), (brief, notes))
        changed = "  New\n\ntext \n"
        cards.update({"id": "unicode", "field": "summary", "previous": brief, "markdown": changed})
        self.assertEqual(self.project.task_description(folder)[0].description, changed)
        with self.assertRaises(ValueError):
            cards.update({"id": "unicode", "field": "summary", "previous": brief, "markdown": "stale"})
        self.assertEqual(Board.task_kind(self.project, folder), ("task", True))
        Board.prepare_launch(self.project, folder)
        self.assertEqual((folder / "task.md").read_text(encoding="utf-8"), changed.strip() + "\n")
        self.assertEqual(self.project.context(folder).goal, changed)
        self.assertIn('Task ', Digester(self.project).scope_instruction(folder.relative_to(self.root)))
        self.assertIsNone(TaskArchive(self.project).snapshot(folder))
        self.assertFalse((folder / "desc.md").exists())

    def test_new_task_and_context(self) -> None:
        folder = self.root / "tasks" / "new"
        self.project.create_scope(folder, Scope(kind="task", description="New"), "Goal", requirements="Notes")
        self.assertFalse((folder / "desc.md").exists())
        plan, body = self.project.task_description(folder)
        self.assertEqual((plan.size, plan.points, plan.priority, plan.impact), ("M", None, 3, 3))
        self.assertEqual(plan.sections(body), ("Goal", "Notes"))
        self.assertEqual(self.project.context(folder).goal, "Goal")
        self.assertIn("[Request requirements]\nNotes", self.project.context(folder).memory)

    def test_invalid_yaml_and_symlinks(self) -> None:
        folder = self.legacy()
        path = folder / TICKET
        bad = ["title: x\nstatus: auto\ndescription: a\ntitle: y\n", "title: x\nstatus: auto\ndescription: !unsafe a\n", "title: x\nstatus: auto\ndescription: &a text\nrequirements: *a\n", "title: x\nstatus: auto\ndescription: a\nextra: 1\n", "title: x\nstatus: auto\ndescription: a\nend_date: 2026-02-30\n", "title: x\nstatus: auto\ndescription: a\n<<: {impact: 2}\n"]
        for text in bad:
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.project.task_description(folder)
        path.unlink()
        path.symlink_to(folder / "missing")
        with self.assertRaises(ValueError):
            self.project.task_description(folder)

    def test_date_yaml_and_nested(self) -> None:
        folder = self.root / "tasks" / "root"
        folder.mkdir()
        (folder / TICKET).write_text("title: Root\nstatus: backlog\ndescription: Root goal\nend_date: 2028-02-29\n", encoding="utf-8")
        child = folder / "child"
        child.mkdir()
        (child / TICKET).write_text('title: Child\nstatus: backlog\ndescription: Child goal\nend_date: "2028-03-01"\n', encoding="utf-8")
        self.assertEqual(self.project.task_description(folder)[0].eta_date, "2028-02-29")
        rows = ProjectMap(self.project).tasks(None)
        self.assertEqual(rows[0]["subtasks"][0]["name"], "root/child")
        self.assertEqual(self.project.task_description(child)[0].eta_date, "2028-03-01")

    def test_mcp_and_mark_leave_legacy_assignment(self) -> None:
        folder = self.legacy()
        original = (folder / "task.md").read_bytes()
        tools = WorkTools(self.project, folder)
        tools.estimate(None, 2, fill_only=True, size="L")
        plan, _ = self.project.task_description(folder)
        self.assertEqual((plan.impact, plan.points, plan.size), (4, 2.5, None))
        tools.estimate(None, None, fill_only=False, size="XL", specified={"size"})
        self.assertEqual(self.project.task_description(folder)[0].size, "XL")
        tools.update_work(eta_date="2028-02-29")
        self.assertEqual(self.project.task_description(folder)[0].eta_date, "2028-02-29")
        self.project.mark(folder, "active")
        self.assertEqual(self.project.task_description(folder)[0].status, "active")
        self.assertEqual((folder / "task.md").read_bytes(), original)
        self.assertTrue((folder / "desc.md").is_file())

    def test_auto_inference_and_digest_scope(self) -> None:
        folder = self.legacy()
        self.project.migrate_task(folder)
        mapping = ProjectMap(self.project)
        plan, _ = self.project.task_description(folder)
        self.assertEqual(mapping.status(folder, ["task.md", TICKET], plan), "unknown")
        self.assertEqual(mapping.status(folder, ["task.md", TICKET, ".follow-up"], plan), "blocked")
        self.assertEqual(mapping.status(folder, ["task.md", TICKET, "result.json"], plan), "done")
        (folder / "memory.md").write_text("notes\n", encoding="utf-8")
        self.assertIn(folder, list(Digester(self.project).scopes()))

    def test_stale_legacy_description_is_not_consulted(self) -> None:
        folder = self.legacy()
        self.project.migrate_task(folder)
        (folder / "desc.md").unlink()
        (folder / "desc.md").symlink_to(folder / "missing")
        self.assertEqual(Board.task_kind(self.project, folder), ("task", False))
        cards = PlannerTasks(self.project)
        cards.update({"id": "legacy", "impact": 2})
        self.assertEqual(next(card for card in cards.items() if card.id == "legacy").impact, 2)
        (folder / "result.json").write_text('{"answer":"finished"}', encoding="utf-8")
        self.project.mark(folder, "done")
        self.assertIsNotNone(TaskArchive(self.project).snapshot(folder))

    def test_markdown_line_separators_and_hard_breaks(self) -> None:
        folder = self.root / "tasks" / "markdown"
        folder.mkdir()
        brief = "A\x85B\u2028C\u2029D\n"
        notes = "first  \nsecond  \n"
        ticket = TaskDescription(status="backlog", title="Markdown", description=brief, requirements=notes)
        (folder / TICKET).write_text(ticket.render_yaml(), encoding="utf-8")
        raw = (folder / TICKET).read_text(encoding="utf-8")
        self.assertIn('requirements: |', raw)
        self.assertNotIn('\x85', raw)
        cards = PlannerTasks(self.project)
        for impact in (2, 4, 5):
            cards.update({"id": "markdown", "impact": impact})
            plan, body = self.project.task_description(folder)
            self.assertEqual(plan.sections(body), (brief, notes))

    def test_task_only_pending_and_point_boundaries(self) -> None:
        pending = self.root / "tasks" / "pending"
        pending.mkdir()
        (pending / "task.md").write_text("Pending assignment\n", encoding="utf-8")
        (pending / ".follow-up").write_text("pending", encoding="utf-8")
        self.project.migrate_task(pending)
        plan, _ = self.project.task_description(pending)
        self.assertEqual(plan.status, "auto")
        self.assertEqual(ProjectMap(self.project).status(pending, ["task.md", TICKET, ".follow-up"], plan), "blocked")
        for index, (points, expected) in enumerate(((0, "XS"), (1, "XS"), (1.01, "S"), (2, "S"),
                                                     (2.5, "M"), (3, "M"), (5, "L"), (5.1, "XL"))):
            folder = self.root / "tasks" / f"boundary{index}"
            folder.mkdir()
            (folder / "task.md").write_text("Pending assignment\n", encoding="utf-8")
            (folder / ".follow-up").write_text("pending", encoding="utf-8")
            (folder / "desc.md").write_text(f'+++\nstatus = "auto"\npoints = {points}\n+++\n', encoding="utf-8")
            self.project.migrate_task(folder)
            plan, _ = self.project.task_description(folder)
            self.assertEqual((plan.points, plan.size), (points, expected))

    def test_concurrent_estimates_do_not_lose_fields(self) -> None:
        folder = self.legacy()
        cards = PlannerTasks(self.project)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(cards.update, {"id": "legacy", "size": "XL"})
            second = pool.submit(cards.update, {"id": "legacy", "eta_date": "2028-02-29"})
            first.result()
            second.result()
        plan, _ = self.project.task_description(folder)
        self.assertEqual((plan.size, plan.eta_date, plan.points), ("XL", "2028-02-29", 2.5))


if __name__ == "__main__":
    unittest.main()
