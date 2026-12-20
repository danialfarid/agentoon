from __future__ import annotations

import asyncio
import fcntl
import json
import shlex
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient, ConnectError, MockTransport, Request, Response

from agentoon.completion import Completion
from agentoon.coordinator import Coordinator, OpeningWorkspace
from agentoon.desktop.sessions import Bindings, LegacyCoordinator, SessionLookup, install, resolve_session
from agentoon.work_tools import QuestionTerminal
from agentoon.task_description import TaskDescription
from agentoon.workspace import Workspace
from termdeck.agents import agent_cli
from termdeck.config import TermdeckConfig
from termdeck.platform_paths import PlatformPaths
from termdeck.models import SessionRecord
from termdeck.server import CreateSessionRequest, RestartSessionRequest, SubmitPromptRequest, TermdeckServer
from termdeck.session_manager import ManagedSession, TerminalSessionManager

from termdeck.transcript_service import TranscriptService
from termdeck.transcript_turns import TurnBuilder

TRASH = Path("/Volumes/T1/data/trash")


class NativeFixture:
    def __init__(self, roots: dict[str, Path]) -> None:
        self.desktop_mode: bool = True
        self.roots: dict[str, Path] = roots
        self.live: dict[str, ManagedSession] = {}
        self.closed: list[dict[str, Any]] = []
        self.manager: Mock = Mock(_sessions=self.live)
        self.manager.registry.root_for.side_effect = lambda slug: str(roots[slug]) if slug in roots else None
        self.manager._processing_state.side_effect = lambda ms: bool(ms.agent_state.fixture_busy)
        self.manager.list_closed_sessions.side_effect = lambda project: list(self.closed)
        self.manager.reopen_closed_session.side_effect = self.reopen
        self.transcripts: Mock = Mock()
        self.transcripts.source_path.side_effect = lambda provider, cwd, sid: Path(cwd) / sid
        self.transcripts.history_page.return_value = {"turns": [{"role": "assistant", "text": "fixture history"}],
                                                     "before": 10, "has_more": True}
        self._list_agent_models: AsyncMock = AsyncMock(return_value={"models": [
            {"id": "model", "reasoning_efforts": [{"value": "high"}, {"value": "medium"}]},
            {"id": "better", "reasoning_efforts": [{"value": "high"}]},
        ]})
        self._create_session: AsyncMock = AsyncMock(side_effect=self.create)
        self._submit_prompt: AsyncMock = AsyncMock(side_effect=self.submit)
        self._restart_session: AsyncMock = AsyncMock(side_effect=self.restart)
        self._delete_session: AsyncMock = AsyncMock(side_effect=self.close)
        self._broadcast_project_state_snapshot: Mock = Mock()
        self._parse_since = TermdeckServer._parse_since
        self._recent_assistant_turns = Mock(return_value=[{"text": "bootstrap done"}])
        self.entered: asyncio.Event = asyncio.Event()
        self.release: asyncio.Event = asyncio.Event()
        self.delay: bool = False
        self.retirement_failure: str | None = None
        self.delivery: str = "confirmed"

    def native(self, sid: str, project: str, *, provider: str = "codex", cwd: Path | None = None,
               provider_id: str | None = None, worktree: str = "root") -> ManagedSession:
        ms = ManagedSession(SessionRecord(
            session_id=sid, title="Identical title", title_user_set=True, command=provider,
            cwd=str(cwd or self.roots[project]), agent_kind=provider, agent_session_id=provider_id or "agent-" + sid,
            created_at_est="2026-12-16T11:00:00", draft="", project=project, worktree_id=worktree))
        ms.agent_state = Mock(fixture_busy=False)
        ms.detached_live = True
        self.live[sid] = ms
        return ms

    async def create(self, request: CreateSessionRequest) -> dict[str, object]:
        sid = f"s{self._create_session.call_count}"
        ms = self.native(sid, request.project, provider=request.model, cwd=Path(request.cwd), worktree=request.worktree_id)
        agent = agent_cli(request.model)
        base = agent.build_command(request.permission, request.model_name, "", None)
        options = shlex.split(request.additional_args)
        if request.disable_effects:
            options.extend(agent.disable_effect_arguments())
        ms.record.command = shlex.join([*shlex.split(base), *options])
        return ms.record.to_dict()

    def reopen(self, sid: str, *, exact_resume_command: str) -> ManagedSession:
        row = next(row for row in self.closed if row["session_id"] == sid)
        self.closed.remove(row)
        ms = ManagedSession(SessionRecord.from_dict(row))
        ms.record.command = exact_resume_command
        ms.detached_live = True
        ms.agent_state = Mock(fixture_busy=False)
        self.live[sid] = ms
        return ms

    async def submit(self, sid: str, request: SubmitPromptRequest) -> dict[str, object]:
        assert sid in self.live
        if self.delay:
            self.entered.set()
            await asyncio.wait_for(self.release.wait(), timeout=3)
        return {"delivery": self.delivery, "prompt_submitted": self.delivery != "failed", "queued": False,
                "since": "2026-12-16T16:00:00Z~0123456789ab"}

    async def restart(self, sid: str, request: RestartSessionRequest) -> dict[str, object]:
        ms = self.live[sid]
        ms.detached_live = True
        ms.lazy_start_pending = False
        return ms.record.to_dict()

    async def close(self, sid: str) -> dict[str, object]:
        if self.retirement_failure == sid:
            raise HTTPException(409, "close fixture failure")
        self.closed.append({**self.live.pop(sid).record.to_dict(), "closed_at_est": "2026-12-16T11:04:00"})
        return {"deleted": sid}


@unittest.skipUnless(TRASH.is_dir(), "desktop fixture scratch is unavailable")
class DesktopSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=TRASH, prefix="task-session-fixture-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.state = self.base / "isolated"
        self.state.mkdir()
        self.standalone = self.base / "standalone"
        self.standalone.mkdir()
        home = self.base / "home"
        home.mkdir()
        self.addCleanup(patch.stopall)
        patch.object(Path, "home", return_value=home).start()
        patch.object(PlatformPaths, "default_data_dir", return_value=self.standalone).start()
        patch.object(TermdeckConfig, "DATA_DIR", self.state).start()
        patch.object(Workspace, "directory", return_value={"available": {"codex:model": ["high"]}}).start()
        self.desktop_source = patch.object(SessionLookup, "verify_desktop_source", autospec=True).start()
        self.native_activity = patch.object(agent_cli("codex"), "activity_detail",
                                            return_value={"main": True, "subagents": 2, "background_jobs": 1}).start()
        self.roots = {slug: self.base / slug for slug in ("alpha", "beta")}
        self.workspaces = {}
        for slug, root in self.roots.items():
            root.mkdir()
            Workspace.initialize(root, legacy_tasks=True)
            self.workspaces[slug] = Workspace(root)
            for task_id in ("parent", "parent/leaf", "other", "other/leaf"):
                self.task(slug, task_id)
        self.server = NativeFixture(self.roots)
        self.bridge_calls: list[tuple[str, str, object]] = []
        self.live_legacy: dict[str, Any] | None = None
        self.live_projects: list[dict[str, str]] = [{"name": "alpha", "root": str(self.roots["alpha"])}]
        self.bridge_reply: dict[str, object] | None = None
        self.bridge_hook = None
        self.bridge_entered = asyncio.Event()
        self.bridge_release: asyncio.Event | None = None
        app = FastAPI()
        install(app, self.server, standalone_data_dir=self.standalone,
                standalone_transport=MockTransport(self.bridge_request))
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture")
        self.addAsyncCleanup(self.client.aclose)

    async def bridge_request(self, request: Request) -> Response:
        self.assertEqual((request.url.scheme, request.url.host, request.url.port), ("http", "127.0.0.1", 8530))
        self.assertNotIn("authorization", request.headers)
        self.assertNotIn("cookie", request.headers)
        payload = json.loads(request.content) if request.content else None
        self.bridge_calls.append((request.method, request.url.path, payload))
        if self.bridge_hook and (reply := self.bridge_hook(request)) is not None:
            return reply
        if request.method == "GET" and request.url.path == "/api/projects":
            return Response(200, json=self.live_projects, headers={"Set-Cookie": "fixture=inert; Path=/"})
        if request.method == "GET" and request.url.path == "/api/closed":
            closed = self.standalone / "closed_sessions.json"
            return Response(200, json=json.loads(closed.read_text()) if closed.exists() else [])
        if self.live_legacy is None:
            raise ConnectError("Fixture standalone is offline", request=request)
        if request.method == "GET" and request.url.path == "/api/sessions/legacy-terminal":
            return Response(200, json=self.live_legacy, headers={"Set-Cookie": "fixture=inert; Path=/"})
        if request.method == "POST" and request.url.path == "/api/sessions/legacy-terminal/prompt":
            if self.bridge_release is not None:
                self.bridge_entered.set()
                await asyncio.wait_for(self.bridge_release.wait(), timeout=2)
            return Response(200, json=self.bridge_reply or {
                "session": self.live_legacy, "delivery": "confirmed", "prompt_submitted": True, "queued": False,
            })
        self.fail(f"Unexpected bridge request: {request.method} {request.url.path}")

    def task(self, project: str, id: str, kind: str = "task", packages: list[str] | None = None) -> Path:
        workspace = self.workspaces[project]
        folder = workspace.root / "tasks" / id
        folder.mkdir()
        config = f'kind = "{kind}"\n' + (f'packages = {json.dumps(packages)}\n' if packages else "")
        (folder / "agentoon.toml").write_text(config)
        (folder / "task.md").write_text("Fixture goal\n")
        (folder / "task.yaml").write_text(TaskDescription(status="backlog", title="Identical title", description="Fixture goal").render_yaml())
        return folder

    async def get(self, id: str = "parent/leaf", project: str = "alpha") -> Any:
        return await self.client.get("/api/at/sessions", params={"project": project, "id": id})

    async def act(self, action: str = "play", expected: str | None = None, project: str = "alpha",
                  id: str = "parent/leaf", **settings: object) -> Any:
        if action == "renew" and not settings.get("retry_retirement"):
            settings.setdefault("first_message", "Investigate the latest request")
        if action != "play" and "lifecycle_token" not in settings:
            status = (await self.get(id, project)).json()
            if cap := status.get("lifecycle"):
                settings["lifecycle_token"] = cap["token"]
        return await self.client.post("/api/at/sessions", params={"project": project},
                                      json={"id": id, "action": action, "expected_session_id": expected, **settings})

    async def play(self, **scope: str) -> str:
        response = await self.act(model="codex:model", effort="high", **scope)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["binding"]

    async def test_new_coordinator_starts_with_the_chosen_permission(self) -> None:
        refused = await self.act(model="codex:model", effort="high", permission="accept-edits")
        self.assertEqual(refused.status_code, 422, refused.text)
        self.server._create_session.assert_not_awaited()
        started = await self.act(model="codex:model", effort="high", permission="full-access")
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(self.server._create_session.call_args.args[0].permission, "full-access")
        default = await self.act(model="codex:model", effort="high", id="other/leaf")
        self.assertEqual(default.status_code, 200, default.text)
        self.assertEqual(self.server._create_session.call_args.args[0].permission, "workspace-write")

    async def test_scoped_read_canonical_identity_and_no_legacy_adoption(self) -> None:
        legacy = self.roots["alpha"] / "tasks/parent/.coordinator.json"
        legacy.write_text('{"session_id":"legacy"}')
        self.server.native("legacy", "alpha")
        before = legacy.read_bytes()
        self.assertTrue((await self.get()).json()["fresh"])
        self.assertEqual((await self.get("parent")).json()["state"], "unavailable")
        self.assertEqual(list(self.state.iterdir()), [])
        self.assertIsNone(resolve_session(self.server, "alpha", "parent/leaf"))
        for invalid in ("tasks/parent/leaf", "parent//leaf", "parent/../leaf", "archive/leaf", " parent/leaf"):
            self.assertNotEqual((await self.get(invalid)).status_code, 200, invalid)
        self.assertEqual((await self.get("leaf")).status_code, 404)
        self.assertEqual((await self.get(project="missing")).status_code, 404)
        a = await self.play()
        b = await self.play(id="other/leaf")
        c = await self.play(project="beta")
        self.assertEqual(len({a, b, c}), 3)
        self.assertEqual(resolve_session(self.server, "alpha", "parent/leaf"), a)
        self.assertEqual(resolve_session(self.server, "alpha", "other/leaf"), b)
        self.assertEqual(resolve_session(self.server, "beta", "parent/leaf"), c)
        self.assertEqual(legacy.read_bytes(), before)
        request = self.server._create_session.call_args.args[0]
        self.assertEqual((request.project, request.worktree_id, request.cwd, request.session_ref, request.origin_session),
                         ("beta", "root", str(self.roots["beta"]), "", ""))
        self.assertIn("check_for_update_on_startup=false", shlex.split(request.additional_args))
        self.assertIn('model_reasoning_effort="high"', shlex.split(request.additional_args))
        self.assertIn("--interactive", request.additional_args)
        bootstrap = self.server._submit_prompt.call_args.args[1].text
        self.assertEqual(bootstrap, "Fixture goal")
        self.assertIn("agentoon.coordinator", Coordinator.launch_command("codex " + request.additional_args))
        self.assertFalse((self.roots["beta"] / "tasks/parent/leaf/.coordinator.json").exists())

    async def test_stale_concurrent_play_exact_resume_and_restart_settings(self) -> None:
        self.server.delay = True
        first = asyncio.create_task(self.act(model="codex:model", effort="high"))
        await asyncio.wait_for(self.server.entered.wait(), timeout=2)
        self.assertEqual((await self.get()).json()["state"], "unavailable")
        self.assertEqual((await self.act(model="codex:model", effort="high")).status_code, 409)
        self.server.release.set()
        sid = (await first).json()["binding"]
        self.assertEqual((await self.act()).status_code, 409)
        self.assertEqual((await self.act(expected=sid)).json()["binding"], sid)
        self.server._restart_session.assert_not_awaited()
        ms = self.server.live[sid]
        ms.detached_live = False
        ms.lazy_start_pending = True
        self.assertEqual((await self.get()).json()["state"], "dormant")
        self.assertIsNone(resolve_session(self.server, "alpha", "parent/leaf"))
        self.server._restart_session.assert_not_awaited()
        self.assertEqual((await self.act(expected=sid)).json()["state"], "running")
        self.server._restart_session.assert_awaited_once()
        self.assertEqual((await self.act("restart", sid, model="claude:better", effort="high")).status_code, 422)
        self.assertEqual((await self.act("restart", sid, additional_args="--resume other")).status_code, 422)
        response = await self.act("restart", sid, model="codex:better", effort="high")
        self.assertEqual(response.json()["binding"], sid, response.text)
        self.assertEqual(ms.record.agent_session_id, f"agent-{sid}")
        request = self.server._restart_session.call_args.kwargs["request"]
        self.assertEqual(request.model_name, "better")
        self.assertEqual(shlex.split(request.additional_args), ["-c", 'model_reasoning_effort="high"'])
        manager = object.__new__(TerminalSessionManager)
        ms.record.command = "codex --model model -c check_for_update_on_startup=false -c mcp_servers.fixture.required=true"
        manager._set_start_model(ms.record, request.model_name)
        refreshed = manager.append_additional_start_arguments(ms.record.command, request.additional_args)
        self.assertIn("mcp_servers.fixture.required=true", refreshed)
        self.assertIn("check_for_update_on_startup=false", refreshed)
        self.assertEqual(self.server._create_session.await_count, 1)

    async def test_renew_cleanup_retirement_retry_and_history_keys(self) -> None:
        old = await self.play()
        self.server.delivery = "failed"
        self.assertEqual((await self.act("renew", old)).status_code, 409)
        self.assertEqual((await self.get()).json()["binding"], old)
        self.assertEqual(list(self.server.live), [old])
        self.assertEqual((await self.get()).json()["history"], [])
        self.server.delivery = "confirmed"
        self.server.retirement_failure = old
        renewed = (await self.act("renew", old)).json()
        self.assertTrue(renewed["retirement_pending"])
        self.assertIn("authoritative", renewed["error"])
        new = renewed["binding"]
        self.assertNotEqual(new, old)
        self.assertEqual(resolve_session(self.server, "alpha", "parent/leaf"), new)
        self.assertEqual((await self.act("renew", new)).status_code, 409)
        self.server.retirement_failure = None
        self.assertFalse((await self.act("renew", new, retry_retirement=True)).json()["retirement_pending"])
        self.assertEqual(self.server._create_session.await_count, 3)
        self.assertEqual(list(self.server.live), [new])
        history = (await self.get()).json()["history"]
        self.assertEqual(len(history), 1)
        for project, id, key, expected in [
            ("alpha", "parent/leaf", history[0]["key"], 200), ("alpha", "parent/leaf", old, 404),
            ("alpha", "other/leaf", history[0]["key"], 404), ("beta", "parent/leaf", history[0]["key"], 404),
        ]:
            response = await self.client.get("/api/at/sessions/history",
                                             params={"project": project, "id": id, "key": key, "before": 40})
            self.assertEqual(response.status_code, expected, response.text)
        self.server.transcripts.history_page.assert_called_once_with("codex", str(self.roots["alpha"]), f"agent-{old}", 40)

    async def test_renew_never_cleans_up_the_old_or_unverified_native_id(self) -> None:
        old = await self.play()
        with patch.object(self.server, "_create_session", AsyncMock(return_value={"session_id": old})):
            self.assertEqual((await self.act("renew", old)).status_code, 409)
        self.server._delete_session.assert_not_awaited()
        self.assertEqual(resolve_session(self.server, "alpha", "parent/leaf"), old)
        self.assertTrue((await self.get()).json()["renew_blocked"])
        for proof in (self.state / Bindings.DIRECTORY).glob("*.attempt"):
            proof.unlink()
        self.server.retirement_failure = old
        renewed = (await self.act("renew", old)).json()
        new = renewed["binding"]
        with patch.object(self.server.live[old].record, "project", "beta"):
            self.assertEqual(resolve_session(self.server, "alpha", "parent/leaf"), new)
            self.assertTrue((await self.get()).json()["retirement_pending"])
            self.server._delete_session.reset_mock()
            retried = (await self.act("renew", new, retry_retirement=True)).json()
            self.assertEqual(retried["binding"], new)
            self.assertTrue(retried["retirement_pending"])
            self.server._delete_session.assert_not_awaited()

    async def test_missing_mismatched_busy_and_archiving_fail_closed(self) -> None:
        sid = await self.play()
        ms = self.server.live[sid]
        for field, value in [("project", "beta"), ("worktree_id", "branch"), ("cwd", str(self.roots["beta"])),
                             ("agent_session_id", "foreign")]:
            with patch.object(ms.record, field, value):
                self.assertEqual((await self.get()).status_code, 409)
                self.assertEqual((await self.act("renew", sid)).status_code, 409)
        with patch.object(ms.agent_state, "fixture_busy", True):
            # Restart is allowed at any time (the UI confirms first); Renew still waits for idle.
            lifecycle = (await self.get()).json()["lifecycle"]
            self.assertEqual(lifecycle["restart_reason"], "")
            self.assertTrue(lifecycle["restart_warning"])
            self.assertTrue(lifecycle["renew_reason"])
            self.assertEqual((await self.act("renew", sid)).status_code, 409)
            self.assertEqual((await self.act("restart", sid)).status_code, 200)
        with patch("agentoon.desktop.sessions.ProjectMap.archiving", return_value=True):
            self.assertEqual((await self.act("renew", sid)).status_code, 409)
        self.server.live.pop(sid)
        self.assertEqual((await self.get()).json()["state"], "unavailable")
        self.assertEqual((await self.act(expected=sid)).status_code, 409)
        self.assertEqual(self.server._create_session.await_count, 1)
        self.server._delete_session.assert_not_awaited()

    async def test_delegated_domain_child_at_project_root(self) -> None:
        from agentoon.desktop.tickets import install as install_tickets

        package = self.roots["alpha"] / "example"
        package.mkdir()
        (package / "knowledge.md").write_text("fixture domain")
        folder = self.task("alpha", "parent/worker", "domain", ["example"])
        (folder / ".delegate.json").write_text(json.dumps({"write": True, "full_access": False}))
        receipt = {"session_id": "worker-live", "since": "2026-12-17T03:46:20.926Z~35fc8e897145",
                   "route": {"provider": "claude", "name": "claude-opus-5-5", "effort": "high"},
                   "completion": {"version": 1, "request": "a" * 32, "owner": "parent/worker",
                                  "reply": ".plan.json.reply", "first": True, "final": False,
                                  "write": True, "termdeck_port": 8550}}
        path = folder / ".termdeck.json"
        path.write_text(json.dumps(receipt))
        native = self.server.native("worker-live", "alpha", provider="claude", cwd=self.roots["alpha"])
        native.record.agent_session_id = None
        response = await self.get("parent/worker")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["state"], "running")
        self.assertEqual(response.json()["session"]["session_id"], "worker-live")
        self.assertFalse(response.json()["chat"])
        app = FastAPI()
        install_tickets(app, self.server)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
            rows = await client.get("/api/at/tickets", params={"project": "alpha"})
            self.assertEqual(rows.status_code, 200, rows.text)
            row = next(item for item in rows.json()["items"] if item["id"] == "parent/worker")
            self.assertEqual(row["parent_id"], "parent")
            self.assertEqual(row["extra"]["agent_terminal"], "worker-live")
            self.assertEqual(row["extra"]["agent_kind"], "claude")
            native.record.agent_session_id = "worker-thread"
            response = await self.get("parent/worker")
            self.assertEqual(response.status_code, 200, response.text)
            session = response.json()["session"]
            self.assertEqual((session["agent_kind"], session["cwd"], session["agent_session_id"]),
                             ("claude", str(self.roots["alpha"]), "worker-thread"))
            claude = agent_cli("claude")
            self.enterContext(patch.object(claude, "sessions_root", self.base / "claude-projects"))
            transcript = claude.project_dir(self.roots["alpha"]) / "worker-thread.jsonl"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text('{"type":"user","message":{"content":"fixture"}}\n')
            self.assertEqual(TranscriptService().source_path("claude", session["cwd"], session["agent_session_id"]), transcript)
            fingerprint = QuestionTerminal.from_native(native.record.to_dict(), self.roots["alpha"])
            receipt[QuestionTerminal.receipt_key] = fingerprint.model_copy(update={"conversation": "stale-thread"}).model_dump()
            path.write_text(json.dumps(receipt))
            response = await self.get("parent/worker")
            self.assertEqual(response.status_code, 409, response.text)
            self.assertIn("managed receipt does not match", response.text)
            rows = await client.get("/api/at/tickets", params={"project": "alpha"})
            row = next(item for item in rows.json()["items"] if item["id"] == "parent/worker")
            self.assertEqual(row["extra"]["agent_terminal"], "worker-live")

    async def test_pending_and_saved_worker_receipts_at_owner_cwd(self) -> None:
        owner = self.roots["alpha"] / "owner"
        owner.mkdir()
        (owner / "knowledge.md").write_text("Description: fixture owner")
        task = self.task("alpha", "parent/worker", "code", ["owner"])
        (task / ".termdeck.json").write_text(json.dumps({"session_id": "worker-live"}))
        ms = self.server.native("worker-live", "alpha", provider="claude", cwd=owner)
        view = (await self.get("parent/worker")).json()
        self.assertFalse(view["coordinator"])
        self.assertEqual(view["session"]["session_id"], "worker-live")
        self.assertEqual(resolve_session(self.server, "alpha", "parent/worker"), "worker-live")
        self.assertEqual((await self.act(id="parent/worker")).status_code, 403)
        with patch.object(ms.record, "worktree_id", "branch"):
            self.assertEqual((await self.get("parent/worker")).status_code, 409)
        self.server.live.clear()
        (task / ".final.agent.json").write_text(json.dumps({"agent_session_id": "worker-saved", "route": {"provider": "claude"}}))
        self.server.transcripts.source_path.side_effect = lambda provider, cwd, sid: owner / sid if cwd == str(owner) else None
        worker = (await self.get("parent/worker")).json()
        self.assertEqual(worker["state"], "closed")
        self.assertIsNone(worker["session"])
        entry = worker["history"][0]
        history = await self.client.get("/api/at/sessions/history",
                                       params={"project": "alpha", "id": "parent/worker", "key": entry["key"]})
        self.assertEqual(history.status_code, 200)
        self.server.transcripts.history_page.assert_called_once_with("claude", str(owner), "worker-saved", None)
        self.assertEqual(list(self.state.iterdir()), [])
        self.server._create_session.assert_not_awaited()

    async def test_copied_worker_terminal_and_history_claims_are_refused(self) -> None:
        origin = self.task("alpha", "parent/worker", "code")
        duplicate = self.task("alpha", "other/worker", "code")
        worker = self.server.native("worker-sid", "alpha", provider="claude")
        pending = {"session_id": worker.record.session_id}
        (origin / ".termdeck.json").write_text(json.dumps(pending))
        turn = origin / ".turns" / "old"
        turn.mkdir(parents=True)
        (turn / ".termdeck.json").write_text(json.dumps(pending))
        self.assertEqual((await self.get("parent/worker")).json()["state"], "running")

        (duplicate / ".termdeck.json").write_text(json.dumps(pending))
        for task_id in ("parent/worker", "other/worker"):
            self.assertEqual((await self.get(task_id)).status_code, 409)
        (duplicate / ".termdeck.json").unlink()
        (origin / ".termdeck.json").unlink()
        (turn / "result.json").write_text("{}")

        (duplicate / ".termdeck.json").write_text(json.dumps(pending))
        self.assertEqual((await self.get("other/worker")).json()["state"], "running")
        (duplicate / ".termdeck.json").unlink()

        await self.server.close("worker-sid")
        accepted = {"agent_session_id": worker.record.agent_session_id, "route": {"provider": "claude"}}
        (origin / ".final.agent.json").write_text(json.dumps(accepted))
        snapshot = (await self.get("parent/worker")).json()
        key = snapshot["history"][0]["key"]
        copy_turn = duplicate / ".turns" / "earlier"
        copy_turn.mkdir(parents=True)
        (copy_turn / ".plan.json.agent.json").write_text(json.dumps(accepted))
        (duplicate / ".final.agent.json").write_text(json.dumps({**accepted, "agent_session_id": "different-thread"}))
        self.assertEqual((await self.get("parent/worker")).status_code, 409)
        history = await self.client.get("/api/at/sessions/history",
                                        params={"project": "alpha", "id": "parent/worker", "key": key})
        self.assertEqual(history.status_code, 409)
        self.server.transcripts.history_page.assert_not_called()

    async def test_worker_receipts_cannot_claim_current_or_retired_coordinator(self) -> None:
        worker = self.task("alpha", "parent/worker", "code")
        old = await self.play()
        (worker / ".termdeck.json").write_text(json.dumps({"session_id": old}))
        self.assertEqual((await self.get("parent/worker")).status_code, 409)
        (worker / ".termdeck.json").unlink()

        renewed = await self.act("renew", old)
        self.assertEqual(renewed.status_code, 200, renewed.text)
        self.server.closed.clear()
        (worker / ".final.agent.json").write_text(json.dumps({"agent_session_id": f"agent-{old}",
                                                            "route": {"provider": "codex"}}))
        self.assertEqual((await self.get("parent/worker")).status_code, 409)
        self.server.transcripts.source_path.assert_not_called()
        self.assertEqual(resolve_session(self.server, "alpha", "parent/leaf"), renewed.json()["binding"])

    async def test_worker_completion_and_fingerprint_bind_exact_receipt(self) -> None:
        folder = self.task("alpha", "parent/worker", "code")
        copied = self.task("alpha", "other/worker", "code")
        worker = self.server.native("worker-sid", "alpha", provider="claude")
        completion = Completion(version=1, request="a" * 32, owner="parent/worker", reply=".final.reply",
                                first=False, final=True, write=False)
        fingerprint = QuestionTerminal.from_native(worker.record.to_dict(), self.roots["alpha"])
        receipt = {"session_id": "worker-sid", "since": "fixture", "route": {"provider": "claude", "name": "model",
                                                                           "effort": "high"},
                   "completion": completion.model_dump(), QuestionTerminal.receipt_key: fingerprint.model_dump()}
        path = folder / ".termdeck.json"
        path.write_text(json.dumps(receipt))
        self.assertEqual((await self.get("parent/worker")).json()["state"], "running")
        with patch.object(worker.record, "created_at_est", "different startup"):
            self.assertEqual((await self.get("parent/worker")).status_code, 409)
        path.unlink()
        (copied / ".termdeck.json").write_text(json.dumps(receipt))
        self.assertEqual((await self.get("other/worker")).status_code, 409)
        (copied / ".termdeck.json").unlink()

        self.server.live.clear()
        accepted = {**receipt, "agent_session_id": fingerprint.conversation}
        (folder / ".final.agent.json").write_text(json.dumps(accepted))
        snapshot = (await self.get("parent/worker")).json()
        self.assertEqual(snapshot["state"], "closed")
        self.assertIsNone(snapshot["session"])
        self.assertEqual(len(snapshot["history"]), 1)
        (folder / ".final.agent.json").write_text(json.dumps({
            **accepted, QuestionTerminal.receipt_key: fingerprint.model_copy(update={"project": "beta"}).model_dump(),
        }))
        self.assertEqual((await self.get("parent/worker")).status_code, 409)

    async def test_codex_receipt_only_requires_provider_header_in_allowed_cwd(self) -> None:
        task = self.task("alpha", "parent/worker", "code")
        agent_id = "fixture-codex-receipt"
        rollout = self.base / "rollout.jsonl"
        (task / ".final.agent.json").write_text(json.dumps({"agent_session_id": agent_id, "route": {"provider": "codex"}}))
        self.server.transcripts.source_path.side_effect = None
        self.server.transcripts.source_path.return_value = rollout
        header = {"type": "session_meta", "payload": {"id": agent_id, "cwd": str(self.roots["beta"])}}
        rollout.write_text(json.dumps(header) + "\n")
        self.assertEqual((await self.get("parent/worker")).status_code, 409)
        header["payload"]["cwd"] = str(self.roots["alpha"])
        rollout.write_text(json.dumps(header) + "\n")
        self.assertEqual((await self.get("parent/worker")).json()["state"], "closed")
        self.server._create_session.assert_not_awaited()

    async def test_finished_worker_resumes_its_recorded_termdeck_launch_without_the_run_proxy(self) -> None:
        task = self.task("alpha", "parent/worker", "code")
        agent_id = "fixture-codex-receipt"
        rollout = self.base / "rollout.jsonl"
        (task / ".final.agent.json").write_text(json.dumps({"agent_session_id": agent_id, "route": {"provider": "codex"}}))
        self.server.transcripts.source_path.side_effect = None
        self.server.transcripts.source_path.return_value = rollout
        rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": agent_id, "cwd": str(self.roots["alpha"])}}) + "\n")
        original = ("codex --no-alt-screen --dangerously-bypass-approvals-and-sandbox --model gpt-x "
                    "-c 'model_reasoning_effort=\"medium\"' -c 'model_provider=\"agentoon\"' "
                    "-c 'model_providers.agentoon.base_url=\"http://127.0.0.1:1/token\"' --disable apps")
        (self.standalone / "closed_sessions.json").write_text(json.dumps([{
            "session_id": "standalone-worker", "agent_kind": "codex", "agent_session_id": agent_id,
            "cwd": str(self.roots["alpha"]), "project": "alpha", "command": original}]))
        created: list[str] = []

        def create(command: str, cwd: str, title: str, project: str, **_: object) -> ManagedSession:
            created.append(command)
            return self.server.native("resumed-worker", project, cwd=Path(cwd), provider_id=agent_id)

        self.server.manager.create_session.side_effect = create
        key = (await self.get("parent/worker")).json()["history"][0]["key"]
        resumed = await self.act("resume", id="parent/worker", key=key, first_message="continue")
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.server._create_session.assert_not_awaited()
        parts = shlex.split(created[0])
        self.assertEqual(parts[-2:], ["resume", agent_id])
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", parts)
        self.assertIn('model_reasoning_effort="medium"', parts)
        self.assertFalse(any(part.startswith("model_provider") for part in parts))
        self.assertEqual(resumed.json()["session"]["session_id"], "resumed-worker")

    async def test_finished_worker_resumes_from_composer_and_accepts_prompts(self) -> None:
        task = self.task("alpha", "parent/worker", "code")
        agent_id = "fixture-codex-receipt"
        rollout = self.base / "rollout.jsonl"
        (task / ".final.agent.json").write_text(json.dumps({"agent_session_id": agent_id, "route": {"provider": "codex"}}))
        self.server.transcripts.source_path.side_effect = None
        self.server.transcripts.source_path.return_value = rollout
        rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": agent_id, "cwd": str(self.roots["alpha"])}}) + "\n")
        snapshot = (await self.get("parent/worker")).json()
        unrecorded = await self.act("resume", id="parent/worker", key=snapshot["history"][0]["key"], first_message="continue")
        self.assertEqual(unrecorded.status_code, 409)
        self.server._create_session.assert_not_awaited()
        with rollout.open("a") as output:
            output.write(json.dumps({"type": "turn_context", "payload": {
                "sandbox_policy": {"type": "read-only"}, "model": "model", "effort": "high"}}) + "\n")
        snapshot = (await self.get("parent/worker")).json()
        self.assertEqual((snapshot["state"], snapshot["resumable"], snapshot["chat"]), ("closed", True, False))
        refused = await self.client.post("/api/at/sessions/prompt", params={"project": "alpha"},
                                         json={"id": "parent/worker", "session_id": "s1", "text": "hi"})
        self.assertEqual(refused.status_code, 403)
        self.assertEqual((await self.act("resume", id="parent/worker", key=snapshot["history"][0]["key"])).status_code, 422)
        resumed = await self.act("resume", id="parent/worker", key=snapshot["history"][0]["key"], first_message="continue")
        self.assertEqual(resumed.status_code, 200, resumed.text)
        body = resumed.json()
        self.assertEqual((body["state"], body["chat"], body["resumable"], body["opening_message_accepted"]),
                         ("running", True, False, True))
        request = self.server._create_session.call_args.args[0]
        self.assertEqual((request.session_ref, request.model, request.permission, request.model_name, request.cwd),
                         (agent_id, "codex", "read-only", "model", str(self.roots["alpha"])))
        self.assertIn('model_reasoning_effort="high"', shlex.split(request.additional_args))
        self.assertEqual(self.server._submit_prompt.call_args.args[1].text, "continue")
        self.assertEqual(self.workspaces["alpha"].task_description(task)[0].status, "active")
        sid = body["session"]["session_id"]
        sent = await self.client.post("/api/at/sessions/prompt", params={"project": "alpha"},
                                      json={"id": "parent/worker", "session_id": sid, "text": "more"})
        self.assertEqual(sent.status_code, 200, sent.text)
        other = self.task("alpha", "other/worker", "code")
        self.assertTrue(other.is_dir())
        stolen = await self.client.post("/api/at/sessions/prompt", params={"project": "alpha"},
                                        json={"id": "other/worker", "session_id": sid, "text": "more"})
        self.assertEqual(stolen.status_code, 403)

    async def test_desc_only_start_native_launch_rejection_and_no_native_mode_mount(self) -> None:
        folder = self.task("alpha", "planned")
        (folder / "task.md").unlink()
        (folder / "agentoon.toml").unlink()
        self.assertEqual((await self.get("planned")).json()["state"], "unbound")
        self.assertFalse((folder / "task.md").exists())
        with patch.object(self.server, "_create_session", side_effect=HTTPException(400, "startup rejected")):
            failed = await self.act(id="planned", model="codex:model", effort="high")
        self.assertEqual(failed.status_code, 400, failed.text)
        self.assertTrue((folder / "task.md").exists())
        self.assertEqual((await self.get("planned")).json()["state"], "unbound")
        self.assertEqual(list(self.state.iterdir()), [])
        await self.play(id="planned")
        self.server.desktop_mode = False
        app = FastAPI()
        install(app, self.server)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as standalone:
            self.assertEqual((await standalone.get("/api/at/sessions?project=alpha&id=planned")).status_code, 404)
        with self.assertRaises(HTTPException):
            resolve_session(self.server, "alpha", "planned")

    async def test_edited_opening_replaces_only_current_ticket_request(self) -> None:
        ws = self.workspaces["alpha"]
        folder = ws.task("parent/leaf")
        ancestor = ws.task("parent")
        (ws.root / ".oo" / "knowledge.md").write_text("Project guidance marker")
        (ancestor / "memory.md").write_text("Ancestor notes marker")
        (folder / "memory.md").write_text("Current genuine memory marker")
        plan = TaskDescription(status="backlog", title="Independent title", description="Original task description marker",
                               requirements="Original task requirements marker")
        (folder / "task.yaml").write_text(plan.render_yaml())
        original = ws.context(folder)
        self.assertIn("Original task requirements marker", original.memory)
        self.assertEqual(original.goal, "Original task description marker")
        original_files = {name: (folder / name).read_bytes() for name in ("task.md", "task.yaml")}
        message = "  Edited opening marker\n\n- Keep **Markdown**.  "
        self.server.delay = True
        launch = asyncio.create_task(self.act(model="codex:model", effort="high", first_message=message))
        await asyncio.wait_for(self.server.entered.wait(), timeout=2)
        self.assertEqual((await self.act(model="codex:model", effort="high", first_message=message)).status_code, 409)
        self.assertEqual((await self.get("other/leaf")).json()["state"], "unbound")
        self.server.release.set()
        result = await launch
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["opening_message_accepted"])
        prompts = [call.args[1].text for call in self.server._submit_prompt.await_args_list]
        self.assertEqual(len(prompts), 1)
        self.assertEqual(sum(prompt.count(message) for prompt in prompts), 1)
        self.assertEqual(prompts[0], message)
        relay = Coordinator.relay(ws, folder, "codex")
        self.assertNotIn("tasks/parent/leaf", relay.role_instructions)
        self.assertIn("tasks/parent/leaf", relay.context_prefix)
        for marker in ("Project guidance marker", "Ancestor notes marker", "Current genuine memory marker"):
            self.assertIn(marker, relay.context_prefix)
        for marker in ("Original task description marker", "Original task requirements marker"):
            self.assertNotIn(marker, relay.context_prefix)
        self.assertEqual(self.server._create_session.call_args.args[0].description, "")
        self.assertEqual({name: (folder / name).read_bytes() for name in original_files}, original_files)

    async def test_unconfirmed_opening_is_not_accepted(self) -> None:
        self.server.delivery = "unconfirmed"
        result = await self.act(model="codex:model", effort="high", first_message="My opening")
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual((await self.get()).json()["state"], "unavailable")
        self.assertEqual((await self.act(model="codex:model", effort="high", first_message="retry")).status_code, 409)
        self.server._submit_prompt.assert_awaited_once()

    def legacy_fixture(self, provider: str = "codex", *, closed: bool = False,
                       marker: bool = True) -> tuple[dict[str, Any], Path]:
        sid = "legacy-terminal"
        agent_id = "12345678-1234-1234-1234-123456789abc"
        cwd = self.roots["alpha"]
        record = self.server.native(sid, "alpha", provider=provider, provider_id=agent_id).record.to_dict()
        record["command"] = ('codex --no-alt-screen --sandbox workspace-write --model model -c \'model_reasoning_effort="high"\''
                             if provider == "codex" else "claude --permission-mode acceptEdits --model model --effort high")
        del self.server.live[sid]
        (self.standalone / "projects.json").write_text(json.dumps({"alpha": str(cwd)}))
        if closed:
            record["closed_at_est"] = "2026-12-16T11:00:00"
        store = self.standalone / ("closed_sessions.json" if closed else "sessions.json")
        store.write_text(json.dumps([record]))
        if marker:
            (cwd / "tasks/parent/leaf/.coordinator.json").write_text(json.dumps({"session_id": sid}))
        agent = agent_cli(provider)
        root = self.base / provider
        patch.object(agent, "sessions_root", root).start()
        if provider == "codex":
            source = root / f"rollout-2026-12-16T11-00-00-{agent_id}.jsonl"
            header = {"type": "session_meta", "payload": {"id": agent_id, "cwd": str(cwd)}}
        else:
            source = agent.project_dir(cwd) / f"{agent_id}.jsonl"
            header = {"type": "user", "sessionId": agent_id, "cwd": str(cwd), "message": {"content": "saved Claude"}}
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(json.dumps(header) + "\n")
        transcript_service = TranscriptService()
        self.server.transcripts = transcript_service
        patch.object(transcript_service, "source_path", return_value=source).start()
        return record, source

    async def legacy_page(self, key: str, **fields: object) -> Any:
        return await self.client.get("/api/at/sessions/history",
                                     params={"project": "alpha", "id": "parent/leaf", "key": key, **fields})

    async def test_open_standalone_codex_paging_and_append_read_without_state_changes(self) -> None:
        record, source = self.legacy_fixture()
        initial = source.read_text() + "".join(json.dumps({"type": "event_msg", "payload": {
            "type": "agent_message", "message": f"fixture turn {i}",
        }}) + "\n" for i in range(165))
        source.write_text(initial)
        workspace_files = {path.name: path.read_bytes() for path in self.standalone.iterdir()}
        view = (await self.get()).json()
        self.assertEqual(view["state"], "legacy")
        self.assertFalse(view["fresh"])
        self.assertIsNone(view["session"])
        self.assertIsNone(view["binding"])
        self.assertIsNone(resolve_session(self.server, "alpha", "parent/leaf"))
        self.assertNotIn(str(record["session_id"]), json.dumps(view))
        entry = view["legacy_history"]
        self.assertTrue(entry["pollable"])
        initial_page = (await self.legacy_page(entry["key"])).json()
        wrong = await self.client.get("/api/at/sessions/history",
                                      params={"project": "alpha", "id": "other/leaf", "key": entry["key"]})
        self.assertEqual(wrong.status_code, 404)
        older = (await self.legacy_page(entry["key"], before=initial_page["before"])).json()
        self.assertEqual(len(older["turns"]) + len(initial_page["turns"]), 165)
        appended = json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "repeat"}})
        with source.open("a") as output:
            output.write(appended + "\n" + appended)
        delta = (await self.legacy_page(entry["key"], after=initial_page["end_cursor"])).json()
        self.assertEqual([turn["text"] for turn in delta["turns"]], ["repeat"])
        with source.open("a") as output:
            output.write("\n")
        delta2 = (await self.legacy_page(entry["key"], after=delta["end_cursor"])).json()
        self.assertEqual([turn["text"] for turn in delta2["turns"]], ["repeat"])
        self.assertEqual((await self.legacy_page(entry["key"], after=delta2["end_cursor"])).json()["turns"], [])
        self.assertEqual((await self.act(model="codex:model", effort="high", first_message="do not send")).status_code, 409)
        self.assertEqual((await self.act("renew")).status_code, 409)
        self.assertEqual((await self.client.post("/api/at/sessions/prompt?project=alpha", json={
            "id": "parent/leaf", "session_id": record["session_id"], "text": "do not send",
        })).status_code, 409)
        self.assertEqual({path.name: path.read_bytes() for path in self.standalone.iterdir()}, workspace_files)
        self.assertEqual(list(self.state.iterdir()), [])
        self.server._create_session.assert_not_awaited()
        self.server._submit_prompt.assert_not_awaited()

    async def test_closed_standalone_claude_and_stale_identity(self) -> None:
        record, source = self.legacy_fixture("claude", closed=True)
        view = (await self.get()).json()["legacy_history"]
        self.assertFalse(view["pollable"])
        self.assertEqual((await self.legacy_page(view["key"])).json()["turns"][0]["text"], "saved Claude")
        record["created_at_est"] = "2026-12-16T12:00:00"
        (self.standalone / "closed_sessions.json").write_text(json.dumps([record]))
        self.assertEqual((await self.legacy_page(view["key"])).status_code, 404)
        payload = json.loads(source.read_text())
        payload["cwd"] = str(self.roots["beta"])
        source.write_text(json.dumps(payload) + "\n")
        self.assertEqual((await self.get()).json()["state"], "unavailable")

    async def test_processing_is_current_native_status_not_attention_or_task_work(self) -> None:
        started = 1_768_001_011.5
        record, _ = self.legacy_fixture()
        self.live_legacy = {**record, "running": True, "dormant": False, "processing": True, "needs_attention": False,
                            "processing_since": started, "activity": {"subagents": 3, "main": True, "monitors": True,
                                                                         "background_jobs": -2, "private": 9}}
        view = (await self.get()).json()
        self.assertEqual((view["legacy_processing"], view["legacy_processing_since"], view["legacy_activity"]),
                         (True, started, {"subagents": 3}))
        self.live_legacy.pop("activity")
        self.live_legacy["processing_since"] = "not a timestamp"
        view = (await self.get()).json()
        self.assertEqual((view["legacy_processing"], view["legacy_processing_since"], view["legacy_activity"]),
                         (True, None, {}))
        self.live_legacy.update(processing=False, needs_attention=True, processing_since=started, activity={"subagents": 3})
        view = (await self.get()).json()
        self.assertTrue(view["busy"])
        self.assertEqual((view["legacy_processing"], view["legacy_processing_since"], view["legacy_activity"]),
                         (False, None, {}))
        sid = await self.play(id="other/leaf")
        ms = self.server.live[sid]
        ms.agent_state.fixture_busy = True
        ms.processing_started_at = started
        native = (await self.get("other/leaf")).json()["session"]
        self.assertEqual((native["processing"], native["processing_since"], native["activity"]),
                         (True, started, {"subagents": 2, "background_jobs": 1}))
        ms.detached_live = False
        native = (await self.get("other/leaf")).json()["session"]
        self.assertEqual((native["processing"], native["processing_since"], native["activity"]), (False, None, {}))

    async def test_paginated_thinking_metadata_preserves_capped_count_and_source_ranges(self) -> None:
        record, source = self.legacy_fixture()
        conversation = record["agent_session_id"]
        cwd = record["cwd"]
        initial = (await self.get()).json()["legacy_history"]
        cursor = (await self.legacy_page(initial["key"])).json()["end_cursor"]
        deltas = []
        for index in range(8):
            operations = [{
                "type": "response_item", "timestamp": f"2026-12-16T11:00:{index:02}Z",
                "payload": {"type": "function_call_output", "output": "Repeat fixture result " * 230},
            }]
            if index % 2 == 0:
                operations.insert(0, {"type": "response_item", "timestamp": f"2026-12-16T11:00:{index:02}Z",
                                      "payload": {"type": "function_call", "name": "exec_command",
                                                  "arguments": json.dumps({"command": f"fixture-step-{index}"})}})
            with source.open("ab") as log:
                log.write(b"".join(json.dumps(line).encode() + b"\r\n" for line in operations))
            page = (await self.legacy_page(initial["key"], after=cursor)).json()
            self.assertGreater(page["end_cursor"], cursor)
            thinking = page["turns"][0]
            self.assertEqual(thinking["operation_count"], len(operations))
            self.assertEqual(thinking["history_span"][1], cursor)
            deltas.append(thinking)
            cursor = page["end_cursor"]
        full = (await self.legacy_page(initial["key"])).json()["turns"][0]
        self.assertEqual(full["operation_count"], sum(group["operation_count"] for group in deltas))
        self.assertTrue(full["latest"].endswith("fixture-step-6"))
        self.assertEqual(full["timestamp"], deltas[0]["timestamp"])
        self.assertEqual(full["history_span"], [deltas[0]["history_span"][0], deltas[0]["history_span"][1],
                                               deltas[-1]["history_span"][2]])
        self.assertLess(len(full["items"]), full["operation_count"])
        self.assertLessEqual(sum(len(item["text"]) for item in full["items"]), TurnBuilder.MAX_THINKING_BLOCK_CHARS)
        live = self.server.transcripts.transcript_for("codex", cwd, conversation)
        self.assertEqual(live, [full])
        with source.open("ab") as log:
            log.write(json.dumps(operations[0]).encode() + b"\n")
        grown = self.server.transcripts.transcript_for("codex", cwd, conversation)[0]
        self.assertEqual(grown["operation_count"], full["operation_count"] + 1)
        self.assertEqual(grown["history_span"][2], cursor)

    async def test_standalone_mismatches_and_duplicate_claims_fail_closed(self) -> None:
        record, _ = self.legacy_fixture()
        store = self.standalone / "sessions.json"
        for name, value in [("project", "beta"), ("cwd", str(self.roots["beta"])), ("agent_kind", "shell"),
                            ("worktree_id", "other"), ("worktree_branch", "other"), ("imported_transcript_id", "archive"),
                            ("fork_parent_agent_session_id", "fork"), ("agent_session_id", "not-a-conversation")]:
            with self.subTest(name=name):
                store.write_text(json.dumps([{**record, name: value}]))
                self.assertEqual((await self.get()).json()["state"], "unavailable")
        store.write_text(json.dumps([record]))
        duplicate = self.standalone / "closed_sessions.json"
        duplicate.write_text(json.dumps([record]))
        self.assertEqual((await self.get()).json()["state"], "unavailable")
        duplicate.unlink()
        root = self.roots["alpha"]
        marker = root / "tasks/other/leaf/.coordinator.json"
        marker.write_text(json.dumps({"session_id": record["session_id"]}))
        self.assertEqual((await self.get()).json()["state"], "unavailable")
        marker.unlink()
        worker = self.task("alpha", "parent/worker", "code")
        (worker / ".termdeck.json").write_text(json.dumps({"session_id": record["session_id"]}))
        self.assertEqual((await self.get()).json()["state"], "unavailable")
        (worker / ".termdeck.json").unlink()
        registry = self.standalone / "projects.json"
        registry.write_text(json.dumps({"alpha": str(self.roots["beta"])}))
        self.assertEqual((await self.get()).json()["state"], "unavailable")
        registry.unlink()
        older = dict(record)
        del older["worktree_id"]
        store.write_text(json.dumps([older]))
        self.assertEqual((await self.get()).json()["state"], "legacy")
        backing = store.with_suffix(".old")
        store.rename(backing)
        store.symlink_to(backing)
        self.assertEqual((await self.get()).json()["state"], "unavailable")

    async def test_desktop_binding_precedes_legacy_even_when_unavailable(self) -> None:
        sid = await self.play()
        self.legacy_fixture()
        self.assertEqual((await self.get()).json()["session"]["session_id"], sid)
        with patch.object(self.server.live[sid].record, "cwd", str(self.roots["beta"])):
            self.assertEqual((await self.get()).status_code, 409)
        self.server.live.pop(sid)
        view = (await self.get()).json()
        self.assertEqual(view["state"], "unavailable")
        self.assertIsNone(view["legacy_history"])

    async def test_historical_direct_run_is_unassigned_and_confirms_one_edited_bootstrap(self) -> None:
        folder = self.roots["alpha"] / "tasks/parent/leaf"
        plan = TaskDescription(status="auto", title="Initial discovery", description="Integrate agentoon into stock project.",
                               requirements="")
        (folder / "task.yaml").write_text(plan.render_yaml())
        for name, text in {
            ".run.json": '{"write":true,"debug":false,"backend":"direct"}',
            ".assignment.json": '{"model":"codex:model"}', "plan.json": "{}", "follow-up.json": "{}",
            ".progress": "Old progress", ".activity.json": '{"active_seconds":12}', "result.json": "{}",
            ".chat-history.json": "[]", "memory.md": "Keep existing notes",
        }.items():
            (folder / name).write_text(text)
        originals = {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}
        for _ in range(2):
            view = (await self.get()).json()
            self.assertEqual((view["fresh"], view["launchable"], view["busy"], view["assigned"]), (True, True, False, False))
        self.server._create_session.assert_not_awaited()
        self.server.delay = True
        text = "Edited discovery request, not the old description."
        first = asyncio.create_task(self.act(model="codex:model", effort="high", first_message=text))
        await asyncio.wait_for(self.server.entered.wait(), 2)
        self.assertEqual((await self.act(model="codex:model", effort="high", first_message=text)).status_code, 409)
        self.server.release.set()
        result = await first
        self.assertEqual(result.status_code, 200, result.text)
        view = result.json()
        self.assertTrue(view["opening_message_accepted"])
        self.assertTrue(view["assigned"])
        self.assertFalse(view["fresh"])
        self.assertEqual(view["state"], "running")
        generation = Bindings.current_for_task(self.workspaces["alpha"], "alpha", "parent/leaf")
        self.assertEqual(generation.session_id, view["binding"])
        self.server._submit_prompt.assert_awaited_once()
        opening = self.server._submit_prompt.call_args.args[1].text
        self.assertEqual(opening.count(text), 1)
        self.assertNotIn("Integrate agentoon into stock project.", opening)
        self.assertEqual(opening, text)
        project = OpeningWorkspace(self.roots["alpha"])
        self.assertIn("Keep existing notes", Coordinator.relay(project, folder, "codex").context_prefix)
        self.assertEqual({name: (folder / name).read_bytes() for name in originals}, originals)

    async def test_assignment_receipts_and_temporary_busy_are_distinct(self) -> None:
        folder = self.roots["alpha"] / "tasks/parent/leaf"
        for name, text in [(".coordinator.json", "{bad"), (".coordinator.json", '{"session_id":"missing"}'),
                           (".termdeck.json", '{"session_id":"pending-id"}'),
                           (".domain.json", '{"session_id":"worker-history"}'),
                           (".chat-history.json", '{"provider":"codex","session":"provider-history"}'),
                           (".final.agent.json", '{"agent_session_id":"saved","route":{"provider":"claude"}}')]:
            with self.subTest(name=name):
                path = folder / name
                path.write_text(text)
                view = (await self.get()).json()
                self.assertTrue(view["assigned"])
                self.assertFalse(view["fresh"])
                self.assertEqual((await self.act(model="codex:model", effort="high")).status_code, 409)
                path.unlink()
        question = folder / ".question.json"
        question.write_text("{}")
        view = (await self.get()).json()
        self.assertEqual((view["state"], view["fresh"], view["launchable"], view["busy"], view["assigned"]),
                         ("busy", True, False, True, False))
        question.unlink()
        with (folder / ".chat.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertTrue((await self.get()).json()["busy"])
        with patch("agentoon.desktop.sessions.ProjectMap.running", return_value=True):
            self.assertTrue((await self.get()).json()["busy"])
            self.assertEqual((await self.act(model="codex:model", effort="high")).status_code, 409)
        self.assertTrue((await self.get()).json()["launchable"])
        self.server._create_session.assert_not_awaited()

    async def test_fresh_launch_rechecks_claim_after_context_preparation(self) -> None:
        marker = self.roots["alpha"] / "tasks/parent/leaf/.termdeck.json"
        context = self.workspaces["alpha"].context(marker.parent)
        with patch.object(OpeningWorkspace, "context", side_effect=lambda *_args, **_kwargs: (
                marker.write_text('{"session_id":"elsewhere"}'), context)[1]):
            self.assertEqual((await self.act(model="codex:model", effort="high")).status_code, 409)
        self.server._create_session.assert_not_awaited()
        self.assertFalse((await self.get()).json()["fresh"])

    async def bridge_send(self, key: str, **fields: object) -> Any:
        return await self.client.post("/api/at/sessions/legacy-prompt?project=alpha", json={
            "id": "parent/leaf", "key": key, "text": "  Exact typed message\n- Item  ", **fields,
        })

    async def test_outside_coordinator_moves_into_the_desktop_with_its_conversation_and_command(self) -> None:
        record, _ = self.legacy_fixture()
        self.live_legacy = {**record, "running": True, "dormant": False, "processing": False, "needs_attention": False}
        self.bridge_hook = lambda request: (Response(200, json={"deleted": "legacy-terminal", "socket_removed": True})
                                            if request.method == "DELETE" else None)
        created: list[str] = []

        def create(command: str, cwd: str, title: str, project: str, **_: object) -> ManagedSession:
            created.append(command)
            return self.server.native("adopted", project, cwd=Path(cwd), provider_id=record["agent_session_id"])

        self.server.manager.create_session.side_effect = create
        self.assertEqual((await self.get()).json()["state"], "legacy")
        moved = await self.act("adopt")
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual((moved.json()["state"], moved.json()["binding"]), ("running", "adopted"))
        self.assertIn(("DELETE", "/api/sessions/legacy-terminal", None), self.bridge_calls)
        self.assertEqual(shlex.split(created[0])[-2:], ["resume", record["agent_session_id"]])
        self.assertIn("workspace-write", created[0])
        self.assertFalse((self.roots["alpha"] / "tasks/parent/leaf/.coordinator.json").exists())
        self.assertEqual(resolve_session(self.server, "alpha", "parent/leaf"), "adopted")
        self.server._create_session.assert_not_awaited()

    async def test_live_standalone_send_steers_but_queue_waits_for_terminal_only(self) -> None:
        record, _ = self.legacy_fixture()
        question = self.roots["alpha"] / "tasks/parent/leaf/.question.json"
        question.write_text("{}")
        self.live_legacy = {**record, "running": True, "dormant": False, "processing": True, "needs_attention": False}
        with patch("agentoon.desktop.sessions.ProjectMap.running", return_value=True):
            view = (await self.get()).json()
            key = view["legacy_history"]["key"]
            self.assertTrue(view["legacy_live"])
            self.assertTrue(view["busy"])
            for processing, attention in ((True, False), (False, True)):
                with self.subTest(processing=processing, attention=attention):
                    self.live_legacy.update(processing=processing, needs_attention=attention)
                    self.bridge_calls.clear()
                    self.assertEqual((await self.bridge_send(key, queued=True)).status_code, 425)
                    self.assertEqual([method for method, _, _ in self.bridge_calls], ["GET", "GET"])
                    self.bridge_calls.clear()
                    self.assertEqual((await self.bridge_send(key)).json()["delivery"], "confirmed")
                    self.assertEqual([method for method, _, _ in self.bridge_calls], ["GET", "GET", "POST"])
            self.live_legacy.update(processing=False, needs_attention=False)
            self.assertFalse((await self.get()).json()["busy"])
            self.bridge_calls.clear()
            self.assertEqual((await self.bridge_send(key, queued=True)).json()["delivery"], "confirmed")
            self.assertEqual([method for method, _, _ in self.bridge_calls], ["GET", "GET", "POST"])
        self.assertEqual(question.read_text(), "{}")
        self.server._create_session.assert_not_awaited()
        self.server._submit_prompt.assert_not_awaited()

    async def test_live_standalone_bridge_only_uses_exact_verified_runtime_and_ack(self) -> None:
        record, _ = self.legacy_fixture()
        self.live_legacy = {**record, "running": True, "dormant": False, "processing": True, "needs_attention": False}
        view = (await self.get()).json()
        self.assertTrue(view["legacy_live"])
        self.assertTrue(view["legacy_processing"])
        self.assertIsNone(view["session"])
        self.assertIsNone(view["binding"])
        self.assertNotIn(record["session_id"], json.dumps(view))
        key = view["legacy_history"]["key"]
        self.assertEqual((await self.bridge_send(key, queued=True)).status_code, 425)
        self.assertTrue(all(method == "GET" for method, _, _ in self.bridge_calls))
        self.live_legacy["processing"] = False
        self.bridge_calls.clear()
        self.assertEqual((await self.bridge_send(key, queued=True)).json(), {"prompt_submitted": True, "delivery": "confirmed"})
        self.assertEqual(self.bridge_calls, [
            ("GET", "/api/projects", None), ("GET", "/api/sessions/legacy-terminal", None),
            ("POST", "/api/sessions/legacy-terminal/prompt", {"text": "  Exact typed message\n- Item  ", "bracketed": True}),
        ])
        self.bridge_reply = {"session": {**record, "created_at_est": "stale"}, "prompt_submitted": True,
                             "delivery": "confirmed", "queued": False}
        self.bridge_calls.clear()
        self.assertEqual((await self.bridge_send(key)).json(), {"delivery": "unconfirmed"})
        self.assertEqual(sum(method == "POST" for method, _, _ in self.bridge_calls), 1)
        self.bridge_calls.clear()
        self.bridge_reply = None
        self.bridge_release = asyncio.Event()
        first = asyncio.create_task(self.bridge_send(key))
        await asyncio.wait_for(self.bridge_entered.wait(), timeout=2)
        self.assertEqual((await self.bridge_send(key)).status_code, 409)
        self.bridge_release.set()
        self.assertEqual((await first).json()["delivery"], "confirmed")
        self.assertEqual(sum(method == "POST" for method, _, _ in self.bridge_calls), 1)
        self.assertEqual((await self.bridge_send(key, session_id="foreign-browser-value")).status_code, 422)
        self.server._create_session.assert_not_awaited()
        self.server._submit_prompt.assert_not_awaited()
        self.assertEqual(list(self.state.iterdir()), [])

    async def test_runtime_mismatch_offline_redirect_closed_and_revalidation_refuse_send(self) -> None:
        record, _ = self.legacy_fixture()
        exact = {**record, "running": True, "dormant": False, "processing": False, "needs_attention": False}
        key = (await self.get()).json()["legacy_history"]["key"]
        for field, value in [("session_id", "foreign"), ("agent_kind", "claude"), ("cwd", str(self.roots["beta"])),
                             ("project", "beta"), ("created_at_est", "stale"), ("agent_session_id", "another"),
                             ("worktree_id", "other"), ("dormant", True), ("running", False)]:
            self.live_legacy = {**exact, field: value}
            self.assertFalse((await self.get()).json()["legacy_live"])
            self.assertEqual((await self.bridge_send(key)).status_code, 409)
        self.live_legacy = None
        self.assertEqual((await self.bridge_send(key)).status_code, 409)
        self.live_legacy = exact
        self.live_projects.append(dict(self.live_projects[0]))
        self.assertEqual((await self.bridge_send(key)).status_code, 409)
        self.live_projects.pop()
        self.bridge_hook = lambda _: Response(307, headers={"Location": "/api/sessions/wrong-target"})
        self.assertEqual((await self.bridge_send(key)).status_code, 409)

        marker = self.roots["alpha"] / "tasks/parent/leaf/.coordinator.json"
        before = marker.read_bytes()
        def replace_after_runtime(request: Request) -> Response | None:
            if request.url.path == "/api/sessions/legacy-terminal":
                marker.write_text('{"session_id":"replacement"}')
            return None
        self.bridge_hook = replace_after_runtime
        self.assertEqual((await self.bridge_send(key)).status_code, 409)
        marker.write_bytes(before)
        self.bridge_hook = None
        (self.standalone / "sessions.json").rename(self.standalone / "closed_sessions.json")
        self.assertFalse((await self.get()).json()["legacy_live"])
        self.assertEqual((await self.bridge_send(key)).status_code, 409)
        self.assertTrue(all(method == "GET" for method, _, _ in self.bridge_calls))
        self.server._create_session.assert_not_awaited()

    async def test_standalone_only_normalizes_exact_failed_receiver_ack(self) -> None:
        record, _ = self.legacy_fixture()
        self.live_legacy = {**record, "running": True, "dormant": False, "processing": False, "needs_attention": False}
        key = (await self.get()).json()["legacy_history"]["key"]
        failed = {"session": self.live_legacy, "delivery": "failed", "prompt_submitted": False, "queued": False,
                  "delivery_detail": "native private data", "since": "not forwarded"}
        expected = ({"prompt_submitted": False, "delivery": "failed"}, {"delivery": "unconfirmed"})
        for fields, rejected in (({}, False), ({"session": {**record, "created_at_est": "different"}}, True),
                                 ({"prompt_submitted": True}, True), ({"queued": True}, True)):
            with self.subTest(fields=list(fields)):
                self.bridge_reply = {**failed, **fields}
                self.bridge_calls.clear()
                response = await self.bridge_send(key)
                self.assertEqual(response.json(), expected[rejected])
                self.assertEqual([method for method, _, _ in self.bridge_calls], ["GET", "GET", "POST"])
        self.bridge_hook = lambda request: (
            Response(307, headers={"Location": "/api/sessions/wrong-target/prompt"}) if request.method == "POST" else None
        )
        self.bridge_calls.clear()
        self.assertEqual((await self.bridge_send(key)).json(), {"delivery": "unconfirmed"})
        self.assertEqual([method for method, _, _ in self.bridge_calls], ["GET", "GET", "POST"])
        self.server._create_session.assert_not_awaited()
        self.server._submit_prompt.assert_not_awaited()

    async def test_confirmed_but_unpublished_renew_is_quarantined(self) -> None:
        old = await self.play()
        with patch.object(Bindings, "write", side_effect=OSError("write fixture failure")):
            self.assertEqual((await self.act("renew", old)).status_code, 409)
        view = (await self.get()).json()
        self.assertEqual(view["binding"], old)
        self.assertTrue(view["renew_blocked"])
        self.assertEqual(list(self.server.live), [old])
        self.assertEqual((await self.act("renew", old)).status_code, 409)
        self.assertEqual(self.server._create_session.await_count, 2)

    async def test_desktop_closed_current_reopen_possesses_exact_thread_and_settings(self) -> None:
        sid = await self.play()
        self.server.native("unrelated", "alpha")
        await self.server.close("unrelated")
        await self.server.close(sid)
        status = (await self.get()).json()
        self.assertEqual(status["state"], "closed")
        self.assertEqual(status["lifecycle"]["restart_reason"], "")
        with patch.object(SessionLookup, "verify_desktop_source", side_effect=HTTPException(409, "Missing rollout")):
            self.assertEqual((await self.act("restart", sid)).status_code, 409)
            self.server.manager.reopen_closed_session.assert_not_called()
        self.assertEqual((await self.act("restart", sid, lifecycle_token="a" * 64)).status_code, 409)
        result = await self.act("restart", sid, model="codex:better", effort="high", disable_effects=True)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["binding"], sid)
        self.assertEqual(self.server.live[sid].record.agent_session_id, "agent-" + sid)
        args = self.server.manager.reopen_closed_session.call_args.kwargs["exact_resume_command"]
        self.assertIn("--sandbox workspace-write", args)
        self.assertIn("--model better", args)
        self.assertIn("tui.whimsy=false", args)
        self.assertEqual([row["session_id"] for row in self.server.closed], ["unrelated"])
        self.server._create_session.assert_awaited_once()

    async def test_desktop_renew_closed_omits_work_and_retains_exact_history(self) -> None:
        folder = self.roots["alpha"] / "tasks/parent/leaf"
        (folder / "task.md").write_text("Private earlier task goal")
        (folder / "memory.md").write_text("- Private earlier task work")
        (folder / "task.yaml").write_text(TaskDescription(
            status="active", title="Same title", description="Private earlier description",
            requirements="Private earlier requirements").render_yaml())
        old = await self.play()
        await self.server.close(old)
        result = await self.act("renew", old)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotEqual(result.json()["binding"], old)
        self.assertEqual([row["session_id"] for row in self.server.closed], [old])
        self.assertEqual(self.server._create_session.call_args.args[0].permission, "workspace-write")
        bootstrap = self.server._submit_prompt.call_args.args[1].text
        self.assertEqual(bootstrap, "Investigate the latest request")
        self.assertNotIn("Private earlier", bootstrap)
        self.assertEqual(len(result.json()["history"]), 1)

    def lifecycle_receiver(self, record: dict[str, Any], source: Path, *, closed: bool = False) -> dict[str, Any]:
        state: dict[str, Any] = {"old": record, "open": {} if closed else {record["session_id"]: record},
                                 "closed": {record["session_id"]: record} if closed else {}, "created": None,
                                 "prompt": "confirmed", "fail_close": False, "fail_restart": False}
        marker = self.roots["alpha"] / "tasks/parent/leaf" / LegacyCoordinator.MARKER
        old = record["session_id"]
        agent_id = "24681357-2468-2468-2468-246813572468"
        fresh_source = source.with_name(source.name.replace(record["agent_session_id"], agent_id))
        self.server.transcripts.source_path.side_effect = lambda provider, cwd, thread: fresh_source if thread == agent_id else source

        def persist() -> None:
            for name, store in (("sessions.json", state["open"]), ("closed_sessions.json", state["closed"])):
                (self.standalone / name).write_text(json.dumps(list(store.values())))

        def receive(request: Request) -> Response | None:
            path = request.url.path
            if request.method == "GET" and path == "/api/projects":
                return None
            if request.method == "GET" and path == "/api/closed":
                return Response(200, json=list(state["closed"].values()))
            if request.method == "GET" and path == "/api/agents/codex/models":
                return Response(200, json={"models": [{"id": name, "reasoning_efforts": [{"value": "high"}]}
                                                      for name in ("model", "better")]})
            if request.method == "POST" and path == "/api/sessions":
                state["created"] = json.loads(request.content)
                self.assertEqual(json.loads(marker.read_text())["session_id"], old)
                staged = {**record, "session_id": "staged-native", "agent_session_id": None,
                          "created_at_est": "2026-12-16T13:22:00", "running": True, "dormant": False}
                if state.get("staged_command"):
                    staged["command"] = state["staged_command"]
                staged.pop("closed_at_est", None)
                state["open"]["staged-native"] = staged
                persist()
                return Response(200, json=staged)
            if request.method == "POST" and path == "/api/sessions/staged-native/prompt":
                self.assertEqual(json.loads(marker.read_text())["session_id"], old)
                state["bootstrap"] = json.loads(request.content)["text"]
                staged = state["open"]["staged-native"]
                staged["agent_session_id"] = agent_id
                fresh_source.write_text(json.dumps({"type": "session_meta", "payload": {
                    "id": agent_id, "cwd": record["cwd"]}}) + "\n")
                persist()
                return Response(200, json={"session": staged, "delivery": state["prompt"], "queued": False,
                                          "prompt_submitted": state["prompt"] != "failed"})
            if request.method == "GET" and path.startswith("/api/sessions/"):
                sid = path.split("/")[-1]
                row = state["open"].get(sid)
                return Response(200, json={**row, "running": row.get("running", True), "dormant": False,
                                           "processing": row.get("processing", False),
                                           "needs_attention": row.get("needs_attention", False)}) if row else Response(404)
            if request.method == "DELETE" and path.startswith("/api/sessions/"):
                sid = path.split("/")[-1]
                if sid == old:
                    self.assertEqual(json.loads(marker.read_text())["session_id"], "staged-native")
                    if state["fail_close"]:
                        return Response(409)
                state["closed"][sid] = {**state["open"].pop(sid), "closed_at_est": "2026-12-16T14:00:00"}
                persist()
                return Response(200, json={"deleted": sid, "socket_removed": True})
            if request.method == "POST" and path == f"/api/sessions/{old}/restart":
                if state["fail_restart"]:
                    return Response(307, headers={"Location": "/api/sessions/foreign/restart"})
                state["restart"] = json.loads(request.content)
                row = state["open"][old]
                updated = state["restart"]
                agent = agent_cli(row["agent_kind"])
                args = [*agent.model_arguments(updated["model_name"]), *shlex.split(updated["additional_args"])]
                if updated["disable_effects"]:
                    args.extend(agent.disable_effect_arguments())
                row["command"] = TerminalSessionManager.append_additional_start_arguments(row["command"], shlex.join(args))
                row["running"] = True
                persist()
                return Response(200, json=row)
            if request.method == "POST" and path == f"/api/closed/{old}/reopen":
                row = state["closed"].pop(old)
                row.pop("closed_at_est", None)
                state["open"][old] = row
                persist()
                return Response(200, json=row)
            self.fail(f"Unexpected lifecycle request: {request.method} {path}")
        self.bridge_hook = receive
        return state

    async def test_standalone_lifecycle_restart_validates_capability_settings_and_attention(self) -> None:
        record, source = self.legacy_fixture()
        state = self.lifecycle_receiver(record, source)
        view = (await self.get()).json()
        cap = view["lifecycle"]
        self.assertTrue(view["legacy_live"])
        self.assertIsNone(view["session"])
        self.assertEqual(cap["backend"], "standalone")
        self.assertEqual((cap["restart_reason"], cap["renew_reason"]), ("", ""))
        self.assertNotEqual(cap["token"], view["legacy_history"]["key"])
        self.assertNotIn(record["session_id"], json.dumps(view))
        state["old"]["needs_attention"] = True
        self.assertIn("attention", (await self.get()).json()["lifecycle"]["restart_reason"])
        self.assertEqual((await self.act("restart", lifecycle_token=cap["token"])).status_code, 409)
        state["old"]["needs_attention"] = False
        question = self.roots["alpha"] / "tasks/parent/leaf/.question.json"
        question.write_text("{}")
        self.assertIn("question", (await self.get()).json()["lifecycle"]["renew_reason"])
        self.assertEqual((await self.act("restart", lifecycle_token=cap["token"])).status_code, 409)
        question.unlink()
        self.assertEqual((await self.act("restart", lifecycle_token="a" * 64)).status_code, 409)
        self.assertEqual((await self.act("restart", lifecycle_token=cap["token"], permission="full-access")).status_code, 422)
        self.assertFalse(any(method == "POST" for method, _, _ in self.bridge_calls))
        state["old"]["running"] = False
        result = await self.act("restart", lifecycle_token=cap["token"], model="codex:better", effort="high")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["legacy_live"])
        self.assertEqual(state["restart"]["permission"], "workspace-write")
        self.assertEqual(state["restart"]["model_name"], "better")
        self.assertEqual(state["open"][record["session_id"]]["agent_session_id"], record["agent_session_id"])
        self.assertIsNone(resolve_session(self.server, "alpha", "parent/leaf"))
        self.server._restart_session.assert_not_awaited()

    async def test_standalone_closed_reopen_uses_original_settings_and_exact_thread(self) -> None:
        record, source = self.legacy_fixture(closed=True)
        state = self.lifecycle_receiver(record, source, closed=True)
        view = (await self.get()).json()
        self.assertTrue(view["lifecycle"]["fixed_settings"])
        self.assertFalse(view["legacy_live"])
        self.assertEqual((await self.act("restart", model="codex:better", effort="high")).status_code, 422)
        self.assertFalse(any(method == "POST" for method, _, _ in self.bridge_calls))
        result = await self.act("restart")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["legacy_live"])
        self.assertEqual(state["open"][record["session_id"]]["agent_session_id"], record["agent_session_id"])
        self.assertEqual([call for call in self.bridge_calls if call[0] == "POST"],
                         [("POST", "/api/closed/legacy-terminal/reopen", None)])
        self.server.manager.reopen_closed_session.assert_not_called()

    async def test_standalone_renew_publishes_then_retries_retirement_and_preserves_history(self) -> None:
        record, source = self.legacy_fixture()
        state = self.lifecycle_receiver(record, source)
        folder = self.roots["alpha"] / "tasks/parent/leaf"
        (folder / "task.md").write_text("Prior work not to replay")
        old = (await self.get()).json()
        state["fail_close"] = True
        result = await self.act("renew")
        self.assertEqual(result.status_code, 200, result.text)
        view = result.json()
        self.assertTrue(view["retirement_pending"])
        self.assertIn("authoritative", view["error"])
        self.assertNotEqual(view["legacy_history"]["key"], old["legacy_history"]["key"])
        self.assertEqual(view["history"][0]["key"], old["legacy_history"]["key"])
        self.assertEqual((await self.bridge_send(old["legacy_history"]["key"])).status_code, 409)
        self.assertEqual(state["created"]["title"], record["title"])
        self.assertEqual(state["created"]["permission"], "workspace-write")
        self.assertEqual(state["created"]["model_name"], "model")
        self.assertIn("model_reasoning_effort", state["created"]["additional_args"])
        self.assertFalse({"command", "session_ref", "fork", "origin_session"} & state["created"].keys())
        self.assertEqual(state["bootstrap"], "Investigate the latest request")
        self.assertNotIn("Prior work not to replay", state["bootstrap"])
        self.assertEqual((await self.act("renew", lifecycle_token=old["lifecycle"]["token"])).status_code, 409)
        state["fail_close"] = False
        retry = await self.act("renew", retry_retirement=True)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertFalse(retry.json()["retirement_pending"])
        self.assertEqual(sum(call[:2] == ("POST", "/api/sessions") for call in self.bridge_calls), 1)
        self.assertEqual((await self.legacy_page(view["history"][0]["key"])).status_code, 200)
        (folder / LegacyCoordinator.MARKER).write_text('{"session_id":"staged-native"}')
        self.assertEqual((await self.get()).json()["history"][0]["key"], old["legacy_history"]["key"])
        (self.roots["alpha"] / "tasks/other/leaf" / LegacyCoordinator.MARKER).write_text('{"session_id":"legacy-terminal"}')
        self.assertEqual((await self.get("other/leaf")).json()["state"], "unavailable")
        self.assertIn(record["session_id"], state["closed"])
        self.server._create_session.assert_not_awaited()

    async def test_standalone_unconfirmed_renew_keeps_original_and_quarantines_retries(self) -> None:
        record, source = self.legacy_fixture()
        state = self.lifecycle_receiver(record, source)
        state["prompt"] = "unconfirmed"
        marker = self.roots["alpha"] / "tasks/parent/leaf" / LegacyCoordinator.MARKER
        before = marker.read_bytes()
        result = await self.act("renew")
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(marker.read_bytes(), before)
        self.assertIn(record["session_id"], state["open"])
        self.assertTrue((await self.get()).json()["legacy_live"])
        self.assertIn("unresolved", (await self.get()).json()["lifecycle"]["renew_reason"])
        self.assertEqual((await self.act("renew")).status_code, 409)
        self.assertEqual(sum(call[:2] == ("POST", "/api/sessions") for call in self.bridge_calls), 1)
        self.assertNotIn(("DELETE", "/api/sessions/legacy-terminal", None), self.bridge_calls)

    async def test_standalone_restart_redirect_is_not_followed_or_retried(self) -> None:
        record, source = self.legacy_fixture()
        state = self.lifecycle_receiver(record, source)
        state["fail_restart"] = True
        self.assertEqual((await self.act("restart")).status_code, 409)
        self.assertEqual((await self.act("restart")).status_code, 409)
        self.assertEqual([call[1] for call in self.bridge_calls if call[0] == "POST"], ["/api/sessions/legacy-terminal/restart"])

    async def test_standalone_closed_renew_never_reopens_or_retires_the_old_closed_row(self) -> None:
        record, source = self.legacy_fixture(closed=True)
        state = self.lifecycle_receiver(record, source, closed=True)
        result = await self.act("renew")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(result.json()["retirement_pending"])
        self.assertEqual(state["closed"][record["session_id"]], record)
        self.assertEqual([path for method, path, _ in self.bridge_calls if method in {"POST", "DELETE"}],
                         ["/api/sessions", "/api/sessions/staged-native/prompt"])

    async def test_standalone_renew_refuses_unsafe_staged_permissions_before_prompt(self) -> None:
        record, source = self.legacy_fixture()
        state = self.lifecycle_receiver(record, source)
        state["staged_command"] = record["command"].replace("--sandbox workspace-write",
                                                            "--dangerously-bypass-approvals-and-sandbox")
        result = await self.act("renew")
        self.assertEqual(result.status_code, 409, result.text)
        self.assertNotIn("bootstrap", state)
        self.assertEqual([path for method, path, _ in self.bridge_calls if method == "POST"], ["/api/sessions"])
        self.assertTrue((await self.get()).json()["legacy_live"])
        self.assertIn("unresolved", (await self.get()).json()["lifecycle"]["renew_reason"])

    async def test_prompt_exact_binding_and_no_steer_into_bootstrap(self) -> None:
        sid = await self.play()
        submit = {"id": "parent/leaf", "session_id": sid, "text": " first message ", "after_bootstrap": True}
        self.server._recent_assistant_turns.return_value = []
        with patch.object(self.server.live[sid].agent_state, "fixture_busy", True):
            response = await self.client.post("/api/at/sessions/prompt?project=alpha", json=submit)
            self.assertEqual(response.status_code, 425, response.text)
        self.server._submit_prompt.assert_awaited_once()
        self.server._recent_assistant_turns.return_value = [{"text": "ready"}]
        self.assertEqual((await self.client.post("/api/at/sessions/prompt?project=alpha",
                                                 json={**submit, "id": "other/leaf"})).status_code, 409)
        self.assertEqual((await self.client.post("/api/at/sessions/prompt?project=alpha", json=submit)).status_code, 200)
        self.assertEqual(self.server._submit_prompt.call_args.args[1].text, " first message ")
