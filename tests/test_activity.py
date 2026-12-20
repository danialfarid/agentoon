import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentoon.activity import Activity
from agentoon.board import Board
from agentoon.planner.board import BoardItem
from agentoon.progress import Progress
from agentoon.workspace import GOAL


class ActivityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve()
        (self.folder / GOAL).write_text("task", encoding="utf-8")

    def test_milestones_are_independent_of_phases(self) -> None:
        progress = Progress(self.folder)
        for text in ("First check", "Working", "Second check", "Waiting for workers", "Third check", "Fourth check"):
            progress.report_milestone(text)
        progress.report_progress("Queued")
        self.assertEqual([entry["text"] for entry in Activity(self.folder).updates()],
                         ["Fourth check", "Third check", "Second check"])
        self.assertEqual((self.folder / ".progress").read_text(), "Queued\n")

    def test_legacy_and_corrupt_records(self) -> None:
        progress = self.folder / ".progress"
        progress.write_text("Legacy evidence\n", encoding="utf-8")
        os.utime(progress, (1000000000, 1000000000))
        (self.folder / Activity.filename).write_text("{", encoding="utf-8")
        self.assertEqual(Activity(self.folder).updates(),
                         [{"text": "Legacy evidence", "at": "2001-09-09T01:46:40+00:00"}])
        Progress(self.folder).report_milestone("New evidence")
        self.assertEqual([entry["text"] for entry in Activity(self.folder).updates()],
                         ["New evidence", "Legacy evidence"])
        json.loads((self.folder / Activity.filename).read_text())

    def test_generic_phase_preserves_legacy_and_specific_review_is_meaningful(self) -> None:
        path = self.folder / ".progress"
        path.write_text("Legacy milestone\n", encoding="utf-8")
        Progress(self.folder).report_progress("Reviewing child results")
        self.assertEqual(Activity(self.folder).updates()[0]["text"], "Legacy milestone")
        Progress(self.folder).report_milestone("Reviewing SEC results")
        self.assertEqual(Activity(self.folder).updates()[0]["text"], "Reviewing SEC results")
        self.assertFalse(Activity.meaningful("Reviewing child results"))
        self.assertTrue(Activity.meaningful("Reviewing a filing"))
        self.assertTrue(Activity.meaningful("Waiting for SEC evidence"))

    def test_symlink_record_is_rejected_for_write(self) -> None:
        target = self.folder / "target"
        target.write_text("untouched", encoding="utf-8")
        (self.folder / Activity.filename).symlink_to(target)
        with self.assertRaises(ValueError):
            Progress(self.folder).report_milestone("Evidence")
        self.assertEqual(target.read_text(), "untouched")

    def test_observed_intervals_only(self) -> None:
        activity = Activity(self.folder)
        self.assertIsNone(activity.observe("", None, 100))
        self.assertIsNone(activity.observe("one", 90, 100))
        self.assertEqual(activity.observe("one", 90, 105), 5)
        self.assertEqual(activity.observe("one", 90, 104), 5)
        self.assertEqual(activity.observe("one", 90, 105), 5)
        self.assertEqual(activity.observe("", None, 106), 5)
        self.assertEqual(activity.observe("one", 90, 110), 5)
        self.assertEqual(activity.observe("one", 90, 130), 5)
        self.assertEqual(activity.observe("one", 90, 132), 7)
        self.assertEqual(activity.observe("two", 90, 133), 7)
        self.assertEqual(activity.observe("two", 90, 136), 10)
        self.assertEqual(Activity(self.folder).observe("", None, 137), 10)

    def test_board_uses_only_exact_unique_binding_and_waiting_stops_sampling(self) -> None:
        class Project:
            root = self.folder

            def task(self, name: str) -> Path:
                return self.root / name

            def checked(self, path: Path) -> Path:
                return self.root / path

            def runtime(self, path: Path, create: bool = False) -> Path:
                return path

            def read(self, path: Path) -> str:
                return path.read_text(encoding="utf-8")

        board = object.__new__(Board)
        board.project = Project()
        folder = self.folder / "task"
        folder.mkdir()
        card = BoardItem(id="task", title="task", status="in_progress", extra={"coordinator": "own"})
        state = {"running": True, "dormant": False, "processing": True,
                 "processing_since": 90, "needs_attention": False}
        with patch("agentoon.board.time.time", return_value=100):
            board.enrich_activity([card], {"other": state})
            self.assertFalse(card.extra["is_live"])
            board.enrich_activity([card], {"own": state})
        with patch("agentoon.board.time.time", return_value=105):
            board.enrich_activity([card], {"own": state})
        self.assertEqual(card.extra["active_seconds"], 5)
        (folder / ".progress").write_text("Waiting for workers", encoding="utf-8")
        with patch("agentoon.board.time.time", return_value=110):
            board.enrich_activity([card], {"own": state})
        self.assertEqual(card.extra["active_seconds"], 5)
        self.assertFalse(card.extra["is_live"])
        (folder / ".progress").write_text("Waiting for SEC fetcher", encoding="utf-8")
        with patch("agentoon.board.time.time", return_value=111):
            board.enrich_activity([card], {"own": state})
        self.assertTrue(card.extra["is_live"])
        with patch("agentoon.board.time.time", return_value=112):
            board.enrich_activity([card], {"own": {**state, "processing": False}})
        self.assertFalse(card.extra["is_live"])
        with patch("agentoon.board.time.time", return_value=113):
            board.enrich_activity([card], {"own": {**state, "needs_attention": True}})
        self.assertFalse(card.extra["is_live"])
        duplicate = BoardItem(id="task", title="duplicate", status="in_progress", extra={"coordinator": "own"})
        with patch("agentoon.board.time.time", return_value=115):
            board.enrich_activity([card, duplicate], {"own": state})
        self.assertFalse(card.extra["is_live"])


if __name__ == "__main__":
    unittest.main()
