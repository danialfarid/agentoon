import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentoon.activity import Activity
from agentoon.deck import Deck
from agentoon.desktop.sessions import Binding, Bindings as SessionBindings, Generation, Ticket
from agentoon.desktop.settings import SettingsStore, project_settings_dir
from agentoon.desktop.usage import CodexUsage, NativeUsage, Thread, UsageReset, install
from agentoon.progress import Progress
from agentoon.task_description import TaskDescription
from agentoon.work_tools import WorkTools
from agentoon.workspace import Workspace
from termdeck.agents import agent_cli
from termdeck.config import TermdeckConfig
from termdeck.models import SessionRecord
from termdeck.project_registry import ProjectRegistry


class NativeFixtures:
    def __init__(self, scratch: Path) -> None:
        self.codex = type(agent_cli("codex"))()
        self.claude = type(agent_cli("claude"))()
        self.codex.sessions_root = scratch / "codex"
        self.claude.sessions_root = scratch / "claude"

    def agent(self, kind: str) -> object:
        return {"codex": self.codex, "claude": self.claude}[kind]

    @staticmethod
    def write(path: Path, *records: dict[str, object]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab") as stream:
            for record in records:
                stream.write(json.dumps(record).encode() + b"\n")
        return path

    @staticmethod
    def header(thread: str, **fields: object) -> dict[str, object]:
        return {"type": "session_meta", "payload": {"id": thread, **fields}}

    @staticmethod
    def model(model: str) -> dict[str, object]:
        return {"type": "turn_context", "payload": {"model": model}}

    @staticmethod
    def counts(input_tokens: int, output: int, cached: int | None) -> dict[str, int | None]:
        return {"input_tokens": input_tokens, "output_tokens": output, "cached_input_tokens": cached,
                "total_tokens": input_tokens + output}

    @classmethod
    def event(cls, total: tuple[int, int, int | None], last: tuple[int, int, int | None] | None = None) -> dict[str, object]:
        return {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": cls.counts(*total), "last_token_usage": cls.counts(*last) if last is not None else None}}}

    def rollout(self, thread: str, *entries: dict[str, object], page: str | None = None) -> Path:
        name = f"rollout-2026-01-01T00-00-{'01' if page else '00'}-{thread}" + (f"_{page}" if page else "")
        return self.write(self.codex.sessions_root / "2026/01/01" / (name + ".jsonl"), *entries)

    @staticmethod
    def assistant(thread: str, message: str, output: int, read: int | None, *,
                  model: str = "claude-fixture") -> dict[str, object]:
        return {"type": "assistant", "sessionId": thread, "message": {"id": message, "model": model, "usage": {
            "input_tokens": 10, "output_tokens": output, "cache_creation_input_tokens": 20,
            "cache_read_input_tokens": read}}}

    def claude_log(self, cwd: Path, thread: str, *entries: dict[str, object]) -> Path:
        return self.write(self.claude.project_dir(cwd) / f"{thread}.jsonl", *entries)


class DesktopUsageTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="at-usage-")
        self.addCleanup(temporary.cleanup)
        self.scratch = Path(temporary.name).resolve()
        home = self.scratch / "home"
        home.mkdir()
        self.enterContext(patch.dict(os.environ, {"HOME": str(home)}))
        self.root = self.scratch / "project-one"
        self.other = self.scratch / "project-two"
        self.registry = ProjectRegistry(self.scratch / "projects.json")
        for directory in (self.root, self.other):
            directory.mkdir()
            Workspace.initialize(directory)
            self.registry.add_project(directory)
        self.project = Workspace(self.root)
        self.slug = self.root.name
        self.manager = SimpleNamespace(registry=self.registry, _sessions={}, list_closed_sessions=self.closed)
        self.retired: list[dict[str, object]] = []
        self.native = NativeFixtures(self.scratch)
        self.enterContext(patch("termdeck.agents.agent_cli", side_effect=self.native.agent))
        deck_state = self.scratch / "deck-state"
        deck_state.mkdir()
        self.enterContext(patch.object(TermdeckConfig, "DATA_DIR", deck_state))
        self.enterContext(patch.object(Deck, "request", side_effect=AssertionError("No native service calls")))
        app = FastAPI()
        install(app, SimpleNamespace(manager=self.manager))
        self.client = self.enterContext(TestClient(app))

    def closed(self, project: str, worktree: str) -> list[dict[str, object]]:
        self.assertEqual(worktree, "root")
        self.assertIn(project, (self.root.name, self.other.name))
        return self.retired

    @staticmethod
    def json(path: Path, data: dict[str, object]) -> None:
        path.write_text(json.dumps(data), encoding="utf-8")

    def seed(self, name: str, role: str = "task", status: str = "backlog", root: Path | None = None) -> Path:
        folder = (root or self.root) / "tasks" / name
        folder.mkdir(parents=True)
        plan = TaskDescription(status=status, title=folder.name, description="Fixture only")
        (folder / "task.yaml").write_text(plan.render_yaml(), encoding="utf-8")
        (folder / "task.md").write_text("Fixture only", encoding="utf-8")
        (folder / "agentoon.toml").write_text(f'kind = "{role}"\n', encoding="utf-8")
        return folder

    def terminal(self, sid: str, thread: str, provider: str, *, closed: bool = False,
                 slug: str | None = None, worktree: str = "root", cwd: Path | None = None,
                 fork: str | None = None) -> None:
        record = SessionRecord(sid, "same title", False, "", str(cwd or self.root), provider, thread,
                               "2026-01-01T00:00:01", "", slug or self.slug, worktree_id=worktree,
                               fork_parent_agent_session_id=fork)
        if closed:
            self.retired.append(record.to_dict())
        else:
            self.manager._sessions[sid] = SimpleNamespace(record=record)

    def get(self, resource: str, task: str | None = None, slug: str | None = None, **query: str) -> dict[str, object]:
        params = {"project": slug or self.slug, **query}
        if task is not None:
            params["task"] = task
        response = self.client.get(f"/api/at/{resource}", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_progress_full_legacy_concurrency_and_filtered_reads(self) -> None:
        folder = self.seed("parent")
        self.seed("parent/worker", "code")
        other = self.seed("parent", root=self.other)
        legacy = {"at": "2026-01-01T00:00:00+00:00", "text": "Legacy work"}
        self.json(folder / Activity.filename, {"updates": [
            {**legacy, "text": f"Legacy {index}"} for index in range(5)
        ] + [{**legacy, "text": "Queued"}]})
        worker = self.project.task("parent/worker")
        (worker / ".progress").write_text("Earlier worker proof", encoding="utf-8")
        self.assertEqual(self.get("status", "parent/worker")["entries"][0]["text"], "Earlier worker proof")
        self.assertFalse((self.root / ".agentoon/status.md").exists())
        Progress(worker).report_progress("Waiting for workers")
        self.assertFalse((self.root / ".agentoon/status.md").exists())
        Progress(worker, self.project).report_milestone("New worker proof")
        WorkTools(Workspace(self.other), other).update_work(status="Other project")
        progress = WorkTools(self.project, folder)
        checked_writes: list[bytes] = []
        write = os.write
        with patch("agentoon.status_log.os.write", side_effect=lambda fd, data: (checked_writes.append(data), write(fd, data))[1]):
            with ThreadPoolExecutor(max_workers=8) as workers:
                list(workers.map(progress.update_work, [f'Work {index} <tag> [a] `code` & "x"' for index in range(20)]))
        self.assertEqual(len(checked_writes), 20)
        self.assertEqual(sorted(batch.count(b"\n- ") for batch in checked_writes), [1] * 19 + [6])
        progress.update_work(status="Queued")
        self.assertEqual(len(Activity(folder).updates()), 3)
        log = self.root / ".agentoon/status.md"
        with log.open("ab") as stream:
            stream.write(b"- not-a-timestamp `parent` \xe2\x80\x94 \"bad\"\n- 2026-01-01T00:00:00Z `parent` \xe2\x80\x94 \"partial\"")
        report = self.get("status", "parent")
        self.assertEqual(len(report["entries"]), 25)
        self.assertEqual({entry["text"] for entry in report["entries"] if entry["text"].startswith("Legacy")},
                         {f"Legacy {index}" for index in range(5)})
        self.assertTrue(any('<tag> [a] `code` & "x"' in entry["text"] for entry in report["entries"]))
        self.assertNotIn(b"<tag>", log.read_bytes())
        progress.update_work(status="After partial write")
        previous = log.read_bytes()
        self.assertEqual(len(self.get("status", "parent")["entries"]), 26)
        self.assertEqual(log.read_bytes(), previous)
        self.assertEqual({entry["text"] for entry in self.get("status", "parent/worker")["entries"]},
                         {"Earlier worker proof", "New worker proof"})
        self.assertEqual(self.get("status", "parent", slug=self.other.name)["entries"][0]["text"], "Other project")

    def test_status_follows_selected_storage_and_rejects_unavailable_destinations(self) -> None:
        folder = self.seed("stable")
        work = WorkTools(self.project, folder)
        store = SettingsStore(self.root)
        self.assertTrue(store.selection.is_relative_to(self.scratch / "home"))
        local = self.root / ".agentoon"
        custom = self.scratch / "settings"
        custom.mkdir()
        for index in range(5):
            work.update_work(status=f"Before settings switch {index}")
        store.switch(store.snapshot()["revision"], "custom", custom)
        self.assertEqual(project_settings_dir(self.root), custom)
        for index in range(5):
            work.update_work(status=f"After settings switch {index}")
        self.assertEqual(len(self.get("status", "stable")["entries"]), 5)
        self.assertEqual((local / "status.md").read_bytes().count(b"\n- "), 5)
        self.assertEqual((custom / "status.md").read_bytes().count(b"\n- "), 5)
        custom.rename(self.scratch / "settings-away")
        with self.assertRaises(ValueError):
            work.update_work(status="After settings disappeared")
        (self.scratch / "settings-away").rename(custom)
        store.switch(store.snapshot()["revision"], "project", None)
        work.update_work(status="Back in project")
        self.assertEqual((local / "status.md").read_bytes().count(b"\n- "), 6)
        self.assertEqual((custom / "status.md").read_bytes().count(b"\n- "), 5)
        self.assertIn("Before settings switch 0", {entry["text"] for entry in self.get("status", "stable")["entries"]})
        store.selection.write_text("malformed", encoding="utf-8")
        with self.assertRaises(ValueError):
            work.update_work(status="Invalid settings")
        self.assertEqual((local / "status.md").read_bytes().count(b"\n- "), 6)

    def test_status_task_id_delimiters_and_prior_safe_bullets(self) -> None:
        domain = r'Data `tick` ["brackets"] & <tag> *star* \u0060'
        name = f"{domain}/tasks/stable"
        owner = self.root / domain
        owner.mkdir()
        (owner / "knowledge.md").write_text("A domain", encoding="utf-8")
        folder = self.seed("stable", root=owner)
        safe = self.seed("stable")
        self.assertEqual(self.project.task_name(folder), name)
        work = WorkTools(self.project, folder)
        for index in range(5):
            work.update_work(status=f"Domain milestone {index}")
        log = self.root / ".agentoon/status.md"
        self.assertNotIn(b"<tag>", log.read_bytes())
        with log.open("a", encoding="utf-8") as stream:
            stream.write('- 2026-01-01T00:00:00Z `stable` — "Older safe bullet"\n')
        WorkTools(self.project, safe).update_work(status="New root milestone")
        self.assertEqual({entry["text"] for entry in self.get("status", name)["entries"]},
                         {f"Domain milestone {index}" for index in range(5)})
        self.assertEqual({entry["text"] for entry in self.get("status", "stable")["entries"]},
                         {"Older safe bullet", "New root milestone"})

    def test_status_log_rejects_hardlinks_and_special_files(self) -> None:
        folder = self.seed("stable")
        work = WorkTools(self.project, folder)
        directory = self.root / ".agentoon"
        directory.mkdir()
        log = directory / "status.md"
        original = self.scratch / "external.txt"
        original.write_bytes(b"unchanged")
        log.hardlink_to(original)
        with self.assertRaisesRegex(ValueError, "regular, unlinked"):
            work.update_work(status="Do not modify hardlink")
        self.assertEqual(self.client.get("/api/at/status", params={"project": self.slug, "task": "stable"}).status_code,
                         409)
        self.assertEqual(original.read_bytes(), b"unchanged")
        log.unlink()
        os.mkfifo(log)
        with self.assertRaisesRegex(ValueError, "regular, unlinked"):
            work.update_work(status="Do not open FIFO")
        self.assertEqual(self.client.get("/api/at/status", params={"project": self.slug, "task": "stable"}).status_code,
                         409)
        self.assertFalse((folder / Activity.filename).exists())

    def test_symlinks_short_writes_and_validation(self) -> None:
        folder = self.seed("real")
        (self.root / "tasks" / "alias").symlink_to(folder, target_is_directory=True)
        target = self.scratch / "outside"
        target.write_text("protected", encoding="utf-8")
        directory = self.root / ".agentoon"
        directory.mkdir(exist_ok=True)
        log = directory / "status.md"
        log.symlink_to(target)
        with self.assertRaises(ValueError):
            WorkTools(self.project, folder).update_work(status="Blocked")
        self.assertEqual(self.client.get(f"/api/at/status?project={self.slug}&task=real").status_code, 409)
        self.assertEqual(target.read_text(encoding="utf-8"), "protected")
        self.assertFalse((folder / Activity.filename).exists())
        log.unlink()
        with patch("agentoon.status_log.os.write", return_value=1) as write:
            with self.assertRaisesRegex(OSError, "Incomplete status"):
                WorkTools(self.project, folder).update_work(status="Check short append")
            write.assert_called_once()
        self.assertFalse((folder / Activity.filename).exists())
        new_root = self.scratch / "symlinked-scope"
        new_root.mkdir()
        Workspace.initialize(new_root)
        new_folder = self.seed("real", root=new_root)
        (new_root / ".agentoon").symlink_to(directory, target_is_directory=True)
        with self.assertRaises(ValueError):
            WorkTools(Workspace(new_root), new_folder).update_work(status="Must not follow scope symlink")
        for query, status in [
            ("task=real", 400), (f"project={self.slug}&project=other&task=real", 400),
            (f"project={self.slug}&task=real&task=alias", 400), ("project=unknown&task=real", 404),
            (f"project={self.slug}&task=tasks/real", 422), (f"project={self.slug}&task=alias", 422),
            (f"project={self.slug}&task=missing", 404), (f"project={self.slug}&task=real&descendants=bad", 422),
        ]:
            with self.subTest(query=query):
                self.assertEqual(self.client.get(f"/api/at/usage?{query}").status_code, status)

    def test_codex_pages_model_deltas_no_double_count_and_changed_stats(self) -> None:
        task = self.seed("codex")
        thread, page = str(uuid4()), str(uuid4())
        fixture = self.native
        earlier = fixture.rollout(thread, fixture.header(thread), fixture.model("a"),
                                  fixture.event((100, 20, 40), (100, 20, 40)),
                                  fixture.event((100, 20, 40), (100, 20, 40)))
        end = earlier.stat().st_size
        fixture.write(earlier, fixture.event((200, 40, 90), (100, 20, 50)))
        newest = fixture.rollout(thread, fixture.header(thread, history_base={"thread_id": thread, "end_byte_offset": end}),
                                 fixture.model("b"), fixture.event((100, 20, 40), (100, 20, 40)),
                                 fixture.event((150, 30, 65), (50, 10, 25)), page=page)
        self.terminal("live", thread, "codex")
        self.json(task / ".coordinator.json", {"session_id": "live"})
        with patch("agentoon.desktop.usage.CodexUsage.parse", autospec=True,
                   side_effect=CodexUsage.parse) as parse:
            result = self.get("usage", "codex")
            self.assertEqual(self.get("usage", "codex"), result)
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(result["coverage"], "complete")
            self.assertEqual([(row["model"], row["total_tokens"]) for row in result["models"]], [("a", 120), ("b", 60)])
            self.assertAlmostEqual(result["totals"]["cache_percent"], 65 / 150 * 100)
            fixture.write(newest, fixture.event((160, 31, 66), (10, 1, 1)))
            self.assertEqual(self.get("usage", "codex")["totals"]["total_tokens"], 191)
            self.assertEqual(parse.call_count, 2)
            with newest.open("r+b") as stream:
                stream.truncate(newest.stat().st_size - 50)
            truncated = self.get("usage", "codex")
            self.assertEqual(truncated["coverage"], "partial")
            self.assertEqual(truncated["totals"]["total_tokens"], 180)
            self.assertIn("source_replaced_or_truncated", truncated["issues"])
            self.assertIn("invalid_or_partial_record", truncated["issues"])

    def test_codex_unproven_initial_resets_forks_and_unknown_model(self) -> None:
        fixture, thread = self.native, str(uuid4())
        fixture.rollout(thread, fixture.header(thread),
                        fixture.event((1000, 300, None), (10, 5, 0)),
                        fixture.event((1010, 305, None), (10, 5, 0)),
                        fixture.event((1000, 300, None), (10, 5, 0)),
                        fixture.event((1010, 305, None), (10, 5, 0)),
                        fixture.model("after-gap"), fixture.event((1, 1, 0), (1, 1, 0)),
                        fixture.event((3, 2, 0), (2, 1, 0)))
        measure = NativeUsage().measure(Thread("codex", thread), {self.root})
        self.assertEqual([(sample.model, sample.counts["total_tokens"]) for sample in measure.samples.values()],
                         [(None, 15), ("after-gap", 3)])
        self.assertEqual(measure.issues, {"cumulative_reset_or_gap", "unproven_initial_absolute",
                                         "out_of_order_cumulative_snapshot"})
        child = str(uuid4())
        fixture.rollout(child, fixture.header(child, parent_thread_id=thread),
                        fixture.model("would-be-fork"), fixture.event((10, 5, 0), (10, 5, 0)),
                        fixture.event((12, 6, 1), (2, 1, 1)))
        fork = NativeUsage().measure(Thread("codex", child), {self.root})
        self.assertEqual(fork.samples, {})
        self.assertIn("unverifiable_fork_boundary", fork.issues)

    def test_codex_reset_does_not_recount_unproven_jump(self) -> None:
        folder = self.seed("reset")
        fixture, thread = self.native, str(uuid4())
        fixture.rollout(thread, fixture.header(thread), fixture.model("original"),
                        fixture.event((100, 10, 20), (100, 10, 20)),
                        fixture.event((120, 12, 24), (20, 2, 4)),
                        fixture.event((1, 1, 0), (1, 1, 0)),
                        fixture.event((110, 11, 22), (1, 1, 0)))
        self.terminal("exact-thread", thread, "codex")
        self.json(folder / ".coordinator.json", {"session_id": "exact-thread"})
        report = self.get("usage", "reset")
        self.assertEqual(report["coverage"], "partial")
        self.assertEqual(report["totals"]["total_tokens"], 132)
        self.assertEqual(report["totals"]["cache_read_tokens"], 24)
        self.assertEqual([(row["model"], row["total_tokens"]) for row in report["models"]], [("original", 132)])
        self.assertIn("unproven_cumulative_delta", report["issues"])

    def test_codex_recovers_only_independently_proven_metrics_after_breaks(self) -> None:
        fixture, thread = self.native, str(uuid4())
        path = fixture.rollout(thread, fixture.header(thread), fixture.model("original"),
                               fixture.event((100, 10, 20), (100, 10, 20)),
                               fixture.event((1, 1, 0), (1, 1, 0)),
                               fixture.event((3, 2, 1), (2, 1, 1)),
                               fixture.model("recovered"),
                               fixture.event((7, 4, 4), (4, 2, 1)))
        with path.open("ab") as stream:
            stream.write(b"broken row\n")
        fixture.write(path, fixture.event((50, 10, 10), (50, 10, 10)),
                      fixture.event((70, 15, 13), (1, 5, None)),
                      fixture.model("after-broken-row"), fixture.event((72, 16, 14), (2, 1, 1)))
        report = NativeUsage().measure(Thread("codex", thread), {self.root})
        self.assertEqual([(sample.model, sample.counts) for sample in report.samples.values()], [
            ("original", {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110, "cache_read_tokens": 20}),
            (None, {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3, "cache_read_tokens": 1}),
            ("recovered", {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}),
            (None, {"output_tokens": 5}),
            ("after-broken-row", {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3, "cache_read_tokens": 1}),
        ])
        self.assertIn("invalid_or_partial_record", report.issues)
        self.assertIn("unproven_cumulative_delta", report.issues)

    def test_task_scope_worker_receipts_and_weighted_rollup(self) -> None:
        parent = self.seed("parent")
        domain = self.seed("parent/domain", "domain", "done")
        worker = self.seed("parent/domain/reader", "reader", "done")
        independent = self.seed("parent/domain/planned", status="active")
        self.seed("parent/domain/planned/coder", "code", "done")
        other = self.seed("parent", root=self.other)
        fixture = self.native
        first, second, third, ignored = (str(uuid4()) for _ in range(4))
        fixture.rollout(first, fixture.header(first), fixture.model("codex-real"),
                        fixture.event((100, 20, 35), (100, 20, 35)))
        fixture.claude_log(self.root, second,
                           fixture.assistant(second, "a", 2, 70), fixture.assistant(second, "a", 5, 70),
                           fixture.assistant(second, "b", 4, None),
                           fixture.assistant(third, "copied-original", 42, 100, model="not-owned"))
        fixture.claude_log(self.root, third, fixture.assistant(third, "c", 2, 0))
        fixture.rollout(ignored, fixture.header(ignored), fixture.model("do-not-count"),
                        fixture.event((50, 20, 10), (50, 20, 10)))
        self.terminal("parent-live", first, "codex")
        self.json(parent / ".coordinator.json", {"session_id": "parent-live"})
        self.terminal("domain-closed", second, "claude", closed=True)
        self.json(domain / ".termdeck.json", {"session_id": "domain-closed", "route": {"provider": "claude"}})
        self.json(domain / ".domain.json", {"session_id": second, "backend": "direct", "route": {"provider": "claude"}})
        turn = worker / ".turns/1"
        turn.mkdir(parents=True)
        for folder, name, session in [(worker, ".plan.json.agent.json", "expired"),
                                      (turn, ".follow-up.json.agent.json", "resumed"), (turn, ".final.agent.json", "expired")]:
            self.json(folder / name, {"session_id": session, "agent_session_id": first, "route": {"provider": "codex"}})
        self.json(turn / ".termdeck.json", {"session_id": "expired", "route": {"provider": "codex"}})
        self.json(independent / ".coordinator.json", {"session_id": "closed-other"})
        self.terminal("closed-other", third, "claude", closed=True)
        self.terminal("unrelated", ignored, "codex")
        self.json(other / ".coordinator.json", {"session_id": "parent-live"})
        default = self.get("usage", "parent")
        self.assertEqual((default["tasks"], default["threads"], default["coverage"]), (3, 2, "partial"))
        self.assertEqual(default["totals"]["total_tokens"], 225)
        self.assertEqual(default["totals"]["output_tokens"], 29)
        self.assertEqual(default["totals"]["cache_creation_tokens"], 40)
        self.assertEqual(default["totals"]["cache_events"], 2)
        self.assertEqual(default["totals"]["cache_percent"], 52.5)
        self.assertEqual(self.get("usage", "parent", slug=self.other.name)["coverage"], "unavailable")
        inclusive = self.get("usage", "parent", descendants="true")
        self.assertEqual((inclusive["tasks"], inclusive["threads"], inclusive["coverage"]), (5, 3, "partial"))
        self.assertEqual(inclusive["totals"]["total_tokens"], 257)
        self.assertAlmostEqual(inclusive["totals"]["cache_percent"], 105 / 230 * 100)
        insights = self.get("insights")
        self.assertEqual(insights["usage"], {key: value for key, value in inclusive.items()
                                             if key not in {"project", "task", "descendants"}})
        self.assertEqual(insights["tickets"], {"backlog": 1, "in_progress": 1, "done": 0, "blocked": 0})
        self.assertEqual(insights["managed_runs"], {"browser": 0, "code": 1, "domain": 1, "ops": 0, "reader": 1, "ux": 0})
        self.assertNotIn("do-not-count", str(insights))
        for row in [*inclusive["models"], *insights["usage"]["models"]]:
            self.assertIn("cost_usd", row, "the tree and Insights show estimated USD per model, as request usage does")
            self.assertTrue(row["cost_usd"] is None or row["cost_usd"] >= 0)

    def test_reset_subtracts_estimated_cost_and_never_guesses_from_an_old_baseline(self) -> None:
        row = {"provider": "codex", "model": "m", "cost_usd": 3.5, "events": 4, "cache_events": 0, "observed_events": {}}
        self.assertEqual(UsageReset.minus(row, {**row, "cost_usd": 1.25, "events": 1})["cost_usd"], 2.25)
        self.assertIsNone(UsageReset.minus(row, {"provider": "codex", "model": "m", "events": 1})["cost_usd"])
        self.assertIsNone(UsageReset.minus({**row, "cost_usd": None}, {**row, "cost_usd": 1.0})["cost_usd"])
        self.assertNotIn("cost_usd", UsageReset.minus({"role": "code", "events": 2, "cache_events": 0}, {"role": "code", "events": 1}))

    def test_reset_counts_only_usage_after_the_reset(self) -> None:
        parent = self.seed("parent")
        fixture = self.native
        thread = str(uuid4())
        path = fixture.rollout(thread, fixture.header(thread), fixture.model("codex-real"),
                               fixture.event((100, 20, 35), (100, 20, 35)))
        self.terminal("parent-live", thread, "codex")
        self.json(parent / ".coordinator.json", {"session_id": "parent-live"})
        self.assertEqual(self.get("usage", "parent")["totals"]["total_tokens"], 120)
        reply = self.client.post("/api/at/usage/reset", params={"project": self.root.name, "task": "parent"})
        self.assertEqual(reply.status_code, 200, reply.text)
        cleared = self.get("usage", "parent")
        self.assertEqual((cleared["totals"]["total_tokens"], cleared["totals"]["events"], cleared["models"]), (0, 0, []))
        self.assertTrue(cleared["reset_at"])
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(fixture.event((150, 30, 60), (50, 10, 25))) + "\n")
        later = self.get("usage", "parent")
        self.assertEqual((later["totals"]["total_tokens"], later["totals"]["input_tokens"], later["totals"]["events"]),
                         (60, 50, 1))
        self.assertEqual(later["models"][0]["model"], "codex-real")
        self.assertEqual(self.get("usage", "parent", descendants="true")["totals"]["total_tokens"], 60)

    def test_desktop_current_and_retired_generations_without_terminal(self) -> None:
        folder = self.seed("coordinator")
        ticket = Ticket(self.project, self.slug, folder.name, folder, "task", True, True, (self.root,))
        now = datetime.now(timezone.utc).isoformat()
        route = {"provider": "claude", "name": "assigned-not-used", "effort": "high"}
        current = Generation(session_id="currently-live", route=route, agent_session_id=str(uuid4()), created_at_est=now, bootstrap_since="fixture")
        retired = Generation(session_id="expired", route=route, agent_session_id=str(uuid4()), created_at_est=now, bootstrap_since="fixture")
        SessionBindings.write(ticket, Binding(root=str(self.root), id=folder.name, project=self.slug,
                                              current=current, retired=[retired]))
        for generation in (current, retired):
            thread = generation.agent_session_id
            self.native.claude_log(self.root, thread, self.native.assistant(thread, thread, 2, 10))
        self.assertEqual(self.get("usage", "coordinator")["totals"]["total_tokens"], 84)

    def test_empty_unavailable_measured_zero_and_bad_worker_bindings(self) -> None:
        empty = self.seed("empty")
        zero = self.seed("zero")
        task = self.seed("bad", "code", "done")
        thread = str(uuid4())
        fixture = self.native
        fixture.rollout(thread, fixture.header(thread), fixture.model("zero"), fixture.event((0, 0, 0), (0, 0, 0)))
        self.terminal("wrong-tree", thread, "codex", worktree="feature")
        self.terminal("wrong-cwd", thread, "codex", cwd=self.other)
        self.terminal("fork", thread, "codex", fork=str(uuid4()))
        self.terminal("right", thread, "codex")
        self.json(zero / ".coordinator.json", {"session_id": "right"})
        self.json(task / ".termdeck.json", {"session_id": "wrong-tree"})
        (task / ".coordinator.json").symlink_to(zero / ".coordinator.json")
        (empty / ".coordinator.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.get("usage", empty.name)["coverage"], "unavailable")
        (empty / ".coordinator.json").unlink()
        (task / ".plan.json.agent.json").write_text("{", encoding="utf-8")
        (task / ".final.agent.json").symlink_to(zero / ".coordinator.json")
        zero_result = self.get("usage", "zero")
        self.assertEqual((zero_result["coverage"], zero_result["totals"]["total_tokens"],
                          zero_result["totals"]["cache_percent"]), ("complete", 0, None))
        self.assertEqual(self.get("usage", empty.name)["coverage"], "empty")
        for terminal in ("wrong-tree", "wrong-cwd", "fork"):
            self.json(task / ".termdeck.json", {"session_id": terminal})
            bad = self.get("usage", "bad")
            self.assertEqual(bad["coverage"], "unavailable")
            self.assertIsNone(bad["totals"]["total_tokens"])
            self.assertIn("invalid_or_linked_receipt", bad["issues"])


if __name__ == "__main__":
    unittest.main()
