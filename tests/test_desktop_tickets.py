import asyncio
import fcntl
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient, Response

from agentoon.activity import Activity
from agentoon.board import Board
from agentoon.config import Route
from agentoon.deck import Deck
from agentoon.desktop.tickets import DoneScope, LifecycleRoutes, LifecycleSessions, TicketRoutes, install
from agentoon.providers import Providers
from agentoon.task_description import TaskDescription
from agentoon.work_tools import Question
from agentoon.workspace import Workspace
from termdeck.access_control import DirectAccessMiddleware, DirectAccessPolicy
from termdeck.config import TermdeckConfig
from termdeck.models import SessionRecord
from termdeck.project_registry import ProjectRegistry
from termdeck.session_manager import ManagedSession, TerminalSessionManager


class DesktopTicketsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="at-tickets-")
        self.addCleanup(temporary.cleanup)
        self.scratch = Path(temporary.name).resolve()
        self.root = self.scratch / "fixture-one"
        self.other = self.scratch / "fixture-two"
        self.manager = TerminalSessionManager.__new__(TerminalSessionManager)
        self.manager.registry = ProjectRegistry(self.scratch / "registered.json")
        self.manager._sessions = {}
        self.manager._closed_store = SimpleNamespace(load_all=lambda: [])
        for root in (self.root, self.other):
            root.mkdir()
            Workspace.initialize(root, legacy_tasks=True)
            self.manager.registry.add_project(root)
        self.slug = self.root.name
        self.project = Workspace(self.root, termdeck_port=8550)
        self.api = f"/api/at/tickets?project={self.slug}"
        self.prefs = f"/api/at/preferences?project={self.slug}"
        self.done = f"/api/at/tickets/done?project={self.slug}"
        self.preview = f"/api/at/tickets/done-preview?project={self.slug}"
        state = self.scratch / "desktop-state"
        state.mkdir()
        self.enterContext(patch.object(TermdeckConfig, "DATA_DIR", state))
        for name in ("north", "south"):
            domain = self.root / name
            domain.mkdir()
            (domain / "knowledge.md").write_text(f"{name} fixture domain\n", encoding="utf-8")
        app = FastAPI()
        self.server = SimpleNamespace(manager=self.manager, desktop_mode=False)
        self.policy = DirectAccessPolicy("", False)
        self.policy.allowed_hosts.add("fixture.invalid")
        self.server.access_control = self.policy
        self.server.settings_store = SimpleNamespace(load_shared=lambda: {})
        app.add_middleware(DirectAccessMiddleware, policy=self.policy)
        self.app = app
        install(app, self.server)
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app),
                                                             base_url="http://fixture.invalid"))
        self.enterContext(patch.object(Deck, "request", side_effect=AssertionError("Deck HTTP is forbidden")))
        self.enterContext(patch.object(Board, "snapshot", side_effect=AssertionError("Board snapshot is forbidden")))
        self.enterContext(patch.object(Providers, "direct", side_effect=AssertionError("Provider work is forbidden")))
        self.enterContext(patch.object(TerminalSessionManager, "session_summary",
                                       side_effect=AssertionError("Full session summaries are forbidden")))

    def seed(self, name: str, role: str = "task", status: str = "backlog", *,
             root: Path | None = None) -> Path:
        folder = (root or self.root) / name
        folder.mkdir(parents=True)
        plan = TaskDescription(status=status, title=folder.name + " original", points=4.5, priority=4,
                               impact=2, eta_date="2028-04-01", description="Original **goal**.\n",
                               requirements="- Do not rewrite requirements.\n")
        (folder / "task.yaml").write_text(plan.render_yaml(), encoding="utf-8")
        (folder / "agentoon.toml").write_text(f'kind = "{role}"\n', encoding="utf-8")
        return folder

    def terminal(self, session_id: str, project: str, *, dormant: bool = False,
                 worktree_id: str = "root") -> ManagedSession:
        record = SessionRecord(session_id, session_id, False, "codex", str(self.root), "codex",
                               None, "2026-12-16T12:00:00", "", project, worktree_id=worktree_id)
        session = ManagedSession(record)
        session.detached_live = not dormant
        session.lazy_start_pending = dormant
        session.agent_state.transcript_active = True
        session.processing_started_at = time.time() - 2
        self.manager._sessions[session_id] = session
        return session

    def bind(self, folder: Path, session: ManagedSession) -> Path:
        from agentoon.desktop.sessions import Binding, Bindings, Generation, Ticket

        record = session.record
        record.agent_session_id = "agent-" + record.session_id
        item_id = self.project.task_name(folder)
        ticket = Ticket(self.project, self.slug, item_id, folder, "task", True, True, (self.root,))
        generation = Generation(session_id=record.session_id, agent_session_id=record.agent_session_id,
                                route=Route(provider="codex", name="fixture-model", effort="high"),
                                created_at_est=record.created_at_est, bootstrap_since="")
        Bindings.write(ticket, Binding(root=str(self.root), project=self.slug, id=item_id, current=generation))
        return Bindings.path(ticket)

    async def desktop_rows(self) -> dict[str, dict[str, object]]:
        self.server.desktop_mode = True
        result = await self.client.get(self.api)
        self.assertEqual(result.status_code, 200, result.text)
        return {row["id"]: row["extra"] for row in result.json()["items"]}

    @staticmethod
    def completed(folder: Path, *, brief: bool = True) -> bytes:
        if brief:
            (folder / "task.md").write_text("Fixture assignment.\n", encoding="utf8")
        result = b'{ "answer": "Original completion", "memory": "" }\n'
        (folder / "result.json").write_bytes(result)
        return result

    async def preview_done(self, name: str) -> dict[str, object]:
        self.server.desktop_mode = True
        result = await self.client.post(self.preview, json={"id": name})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    async def confirm_done(self, preview: dict[str, object], note: str = "") -> Response:
        return await self.client.post(self.done, json={"id": preview["id"], "confirmation": preview["confirmation"],
                                                     "completion_note": note})

    def worker_receipt(self, folder: Path, session: ManagedSession) -> Path:
        from agentoon.work_tools import QuestionTerminal

        record = session.record
        record.agent_session_id = "agent-" + record.session_id
        path = folder / ".termdeck.json"
        path.write_text(json.dumps({"session_id": record.session_id, "route": {"provider": "codex"},
                                    "question_terminal": QuestionTerminal.from_native(record.to_dict(), self.root).model_dump()}))
        return path

    async def stop_fixture(self, name: str) -> bool:
        session = self.manager._sessions[name]
        self.assertTrue(session.running)
        session.detached_live = False
        return True

    async def test_done_idle_targets_preserve_result_and_roundtrip_manual_note(self) -> None:
        self.manager.stop_session = AsyncMock(side_effect=AssertionError("No terminal belongs to an idle fixture"))
        root = self.seed("tasks/root")
        child = self.seed("tasks/root/child")
        domain = self.seed("north/tasks/domain", role="domain")
        result = self.completed(root, brief=False)
        legacy = self.seed("tasks/legacy")
        (legacy / "task.yaml").unlink()
        (legacy / "task.md").write_text("Legacy assignment.\n")
        for task in ("root", "root/child", "north/tasks/domain", "legacy"):
            preview = await self.preview_done(task)
            self.assertEqual(preview["targets"], [])
            self.assertEqual((await self.confirm_done(preview, "Manual **completion**.")).status_code, 200)
        for folder in (root, child, domain, legacy):
            plan, _ = self.project.task_description(folder)
            self.assertEqual((plan.status, plan.completion_note), ("done", "Manual **completion**."))
        self.assertEqual((root / "result.json").read_bytes(), result)
        self.assertFalse((child / "result.json").exists())
        self.manager.stop_session.assert_not_awaited()

    async def test_done_preview_names_open_children_deepest_first(self) -> None:
        self.manager.stop_session = AsyncMock(side_effect=AssertionError("A preview never stops an agent"))
        root = self.seed("tasks/root")
        self.seed("tasks/root/child")
        self.seed("tasks/root/child/grand", role="code")
        self.seed("tasks/root/finished", status="done")
        self.seed("tasks/root/finished/inside")
        self.seed("tasks/sibling")
        preview = await self.preview_done("root")
        self.assertEqual([child["id"] for child in preview["children"]], ["root/child/grand", "root/child"])
        self.assertEqual(preview["children"][1]["title"], "child original")
        self.assertEqual((await self.preview_done("root/child/grand"))["children"], [])
        for child in preview["children"]:
            self.assertEqual((await self.confirm_done(await self.preview_done(child["id"]))).status_code, 200)
        self.assertEqual((await self.confirm_done(await self.preview_done("root"))).status_code, 200)
        self.assertEqual(self.project.task_description(root)[0].status, "done")
        self.assertEqual((await self.client.post(self.preview, json={"id": "root"})).status_code, 409)
        self.manager.stop_session.assert_not_awaited()

    async def test_done_stops_only_verified_owned_branch_and_preserves_evidence(self) -> None:
        root = self.seed("tasks/root")
        worker = self.seed("tasks/root/worker", role="code")
        domain = self.seed("tasks/root/domain", role="domain")
        nested = self.seed("tasks/root/domain/helper", role="ops")
        child = self.seed("tasks/root/child")
        other_worker = self.seed("tasks/root/child/worker", role="code")
        sibling = self.seed("tasks/sibling")
        for folder, name in ((root, "target"), (child, "other-plan"), (sibling, "sibling")):
            self.bind(folder, self.terminal(name, self.slug))
        paths = [self.worker_receipt(folder, self.terminal(name, self.slug))
                 for folder, name in ((worker, "code"), (domain, "domain"), (nested, "ops"),
                                      (other_worker, "other-code"))]
        marker = root / ".follow-up"
        marker.write_text("Keep this checkpoint")
        question = Question(token="fixture-only", question="Pending?", options=[], recommendation="", blocking=True)
        question.save(root)
        before = {path: path.read_bytes() for path in [*paths, marker, root / Question.filename]}
        self.terminal("unrelated", self.other.name).record.title = "worker original"
        self.manager.stop_session = AsyncMock(side_effect=self.stop_fixture)
        preview = await self.preview_done("root")
        self.assertEqual({target["task"] for target in preview["targets"]},
                         {"root", "root/worker", "root/domain", "root/domain/helper"})
        self.assertNotIn("agent_session_id", json.dumps(preview))
        self.manager.stop_session.assert_not_awaited()
        done = await self.confirm_done(preview)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual({call.args[0] for call in self.manager.stop_session.await_args_list}, {"target", "code", "domain", "ops"})
        self.assertEqual(self.manager.stop_session.await_count, 4)
        self.assertTrue(all(self.manager._sessions[name].running for name in ("sibling", "other-plan", "other-code", "unrelated")))
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertEqual((await self.desktop_rows())["root"]["status"], "done")
        for folder in (child, worker, domain, nested, other_worker):
            self.assertEqual(self.project.task_description(folder)[0].status, "backlog")

    async def test_scope_change_conflicting_receipt_and_partial_failure(self) -> None:
        root = self.seed("tasks/root")
        first = self.seed("tasks/root/first", role="reader")
        later = self.seed("tasks/root/later", role="code")
        self.worker_receipt(first, self.terminal("a", self.slug))
        path = self.worker_receipt(later, self.terminal("z", self.slug))
        old = self.completed(root, brief=False)
        preview = await self.preview_done("root")
        self.manager.stop_session = AsyncMock(side_effect=self.stop_fixture)
        self.manager._sessions["z"].record.cwd = str(self.other)
        self.assertEqual((await self.confirm_done(preview)).status_code, 409)
        self.manager.stop_session.assert_not_awaited()
        self.manager._sessions["z"].record.cwd = str(self.root)
        competing = self.seed("tasks/another", role="code") / path.name
        competing.write_bytes(path.read_bytes())
        self.assertEqual((await self.client.post(self.preview, json={"id": "root"})).status_code, 409)
        competing.unlink()

        async def become_unverified(sid: str) -> bool:
            result = await self.stop_fixture(sid)
            self.manager._sessions["z"].record.cwd = str(self.other)
            return result

        self.manager.stop_session.side_effect = become_unverified
        response = await self.confirm_done(await self.preview_done("root"))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("Some owned agents may already be stopped", response.text)
        self.manager.stop_session.assert_awaited_once_with("a")
        self.assertEqual(self.project.task_description(root)[0].status, "backlog")
        self.assertEqual((root / "result.json").read_bytes(), old)
        self.assertTrue(self.manager._sessions["z"].running)

    async def test_duplicate_confirm_and_stop_failure_do_not_repeat_or_save(self) -> None:
        folder = self.seed("tasks/root")
        self.bind(folder, self.terminal("owned", self.slug))
        started = asyncio.Event()
        release = asyncio.Event()

        async def refusing_stop(session_id: str) -> bool:
            self.assertEqual(session_id, "owned")
            started.set()
            await asyncio.wait_for(release.wait(), 2)
            return False

        self.manager.stop_session = AsyncMock(side_effect=refusing_stop)
        preview = await self.preview_done("root")
        first = asyncio.create_task(self.confirm_done(preview))
        try:
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual((await self.confirm_done(preview)).status_code, 409)
        finally:
            release.set()
        response = await first
        self.assertEqual(response.status_code, 409)
        self.assertIn("was not saved", response.text)
        self.assertEqual(self.project.task_description(folder)[0].status, "backlog")
        self.manager.stop_session.assert_awaited_once_with("owned")

    async def test_lifecycle_permissions_noncanonical_inflight_and_backlog(self) -> None:
        from agentoon.desktop.sessions import SessionRoutes

        root = self.seed("tasks/plan")
        self.seed("tasks/plan/worker", role="code")
        domain = self.seed("north/tasks/domain", role="domain", status="active")
        direct = self.seed("tasks/direct")
        self.seed("tasks/plan", root=self.other)
        (direct / ".run.json").write_text("{}")
        self.manager.stop_session = AsyncMock(side_effect=AssertionError("Invalid or metadata requests must not stop agents"))
        self.assertEqual((await self.client.post(self.preview, json={"id": "plan"})).status_code, 403)
        preview = await self.preview_done("plan")
        self.policy.read_only = True
        self.assertEqual((await self.confirm_done(preview)).status_code, 403)
        self.assertEqual((await self.client.post(self.preview, json={"id": "plan"})).status_code, 403)
        self.policy.read_only = False
        self.assertEqual((await self.client.post(self.preview, json={"id": "plan"},
                                               headers={"Origin": "https://elsewhere.invalid"})).status_code, 403)
        for name in (" plan", "tasks/plan", "plan/../direct", "direct"):
            reply = await self.client.post(self.preview, json={"id": name})
            self.assertEqual(reply.status_code, 422, (name, reply.text))
        self.assertEqual((await self.client.post(self.done, json={"id": "plan"})).status_code, 422)
        cross = await self.client.post(self.done.replace(self.slug, self.other.name),
                                       json={"id": "plan", "confirmation": preview["confirmation"]})
        self.assertEqual(cross.status_code, 409)
        routes = SessionRoutes(self.server)
        self.app.add_api_route("/api/at/sessions", routes.post, methods=["POST"])
        routes.mutating.add((str(self.root), "plan"))
        self.assertEqual((await self.confirm_done(preview)).status_code, 409)
        routes.mutating.clear()
        bound = self.bind(root, self.terminal("uncertain", self.slug))
        bound.with_suffix(".attempt").write_text('{"session":"other"}')
        self.assertEqual((await self.client.post(self.preview, json={"id": "plan"})).status_code, 409)
        changed = await self.client.patch(self.api, json={"id": "north/tasks/domain", "status": "backlog"})
        self.assertEqual(changed.status_code, 200, changed.text)
        plan, _ = self.project.task_description(domain)
        self.assertEqual((plan.status, plan.completion_note), ("backlog", None))
        self.assertEqual((await self.client.post(f"/api/at/tickets/archive?project={self.slug}", json={})).status_code, 404)
        self.manager.stop_session.assert_not_awaited()

    async def test_standalone_exact_pre_and_post_stop_checks(self) -> None:
        from agentoon.desktop.sessions import LegacyCoordinator, SessionRoutes

        self.server.desktop_mode = True
        self.manager.stop_session = AsyncMock(side_effect=AssertionError("Standalone stop cannot call the desktop manager"))
        folder = self.seed("tasks/linked")
        sid = "linked-terminal"
        (folder / ".coordinator.json").write_text(json.dumps({"session_id": sid}))
        standalone = self.scratch / "standalone"
        standalone.mkdir()
        record = self.terminal(sid, self.slug).record
        record.agent_session_id = "4af53710-6a81-4f11-9fde-3587810dac71"
        self.manager._sessions.clear()
        saved = record.to_dict()
        (standalone / "projects.json").write_text(json.dumps({self.slug: str(self.root)}))
        (standalone / "sessions.json").write_text(json.dumps([saved]))
        state = {"running": True, "correct": True, "confirm": False}
        posts: list[str] = []

        def receiver(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            self.assertEqual(str(request.url.copy_with(path="/")), "http://127.0.0.1:8530/")
            if path == "/api/projects":
                return httpx.Response(200, json=[{"name": self.slug, "root": str(self.root)}])
            if path == f"/api/sessions/{sid}/stop":
                posts.append(path)
                if state["confirm"]:
                    state["running"] = False
                return httpx.Response(200, json={**saved, "running": False})
            if path == f"/api/sessions/{sid}":
                return httpx.Response(200, json={**saved, "project": self.slug if state["correct"] else self.other.name,
                                                 "running": state["running"], "dormant": False,
                                                 "processing": True, "needs_attention": False})
            raise AssertionError(path)

        routes = SessionRoutes(self.server, standalone, httpx.MockTransport(receiver))
        self.app.add_api_route("/api/at/sessions", routes.post, methods=["POST"])
        with patch.object(LegacyCoordinator, "source", return_value=()):
            preview = await self.preview_done("linked")
            self.assertEqual(preview["targets"][0]["host"], "standalone")
            state["correct"] = False
            self.assertEqual((await self.confirm_done(preview)).status_code, 409)
            self.assertEqual(posts, [])
            state["correct"] = True
            failed = await self.confirm_done(await self.preview_done("linked"))
            self.assertEqual(failed.status_code, 409, failed.text)
            self.assertEqual(self.project.task_description(folder)[0].status, "backlog")
            self.assertEqual(len(posts), 1)
            state["confirm"] = True
            result = await self.confirm_done(await self.preview_done("linked"), "Stopped the linked coordinator.")
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(len(posts), 2)
        self.assertTrue((folder / ".coordinator.json").is_file())
        self.manager.stop_session.assert_not_awaited()

    async def test_locked_backlog_returns_conflict_without_stopping_or_changing_yaml(self) -> None:
        self.server.desktop_mode = True
        folder = self.seed("north/tasks/domain", role="domain", status="active")
        ticket = folder / "task.yaml"
        original = ticket.read_bytes()
        modified = ticket.stat().st_mtime_ns
        self.manager.stop_session = AsyncMock(side_effect=AssertionError("Backlog must not stop an agent"))
        body = {"id": "north/tasks/domain", "status": "backlog"}
        with (folder / ".state.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            denied = await self.client.patch(self.api, json=body)
            self.assertEqual(denied.status_code, 409, denied.text)
            self.assertEqual(denied.json()["detail"], LifecycleSessions.busy)
            self.assertEqual(ticket.read_bytes(), original)
            self.assertEqual(ticket.stat().st_mtime_ns, modified)
        self.assertEqual((await self.client.patch(self.api, json=body)).status_code, 200)
        self.assertEqual(self.project.task_description(folder)[0].status, "backlog")
        self.manager.stop_session.assert_not_awaited()

    async def test_standalone_rechecks_remote_generation_after_final_discovery(self) -> None:
        from agentoon.desktop.sessions import LegacyCoordinator, SessionRoutes

        folder = self.seed("tasks/linked")
        ticket = folder / "task.yaml"
        original = ticket.read_bytes()
        sid = "linked-terminal"
        marker = folder / ".coordinator.json"
        marker.write_text(json.dumps({"session_id": sid}), encoding="utf-8")
        standalone = self.scratch / "standalone"
        standalone.mkdir()
        record = self.terminal(sid, self.slug).record
        record.agent_session_id = "4af53710-6a81-4f11-9fde-3587810dac71"
        saved = record.to_dict()
        self.manager._sessions.clear()
        self.manager.stop_session = AsyncMock(side_effect=AssertionError("Standalone stop must not use the desktop manager"))
        (standalone / "projects.json").write_text(json.dumps({self.slug: str(self.root)}), encoding="utf-8")
        (standalone / "sessions.json").write_text(json.dumps([saved]), encoding="utf-8")
        events: list[str] = []
        discoveries = 0
        response = {**saved, "running": True, "dormant": False, "processing": False, "needs_attention": False}

        def receiver(request: httpx.Request) -> httpx.Response:
            self.assertEqual(str(request.url.copy_with(path="/")), "http://127.0.0.1:8530/")
            if request.url.path == "/api/projects":
                return httpx.Response(200, json=[{"name": self.slug, "root": str(self.root)}])
            if request.url.path == f"/api/sessions/{sid}":
                events.append("remote read")
                return httpx.Response(200, json=response)
            if request.url.path == f"/api/sessions/{sid}/stop":
                events.append("stop")
                return httpx.Response(409)
            raise AssertionError(request.url)

        original_discover = LifecycleRoutes.discover

        def discover(routes: LifecycleRoutes, project: str, name: str,
                     reserved: frozenset[tuple[str, str]]) -> DoneScope:
            nonlocal discoveries
            plan = original_discover(routes, project, name, reserved)
            discoveries += 1
            events.append("discover")
            if discoveries == 3:
                response.update(agent_session_id="e69dbcbf-d8d4-43c1-b2b7-699cbf850cb8")
            return plan

        routes = SessionRoutes(self.server, standalone, httpx.MockTransport(receiver))
        self.app.add_api_route("/api/at/sessions", routes.post, methods=["POST"])
        with patch.object(LegacyCoordinator, "source", return_value=()):
            preview = await self.preview_done("linked")
            self.assertEqual(len(preview["targets"]), 1)
            events.clear()
            with patch.object(LifecycleRoutes, "discover", discover):
                rejected = await self.confirm_done(preview)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(events, ["discover", "remote read"] * 3)
        self.assertEqual(ticket.read_bytes(), original)
        self.manager.stop_session.assert_not_awaited()

    async def test_desktop_uses_current_coordinator_instead_of_legacy_sources(self) -> None:
        plan = self.seed("tasks/plan")
        worker = self.seed("tasks/plan/run", role="code")
        (plan / ".coordinator.json").write_text('{"session_id":"legacy-plan"}', encoding="utf-8")
        (plan / ".termdeck.json").write_text('{"session_id":"prior-delegation"}', encoding="utf-8")
        (worker / ".termdeck.json").write_text('{"session_id":"worker-terminal"}', encoding="utf-8")
        self.terminal("legacy-plan", self.slug)
        self.terminal("prior-delegation", self.slug)
        self.terminal("worker-terminal", self.slug)
        self.bind(plan, self.terminal("current-plan", self.slug))

        rows = await self.desktop_rows()
        self.assertEqual(rows["plan"]["coordinator"], "current-plan")
        self.assertEqual(rows["plan"]["agent_terminal"], "prior-delegation")
        self.assertTrue(rows["plan"]["is_live"])
        self.assertEqual(Activity(plan).read()["sample"]["session"], "current-plan")
        self.assertTrue(rows["plan/run"]["is_live"])
        self.assertEqual(rows["plan/run"]["agent_terminal"], "worker-terminal")

    async def test_session_owners_map_current_earlier_and_worker_sessions_to_their_request(self) -> None:
        from agentoon.desktop.sessions import Binding, Bindings, Generation

        plan = self.seed("tasks/plan")
        worker = self.seed("tasks/plan/run", role="code")
        (worker / ".termdeck.json").write_text('{"session_id":"worker-terminal"}', encoding="utf-8")
        self.terminal("worker-terminal", self.slug)
        path = self.bind(plan, self.terminal("current-plan", self.slug))
        binding = Binding.model_validate_json(path.read_bytes())
        earlier = Generation(session_id="earlier-plan", agent_session_id="agent-earlier-plan",
                             route=Route(provider="claude", name="fixture-model", effort="high"),
                             created_at_est="2026-12-15T09:00:00", bootstrap_since="")
        Bindings.atomic_write(path, binding.model_copy(update={"retired": [earlier]}).model_dump_json())
        elsewhere = self.seed("tasks/elsewhere", root=self.other)
        from agentoon.desktop.sessions import Ticket
        other = Workspace(self.other, termdeck_port=8550)
        ticket = Ticket(other, self.other.name, "elsewhere", elsewhere, "task", True, True, (self.other,))
        Bindings.write(ticket, Binding(root=str(self.other), project=self.other.name, id="elsewhere", current=earlier.model_copy(
            update={"session_id": "other-project", "agent_session_id": "agent-other-project"})))
        self.server.desktop_mode = True

        result = await self.client.get(f"/api/at/tickets/sessions?project={self.slug}")

        self.assertEqual(result.status_code, 200, result.text)
        owners = result.json()["owners"]
        self.assertEqual({key: owners.get(key) for key in (
            "current-plan", "codex:agent-current-plan", "earlier-plan", "claude:agent-earlier-plan", "worker-terminal")}, {
            "current-plan": "plan", "codex:agent-current-plan": "plan", "earlier-plan": "plan",
            "claude:agent-earlier-plan": "plan", "worker-terminal": "plan/run"})
        self.assertFalse({"other-project", "claude:agent-other-project"} & owners.keys())

    async def test_invalid_binding_does_not_hide_other_tickets_or_use_old_session(self) -> None:
        broken = self.seed("tasks/broken")
        unbound = self.seed("tasks/unbound")
        healthy = self.seed("tasks/healthy")
        for folder in (broken, unbound):
            legacy = "old-" + folder.name
            (folder / ".coordinator.json").write_text(json.dumps({"session_id": legacy}), encoding="utf-8")
            self.terminal(legacy, self.slug)
        stale = self.terminal("broken-generation", self.slug)
        (broken / ".termdeck.json").write_text('{"session_id":"broken-generation"}', encoding="utf-8")
        self.bind(broken, stale).write_text("not a binding", encoding="utf-8")
        self.bind(healthy, self.terminal("current-healthy", self.slug))
        (broken / Activity.filename).write_text('{"active_seconds":73}', encoding="utf-8")

        rows = await self.desktop_rows()
        for name in ("broken", "unbound"):
            self.assertNotIn("coordinator", rows[name])
            self.assertFalse(rows[name]["is_live"])
        self.assertEqual(rows["broken"]["active_seconds"], 73)
        self.assertTrue(rows["healthy"]["is_live"])
        self.assertEqual(rows["healthy"]["coordinator"], "current-healthy")

    async def test_missing_sessions_plugin_keeps_legacy_coordinator(self) -> None:
        plan = self.seed("tasks/plan")
        (plan / ".coordinator.json").write_text('{"session_id":"legacy-plan"}', encoding="utf-8")
        self.terminal("legacy-plan", self.slug)
        with patch.dict(sys.modules, {"agentoon.desktop.sessions": None}):
            rows = await self.desktop_rows()
        self.assertEqual(rows["plan"]["coordinator"], "legacy-plan")
        self.assertTrue(rows["plan"]["is_live"])

    async def test_sessions_dependency_error_is_not_treated_as_absent_plugin(self) -> None:
        self.seed("tasks/plan")
        failure = ModuleNotFoundError("missing fixture dependency", name="fixture_dependency")
        with patch("agentoon.desktop.tickets.import_module", side_effect=failure):
            with self.assertRaises(ModuleNotFoundError) as error:
                await self.desktop_rows()
        self.assertIs(error.exception, failure)

    async def test_project_activity_and_descendant_counts(self) -> None:
        parent = self.seed("north/tasks/parent")
        self.seed("north/tasks/parent/phase", status="done")
        self.seed("north/tasks/parent/phase/leaf")
        domain = self.seed("north/tasks/parent/domain", role="domain", status="done")
        for role in ("code", "ops", "reader"):
            worker = self.seed(f"north/tasks/parent/{role}", role=role, status="done")
            (worker / ".termdeck.json").write_text(json.dumps({"session_id": role + "-fixture"}), encoding="utf-8")
        for folder in (domain, parent / "code"):
            (folder / ".final.agent.json").write_text(
                '{"agent_session_id":"saved-provider-session","route":{"provider":"codex"}}', encoding="utf-8")
        (parent / ".coordinator.json").write_text('{"session_id":"matched-fixture"}', encoding="utf-8")
        self.terminal("matched-fixture", self.slug)
        self.terminal("ops-fixture", self.other.name)
        self.terminal("reader-fixture", self.slug, dormant=True)
        wrong_worktree = self.terminal("code-fixture", self.slug, worktree_id="elsewhere")
        (parent / "ops" / Activity.filename).write_text('{"active_seconds":73}', encoding="utf-8")
        original = (parent / "ops" / "task.yaml").read_bytes()

        result = await self.client.get(self.api)
        self.assertEqual(result.status_code, 200, result.text)
        payload = result.json()
        self.assertEqual(payload["domains"], ["north", "south"])
        items = {item["id"].split("/")[-1]: item for item in payload["items"]}
        self.assertEqual(items["phase"]["parent_id"], "north/tasks/parent")
        counts = [(items[key]["extra"]["done_count"], items[key]["extra"]["total_count"])
                  for key in ["parent", "phase", "leaf", "domain"]]
        self.assertEqual(counts, [(5, 6), (0, 1), (0, 1), (1, 1)])
        self.assertTrue(items["parent"]["extra"]["is_live"])
        self.assertTrue(items["domain"]["extra"]["has_history"])
        self.assertTrue(items["code"]["extra"]["has_history"])
        for role in ("code", "ops", "reader"):
            item = items[role]
            self.assertEqual(item["extra"]["kind"], role)
            self.assertEqual(item["extra"]["agent_terminal"], role + "-fixture")
            self.assertNotIn("execution_only", item["extra"])
            self.assertFalse(item["extra"]["is_live"])
            self.assertIn("priority_level", item)
        self.assertEqual(items["ops"]["extra"]["active_seconds"], 73)
        self.assertEqual((parent / "ops" / "task.yaml").read_bytes(), original)
        wrong_worktree.record.worktree_id = "root"
        wrong_worktree.cli_title = "[ ! ] Action Required"
        result = await self.client.get(self.api)
        coder = next(item for item in result.json()["items"] if item["id"].endswith("/code"))
        self.assertFalse(coder["extra"]["is_live"])

    async def test_create_and_edit_plans_without_overwriting_legacy_metadata(self) -> None:
        old = self.seed("north/tasks/legacy")
        legacy_file = old / "task.yaml"
        goal = "    literal block\n\n- Two\n"
        created = await self.client.post(self.api, json={"description": "New root", "goal": goal})
        self.assertEqual((created.status_code, created.json()), (201, {"id": ".oo/requests/new-root"}))
        plan, _ = self.project.task_description(self.root / ".oo/requests" / "new-root")
        self.assertEqual((plan.priority, plan.impact, plan.size), (3, 3, "M"))
        self.assertEqual(plan.description, goal)

        child = await self.client.post(self.api, json={"description": "Cross domain", "goal": "**Check**",
                                                      "parent": "north/tasks/legacy", "owner": "south"})
        self.assertEqual((child.status_code, child.json()), (201, {"id": "south/.oo/requests/cross-domain"}))
        child_file = self.root / "south/.oo/requests/cross-domain"
        self.assertEqual(self.project.requester(child_file), old)
        self.assertEqual(self.project.task_ownership(child_file), ("task", ["south"]))
        old_id = "north/tasks/legacy"
        estimates = {"id": old_id, "priority_level": 2, "impact": 5, "size": "S", "eta_date": "2027-04-03"}
        self.assertEqual((await self.client.patch(self.api, json=estimates)).status_code, 200)
        markdown = {"id": old_id, "field": "summary", "previous": "Original **goal**.\n",
                    "markdown": "  Updated **goal**.\n"}
        self.assertEqual((await self.client.patch(self.api, json=markdown)).status_code, 200)
        stale = await self.client.patch(self.api, json=markdown)
        self.assertEqual(stale.status_code, 409, stale.text)
        plan = TaskDescription.parse_yaml(legacy_file.read_text(), legacy_file)
        self.assertEqual((plan.title, plan.points), ("legacy original", 4.5))
        self.assertEqual((plan.priority, plan.impact, plan.size, plan.eta_date), (2, 5, "S", "2027-04-03"))
        self.assertEqual((plan.description, plan.requirements), (markdown["markdown"], "- Do not rewrite requirements.\n"))
        self.assertEqual((await self.client.patch(self.api, json={"id": old_id, "eta_date": None})).status_code, 200)
        self.assertIsNone(self.project.task_description(old)[0].eta_date)

    async def test_guards_and_project_local_preferences(self) -> None:
        self.seed("tasks/root")
        worker = self.seed("tasks/root/execution", role="code")
        done = self.seed("tasks/finished", status="done")
        self.seed("tasks/finished", root=self.other)
        domain = self.seed("tasks/root/owner", role="domain")
        for folder in (worker, domain):
            name = "root/" + folder.name
            sized = await self.client.patch(self.api, json={"id": name, "size": "XL"})
            self.assertEqual(sized.status_code, 200, sized.text)
            for fields in ({"title": "No"}, {"status": "blocked"}, {"field": "summary", "previous": "", "markdown": "No"}):
                denied = await self.client.patch(self.api, json={"id": name, **fields})
                self.assertEqual(denied.status_code, 422, denied.text)
        self.assertEqual(self.project.task_description(worker)[0].size, "XL")
        for fields in ({"title": "No"}, {"status": "blocked"}, {"field": "summary", "previous": "", "markdown": "No"}):
            denied = await self.client.patch(self.api, json={"id": "finished", **fields})
            self.assertEqual(denied.status_code, 422, denied.text)
            self.assertNotIn(str(done), denied.text)
        self.assertEqual((await self.client.patch(self.api, json={"id": "root", "status": "blocked"})).status_code, 200)
        self.assertEqual((await self.client.patch(self.api, json={"id": "root", "status": "done"})).status_code, 422)
        for params in ("", "?project=missing", f"?project={self.slug}&project={self.other.name}"):
            self.assertIn((await self.client.get("/api/at/tickets" + params)).status_code, (400, 404))
        self.assertEqual((await self.client.patch(self.api, json={"id": "tasks/root", "size": "XL"})).status_code, 422)

        board = Board(self.project, 8550)
        board.merge_preferences({"sort": "active", "activeOnly": ["root"]})
        second_prefs = self.prefs.replace(self.slug, self.other.name)
        first = ["finished", "root"]
        second = ["finished"]
        for url, order in ((self.prefs, first), (second_prefs, second)):
            result = await self.client.patch(url, json={"order": order})
            self.assertEqual((result.status_code, result.json()), (200, {"order": order}))
        self.assertEqual((await self.client.get(self.api)).json()["preferences"], {"order": first})
        self.assertEqual((await self.client.get(self.api.replace(self.slug, self.other.name))).json()["preferences"],
                         {"order": second})
        for invalid in ({"order": ["root", "root"]}, {"order": ["tasks/root"]}, {"order": [], "sort": "ei"}):
            self.assertEqual((await self.client.patch(self.prefs, json=invalid)).status_code, 422)
        self.assertEqual((await self.client.patch(self.prefs, json={"order": []})).json(), {"order": []})
        self.assertEqual((board.preferences().sort, board.preferences().activeOnly), ("active", ["root"]))

    async def test_read_legacy_description_and_redact_question_binding(self) -> None:
        folder = self.root / "tasks" / "legacy"
        folder.mkdir()
        description = '+++\nstatus = "backlog"\npoints = 4.5\ntitle = "Old Markdown"\n+++\n\nOriginal goal\n'
        (folder / "desc.md").write_text(description, encoding="utf-8")
        Question(token="fixture-only-question-token", question="Choose an option.", options=["A", "B"],
                 recommendation="A", blocking=True).save(folder)
        response = await self.client.get(self.api)
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["items"][0]
        self.assertEqual((item["title"], item["summary"], item["effort"]), ("Old Markdown", "Original goal", 4.5))
        self.assertEqual(item["extra"]["question"]["question"], "Choose an option.")
        self.assertNotIn("fixture-only-question-token", response.text)
        self.assertFalse((folder / "task.yaml").exists())
        self.assertEqual((folder / "desc.md").read_text(), description)

    async def test_poll_coalescing_and_write_invalidation(self) -> None:
        self.seed("tasks/root")
        reading = threading.Event()
        release = threading.Event()
        response = TicketRoutes.response

        def delayed(*args: object) -> object:
            result = response(*args)
            if not reading.is_set():
                reading.set()
                if not release.wait(timeout=5):
                    raise AssertionError("Fixture snapshot was not released")
            return result

        with patch.object(TicketRoutes, "response", side_effect=delayed) as snapshot:
            first = asyncio.create_task(self.client.get(self.api))
            self.assertTrue(await asyncio.to_thread(reading.wait, 2))
            second = asyncio.create_task(self.client.get(self.api))
            try:
                await asyncio.sleep(0)
                result = await self.client.patch(self.api, json={"id": "root", "impact": 5})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(snapshot.call_count, 1)
            finally:
                release.set()
            for result in await asyncio.gather(first, second):
                self.assertEqual(result.json()["items"][0]["impact"], 5)
            self.assertEqual(snapshot.call_count, 2)
