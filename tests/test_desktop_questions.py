import asyncio
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Request, Response

from agentoon.board import Board, BoardAction
from agentoon.code_tools import CodeTools
from agentoon.completion import Completion
from agentoon.config import Provider, Route
from agentoon.deck import Deck
from agentoon.desktop.questions import install
from agentoon.desktop.sessions import Binding, Bindings, Generation, Ticket
from agentoon.labels import TaskLabel
from agentoon.providers import TermDeck
from agentoon.trace import PromptTrace
from agentoon.work_tools import Question, QuestionStore, QuestionTerminal, WorkTools
from agentoon.workspace import SESSION, DomainSession, Workspace
from termdeck.config import TermdeckConfig
from termdeck.models import PromptDelivery, SessionRecord
from termdeck.pty_process import PtyProcess
from termdeck.session_manager import ManagedSession, TerminalSessionManager


class QuestionFixture(unittest.IsolatedAsyncioTestCase):
    created: str = "2026-12-16 10:00:00"

    async def asyncSetUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix="desktop-questions-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.alpha, self.beta = self.project("alpha"), self.project("beta")
        self.native = AsyncMock(return_value=PromptDelivery(False, "confirmed"))
        self.native_bridge = AsyncMock(side_effect=self.submit_native)
        self.closed: list[dict[str, object]] = []
        runtime = self.root / "runtime"
        runtime.mkdir()
        state = patch.object(TermdeckConfig, "DATA_DIR", runtime)
        state.start()
        self.addCleanup(state.stop)
        self.manager = SimpleNamespace(
            registry=SimpleNamespace(root_for={"alpha": str(self.alpha.root), "beta": str(self.beta.root)}.get),
            _sessions={}, _processing_state=lambda _: False, submit_existing_prompt=self.native_bridge,
            list_closed_sessions=lambda _: self.closed)
        self.server = SimpleNamespace(manager=self.manager, _now_stamp=lambda _: "answer-stamp",
                                      desktop_mode=True, desktop_project="beta")
        self.client = self.browser()
        self.addAsyncCleanup(self.client.aclose)
        self.environment = patch.dict(os.environ, {"AGENTOON_DESKTOP_PORT": "18550", "TERMDECK_PROJECT": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        native_reads = patch("httpx.get", side_effect=self.native_read)
        self.native_reads = native_reads.start()
        self.addCleanup(native_reads.stop)

    async def submit_native(self, session: SimpleNamespace, prompt: str, bracketed: bool,
                            recheck: Callable[[], AbstractContextManager[None]]) -> PromptDelivery:
        with recheck():
            pass
        return await self.native(session.record.session_id, prompt, bracketed)

    def native_read(self, url: str, *, timeout: float, trust_env: bool, follow_redirects: bool) -> Response:
        self.assertTrue(url.startswith("http://127.0.0.1:18550/api/sessions/"))
        self.assertFalse(trust_env or follow_redirects)
        self.assertLessEqual(timeout, 2)
        session = self.manager._sessions.get(url.rsplit("/", 1)[-1])
        request = Request("GET", url)
        if session is None:
            return Response(404, request=request)
        return Response(200, request=request, json={**vars(session.record), "running": session.running,
                                                   "dormant": session.dormant})

    def project(self, name: str) -> Workspace:
        root = self.root / name
        root.mkdir()
        Workspace.initialize(root)
        return Workspace(root, termdeck_port=18550)

    def browser(self) -> AsyncClient:
        app = FastAPI()
        install(app, self.server)
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    def owner(self, project: Workspace, name: str, session: str, worker: bool = False, *,
              followup: bool = False, provider: Provider = "codex", publish: bool = True) -> WorkTools:
        task = project.task(name)
        task.mkdir(parents=True)
        Workspace.save(task / "task.md", "Goal")
        work = WorkTools(project, task)
        work.interactive = True
        route = Route(provider=provider, name="fixture", effort="high")
        terminal = QuestionTerminal(project=project.root.name, provider=provider, conversation=f"agent-{session}",
                                    created=self.created)
        if worker:
            turn = task / ".turns" / "abc" if followup else task
            if turn != task:
                turn.mkdir(parents=True)
                Workspace.save(turn / "task.md", "Related goal")
            reply = turn / ".final.reply"
            binding = Completion.prepare(project, task, reply, not followup, True, False)
            Workspace.save(turn / ".termdeck.json", json.dumps({
                "completion": binding.model_dump(), "session_id": session, "since": "initial",
                "route": route.model_dump(), QuestionTerminal.receipt_key: terminal.model_dump()}))
            work.completion = binding
        else:
            Workspace.save(task / ".coordinator.json", json.dumps({"session_id": session}))
            if publish:
                self.publish_coordinator(project, name, session, route)
        self.manager._sessions[session] = SimpleNamespace(
            running=True, dormant=False, detached_live=False, lazy_start_pending=False, attention_required=False, cli_title="",
            prompt_going_in=False, prompt_submit_lock=None, command_interaction_lock=asyncio.Lock(),
            record=SimpleNamespace(session_id=session, cwd=str(project.root), project=project.root.name,
                                   worktree_id="root", agent_kind=provider, agent_session_id=f"agent-{session}",
                                   created_at_est=self.created, worktree_path=None, worktree_managed=False,
                                   imported_transcript_id=None, fork_parent_agent_session_id=None))
        return work

    def publish_coordinator(self, project: Workspace, name: str, session: str, route: Route) -> None:
        slug = project.root.name
        ticket = Ticket(project, slug, name, project.task(name), "task", True, False, (project.root,))
        generation = Generation(session_id=session, route=route, agent_session_id=f"agent-{session}",
                                created_at_est=self.created, bootstrap_since="start")
        Bindings.write(ticket, Binding(root=str(project.root), project=slug, id=name, current=generation))

    def ask(self, work: WorkTools, session: str, *, blocking: bool = True) -> Question:
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": session, "TERMDECK_PROJECT": work.project.root.name}):
            result = work.ask_user("Choose a route", ["North", "South"], "North", blocking)
        question = Question.load(work.project, work.folder)
        self.assertIn(f"#{question.number}", result)
        self.assertIn("Waiting" if blocking else "independent", result)
        return question

    async def post(self, question: Question, answer: str = "North", slug: str = "alpha", *, revision: str = "") -> Response:
        return await self.client.post(f"/api/at/questions/{question.number}/answer",
                                      params={"project": slug}, json={"revision": revision or question.revision, "answer": answer})

    async def questions(self, slug: str = "alpha") -> list[dict[str, object]]:
        response = await self.client.get("/api/at/questions", params={"project": slug})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["count"], len(response.json()["questions"]))
        return response.json()["questions"]

    async def wait_state(self, state: str) -> dict[str, object]:
        for _ in range(60):
            questions = await self.questions()
            if questions and questions[0]["status"] == state:
                return questions[0]
            await asyncio.sleep(.025)
        self.fail(f"Question did not reach {state}")

    async def deck_http(self, route: str, payload: dict[str, str]) -> dict[str, str]:
        response = await self.client.post(f"/api/{route}", json=payload)
        if response.status_code != 200:
            raise RuntimeError("Mock deck did not deliver")
        return response.json()

    async def test_counter_owner_registration_and_racing_workers(self) -> None:
        workers = [self.owner(self.alpha, f"job-{index}", "assigned", index % 2 == 0) for index in range(8)]
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "assigned", "TERMDECK_PROJECT": "alpha"}), ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda work: work.ask_user("Concurrent?"), workers))
        numbers = {Question.load(self.alpha, work.folder).number for work in workers}
        self.assertEqual(numbers, set(range(1, 9)))
        self.assertEqual(len(results), 8)
        current = self.owner(self.alpha, "fresh", "fresh")
        with patch.object(QuestionStore, "bootstrap_checks", 2), self.assertRaisesRegex(ValueError, "exact task"):
            self.ask(current, "wrong-terminal")
        self.assertEqual(self.ask(current, "fresh").number, 9)
        for interactive, expected in ((True, {"request", "ask", "final_answer", "answer_question", "cancel_question"}), (False, set())):
            names: set[str] = set()
            registry = SimpleNamespace(tool=lambda **_: lambda callback: names.add(callback.__name__))
            WorkTools(self.alpha, current.folder).register(registry, interactive)
            self.assertEqual(names & {"ask_user", "ask", "cancel_question", "request", "respond", "final_answer", "answer_question", "cancel_request"}, expected)
        tools = CodeTools(self.alpha.root, self.alpha.config.tools, False, False, operations_only=True)
        tools.add_operations(self.alpha.root, "fresh", False)
        tools.add_reader(self.alpha.root, "fresh")
        for server in tools.servers.values():
            server["args"].append("--interactive")
        with patch.dict(os.environ, {"AGENTOON_DESKTOP_PORT": ""}):
            codex = " ".join(tools.arguments("codex"))
            claude = " ".join(tools.arguments("claude"))
        self.assertIn('"TERMDECK_SESSION_ID": "${TERMDECK_SESSION_ID}"', claude)
        for name in tools.servers:
            self.assertIn(f'mcp_servers.{name}.env_vars=["TERMDECK_SESSION_ID"]', codex)
            self.assertIn(f"mcp_servers.{name}.tools.cancel_question", codex)
            self.assertIn(f"mcp__{name}__*", claude)

    async def test_real_desktop_coordinator_binding_generation(self) -> None:
        work = self.owner(self.alpha, "root", "current", provider="claude", publish=False)
        route = Route(provider="claude", name="fixture", effort="high")
        with patch.object(QuestionStore, "bootstrap_checks", 3):
            with self.assertRaisesRegex(ValueError, "exact task"):
                self.ask(work, "current")
        waiting = asyncio.create_task(asyncio.to_thread(self.ask, work, "current"))
        await asyncio.sleep(.025)
        self.assertFalse(waiting.done())
        with Completion.question_guard(self.alpha, work.folder):
            self.publish_coordinator(self.alpha, "root", "current", route)
        question = await asyncio.wait_for(waiting, 1)
        self.manager._sessions["current"].record.agent_session_id = "replacement"
        self.assertEqual((await self.post(question)).status_code, 409)
        self.native.assert_not_awaited()
        self.manager._sessions["current"].record.agent_session_id = "agent-current"
        self.assertEqual((await self.post(question)).json(), {"status": "delivered"})

    async def test_inbox_project_isolation_retries_and_unconfirmed(self) -> None:
        alpha = self.owner(self.alpha, "root/child", "alpha-terminal")
        beta = self.owner(self.beta, "other", "other-terminal")
        question = self.ask(alpha, "alpha-terminal")
        other = self.ask(beta, "other-terminal")
        self.assertEqual(question.number, other.number)
        self.assertEqual((await self.client.get("/api/at/questions")).status_code, 400)
        self.assertEqual((await self.post(question, slug="beta")).status_code, 409)
        self.assertEqual((await self.post(question, answer="  ")).status_code, 422)
        self.assertEqual((await self.post(question, answer="bad\x1btext")).status_code, 422)
        self.native.assert_not_awaited()

        control = BoardAction(action="answer", name="root/child", token=question.token, answer="North")
        with self.assertRaisesRegex(ValueError, "desktop Questions"):
            await Board(self.alpha, 18550).answer(alpha.folder, control)

        self.native.side_effect = [PromptDelivery(False, "failed"), PromptDelivery(False, "confirmed"),
                                   RuntimeError("Connection interrupted")]
        self.assertEqual((await self.post(question)).status_code, 409)
        reopened = (await self.questions())[0]
        self.assertTrue(reopened["can_answer"])
        self.assertEqual(reopened["status"], "error")
        self.assertNotEqual(reopened["revision"], question.revision)
        self.assertEqual((await self.post(question)).status_code, 409)
        self.assertEqual((await self.post(question, answer="  North\nvia the bridge  ",
                                          revision=reopened["revision"])).status_code, 200)
        self.native.assert_awaited_with("alpha-terminal", "User answer to Agentoon question #1:\nNorth\nvia the bridge", True)
        self.assertEqual(await self.questions(), [])
        self.assertEqual((await self.post(question)).status_code, 409)
        self.assertEqual((await self.post(other, slug="beta")).status_code, 409)
        self.assertEqual((await self.questions("beta"))[0]["status"], "unconfirmed")
        self.assertEqual((await self.post(other, slug="beta")).status_code, 409)
        self.assertEqual(self.native.await_count, 3)

    async def test_cancel_answer_race_and_interrupted_retirement(self) -> None:
        work = self.owner(self.alpha, "worker", "worker-terminal", worker=True, followup=True)
        completion = work.completion
        question = self.ask(work, "worker-terminal", blocking=False)
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "wrong-terminal"}):
            with self.assertRaises(ValueError):
                work.cancel_question(question.number)
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "worker-terminal"}), patch.object(
                Completion, "retire_question", side_effect=OSError("interrupted retirement")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                work.cancel_question(question.number)
        receipt = completion.receipt(self.alpha, work.folder)
        self.assertEqual(receipt["answer_round"], 1)
        self.assertEqual(receipt["since"], "initial")
        self.assertEqual(receipt["retired_question"]["token"], question.token)
        self.assertEqual(await self.questions(), [])
        self.assertEqual((await self.post(question)).status_code, 409)
        replacement = self.ask(work, "worker-terminal")
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "worker-terminal"}):
            answer, cancelled = await asyncio.gather(self.post(replacement),
                                                     asyncio.to_thread(self.cancel, work, replacement.number))
        self.assertNotEqual(answer.status_code == 200, cancelled)
        if not cancelled:
            self.assertIsNotNone(Question.load(self.alpha, work.folder))
            return
        completion.recover(self.alpha, work.folder, 1)
        self.assertIsNone(Question.load(self.alpha, work.folder))
        work.finish_work("Done after cancellation")
        self.native.assert_not_awaited()

    @staticmethod
    def cancel(work: WorkTools, number: int) -> bool:
        try:
            work.cancel_question(number)
        except ValueError:
            return False
        return True

    async def test_managed_queue_reload_definite_retry_and_confirmed_round(self) -> None:
        work = self.owner(self.alpha, "worker", "worker-terminal", worker=True, followup=True)
        completion = work.completion
        question = self.ask(work, "worker-terminal")
        pending = completion.path(self.alpha, work.folder).parent / ".termdeck.json"
        receipt = completion.receipt(self.alpha, work.folder)
        self.native.side_effect = [PromptDelivery(False, "failed"), PromptDelivery(False, "confirmed")]
        responses = await asyncio.gather(self.post(question), self.post(question))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        self.native.assert_not_awaited()
        async with self.browser() as remounted:
            snapshot = await remounted.get("/api/at/questions", params={"project": "alpha"})
            row = snapshot.json()["questions"][0]
            self.assertEqual(row["status"], "queued")
            self.assertFalse({"token", "answer", "owner", "terminal", "claim"} & row.keys())

        async def finish_after_delivery(*_: object) -> float:
            work.finish_work("Worker continued")
            return 0.0

        with patch.object(Deck, "request", side_effect=self.deck_http), patch.object(
                TermDeck, "check_worker", side_effect=finish_after_delivery):
            monitor = asyncio.create_task(TermDeck.interactive_result(None, self.alpha, work.folder, pending, receipt, None))
            try:
                reopened = await self.wait_state("error")
                self.assertTrue(reopened["can_answer"])
                self.assertEqual(reopened["number"], question.number)
                self.assertEqual((await self.post(question)).status_code, 409)
                self.assertEqual((await self.post(question, "South", revision=reopened["revision"])).status_code, 200)
                text = await asyncio.wait_for(monitor, 4)
                self.assertEqual(json.loads(text)["answer"], "Worker continued")
            finally:
                monitor.cancel()
        self.assertEqual(receipt["answer_round"], 1)
        self.assertEqual(receipt["since"], "answer-stamp")
        self.assertEqual(self.native.await_count, 2)
        self.native.assert_awaited_with("worker-terminal", f"User answer to Agentoon question #{question.number}:\nSouth", True)

    async def test_projection_recovery_and_monitor_reloads_cancelled_receipt(self) -> None:
        work = self.owner(self.alpha, "worker", "worker-terminal", worker=True)
        binding = work.completion
        reply = binding.path(self.alpha, work.folder)
        pending = reply.parent / ".termdeck.json"
        old = binding.receipt(self.alpha, work.folder)
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "worker-terminal"}), patch(
                "agentoon.completion.os.link", side_effect=OSError("projection interrupted")):
            with self.assertRaisesRegex(OSError, "projection interrupted"):
                work.ask_user("Interrupted?")
        self.assertIsNone(Question.load(self.alpha, work.folder))
        self.assertEqual((await self.questions())[0]["number"], 1)
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "worker-terminal"}):
            self.assertTrue(self.cancel(work, 1))
            replacement = self.ask(work, "worker-terminal")
            self.assertEqual(replacement.number, 2)
            with Completion.question_guard(self.alpha, work.folder):
                binding.retire_question(self.alpha, work.folder, 0, old.get("waiting", "unused"))
            self.assertEqual(Question.load(self.alpha, work.folder).token, replacement.token)
            self.assertTrue(self.cancel(work, 2))
        work.finish_work("Finished without an answer")
        result = await TermDeck.interactive_result(None, self.alpha, work.folder, pending, old, None)
        self.assertEqual(old["answer_round"], 2)
        self.assertEqual(old["since"], "initial")
        self.assertEqual(json.loads(result)["answer"], "Finished without an answer")
        self.native.assert_not_awaited()

    async def test_waiting_monitor_recovers_cancel_before_cleanup_and_reacquires_slot(self) -> None:
        work = self.owner(self.alpha, "worker", "worker-terminal", worker=True)
        binding = work.completion
        pending = binding.path(self.alpha, work.folder).parent / ".termdeck.json"
        question = self.ask(work, "worker-terminal")
        receipt = binding.receipt(self.alpha, work.folder)
        slots = asyncio.Semaphore(0)

        async def finish_after_cancel(*_: object) -> float:
            self.assertIsNone(Question.load(self.alpha, work.folder))
            work.finish_work("Cancelled")
            return 0.0

        with patch.object(TermDeck, "check_worker", side_effect=finish_after_cancel):
            monitor = asyncio.create_task(TermDeck.interactive_result(None, self.alpha, work.folder, pending,
                                                                     receipt, slots))
            await asyncio.sleep(.025)
            self.assertFalse(slots.locked())
            with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "worker-terminal"}), patch.object(
                    Completion, "retire_question", side_effect=OSError("interrupted retirement")):
                with self.assertRaises(OSError):
                    work.cancel_question(question.number)
            self.assertIsNotNone(Question.load(self.alpha, work.folder))
            result = await asyncio.wait_for(monitor, 3)
        self.assertEqual(json.loads(result)["answer"], "Cancelled")
        self.assertEqual(receipt["since"], "initial")
        self.assertTrue(slots.locked())
        self.native.assert_not_awaited()

    async def test_claim_interruption_no_resend_and_legacy_fail_closed(self) -> None:
        work = self.owner(self.alpha, "worker", "worker-terminal", worker=True)
        question = self.ask(work, "worker-terminal")
        self.assertEqual((await self.post(question)).status_code, 200)
        binding = work.completion
        pending = binding.path(self.alpha, work.folder).parent / ".termdeck.json"
        for _ in range(2):
            receipt = binding.receipt(self.alpha, work.folder)
            with patch.object(Deck, "request", side_effect=RuntimeError("Interrupted before response")) as transport:
                monitor = asyncio.create_task(TermDeck.interactive_result(None, self.alpha, work.folder, pending, receipt, None))
                try:
                    await self.wait_state("unconfirmed")
                finally:
                    monitor.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await monitor
            self.assertEqual(transport.await_count, 1 if _ == 0 else 0)
            self.assertEqual(receipt["since"], "initial")
        self.assertEqual((await self.post(question)).status_code, 409)
        legacy = self.owner(self.alpha, "legacy", "legacy-terminal")
        Question(token="old", question="Legacy?", blocking=True, options=[], recommendation="").save(legacy.folder)
        self.assertEqual(len(await self.questions()), 1)
        self.native.assert_not_awaited()

    async def test_stale_receipt_and_ambiguous_native_records_are_not_delivered(self) -> None:
        work = self.owner(self.alpha, "worker", "assigned", worker=True)
        question = self.ask(work, "assigned")
        impostor = self.owner(self.alpha, "impostor", "impostor")
        self.publish_coordinator(self.alpha, "impostor", "assigned", Route(provider="codex", name="fixture", effort="high"))
        self.assertEqual((await self.post(question)).status_code, 409)
        self.publish_coordinator(self.alpha, "impostor", "impostor", Route(provider="codex", name="fixture", effort="high"))
        self.manager._sessions["assigned"].record.cwd = str(self.beta.root)
        self.assertEqual((await self.post(question)).status_code, 409)
        self.manager._sessions["assigned"].record.cwd = str(self.alpha.root)
        receipt = work.completion.receipt(self.alpha, work.folder)
        receipt["session_id"] = "impostor"
        Workspace.save(work.folder / ".termdeck.json", json.dumps(receipt))
        self.assertEqual((await self.post(question)).status_code, 409)
        self.native.assert_not_awaited()

    async def test_desktop_launch_pins_exact_generation_and_resume_never_refreshes(self) -> None:
        work = self.owner(self.alpha, "worker", "original", worker=True)
        binding = work.completion
        reply = binding.path(self.alpha, work.folder)
        pending = reply.parent / ".termdeck.json"
        pending.unlink()
        route = Route(provider="codex", name="fixture", effort="high")
        native = {"session_id": "original", "since": "first", "project": "alpha", "agent_kind": "codex",
                  "created_at_est": self.created, "cwd": str(self.alpha.root), "worktree_id": "root",
                  "agent_session_id": "agent-original"}
        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=None)
        manager.__aexit__ = AsyncMock(return_value=False)
        pin = {"project": "alpha", "provider": "codex", "created": self.created, "conversation": "agent-original"}
        spawn = AsyncMock(return_value=native)
        stop = AsyncMock(side_effect=RuntimeError("Pause fixture monitor"))
        with patch.dict(os.environ, {"TERMDECK_PROJECT": "alpha"}), patch.object(
                TermDeck, "client", return_value=manager), patch.object(
                PromptTrace, "listen", return_value=manager), patch.object(TermDeck, "call", spawn), patch.object(
                TermDeck, "interactive_result", stop):
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "Pause fixture"):
                    await TermDeck.run(self.alpha.root, work.folder, route, "Goal", False, reply,
                                       label=TaskLabel("scope", "action"), completion=binding)
                self.assertEqual(binding.receipt(self.alpha, work.folder)[QuestionTerminal.receipt_key], pin)
        self.assertEqual([call.args[1] for call in spawn.await_args_list], ["spawn_agent"])
        question = self.ask(work, "original")
        self.assertEqual(question.owner.terminal.model_dump(), pin)
        self.manager._sessions["original"].record.agent_session_id = "before-queue-replacement"
        self.assertEqual((await self.post(question)).status_code, 409)
        self.native_bridge.assert_not_awaited()
        self.manager._sessions["original"].record.agent_session_id = "agent-original"
        with patch.dict(os.environ, {"TERMDECK_SESSION_ID": "original", "TERMDECK_PROJECT": "alpha"}):
            self.assertTrue(self.cancel(work, question.number))
            receipt = binding.receipt(self.alpha, work.folder)
            receipt.pop(QuestionTerminal.receipt_key)
            Workspace.save(pending, json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "generation was not recorded"):
                work.ask_user("An old desktop receipt cannot create a numbered question")
            with patch.dict(os.environ, {"AGENTOON_DESKTOP_PORT": ""}):
                work.ask_user("A legacy board question still works")
        legacy = Question.load(self.alpha, work.folder)
        self.assertIsNone(legacy.number)
        await Board(self.alpha, 18550).answer(work.folder, BoardAction(
            action="answer", name="worker", token=legacy.token, answer="legacy"))
        self.assertEqual(Question.load(self.alpha, work.folder).answer, "legacy")

    async def test_missing_or_mismatched_spawn_generation_never_backfills(self) -> None:
        route = Route(provider="codex", name="fixture", effort="high")
        native = {"session_id": "original", "since": "first", "project": "alpha", "agent_kind": "codex",
                  "created_at_est": self.created, "cwd": str(self.alpha.root), "worktree_id": "root",
                  "agent_session_id": "agent-original"}
        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=None)
        manager.__aexit__ = AsyncMock(return_value=False)
        conversation = DomainSession(package=".", route=route, backend="termdeck", native_memory=False,
                                     session_id="agent-original")
        invalid = ({"agent_session_id": None}, {"agent_session_id": "wrong-conversation"},
                   {"created_at_est": ""}, {"cwd": str(self.alpha.root / ".." / "alpha")},
                   {"project": "beta"}, {"worktree_id": "other"}, {"agent_kind": "claude"})
        for index, fields in enumerate(invalid):
            with self.subTest(fields=fields):
                work = self.owner(self.alpha, f"worker-{index}", "original", worker=True, followup=True)
                binding = work.completion
                reply = binding.path(self.alpha, work.folder)
                (reply.parent / ".termdeck.json").unlink()
                spawn = AsyncMock(side_effect=[{**native, **fields}, native, {}])
                with patch.dict(os.environ, {"TERMDECK_PROJECT": "alpha", "TERMDECK_SESSION_ID": "original"}), patch.object(
                        TermDeck, "client", return_value=manager), patch.object(
                        PromptTrace, "listen", return_value=manager), patch.object(TermDeck, "call", spawn), patch.object(
                        TermDeck, "interactive_result", side_effect=RuntimeError("Pause")):
                    with self.assertRaisesRegex(RuntimeError, "Pause"):
                        await TermDeck.run(self.alpha.root, work.folder, route, "Goal", False, reply,
                                           session=conversation, label=TaskLabel("scope", "action"), completion=binding)
                    self.assertNotIn(QuestionTerminal.receipt_key, binding.receipt(self.alpha, work.folder))
                    self.assertEqual(spawn.await_args_list[0].kwargs["session_ref"], "agent-original")
                    self.assertEqual(spawn.await_count, 1)
                    with self.assertRaisesRegex(ValueError, "generation was not recorded"):
                        work.ask_user("No pin")
                    work.finish_work("MCP completion still works")
                with patch.dict(os.environ, {"TERMDECK_PROJECT": "alpha"}), patch.object(
                        TermDeck, "client", return_value=manager), patch.object(
                        PromptTrace, "listen", return_value=manager), patch.object(TermDeck, "call", spawn):
                    await TermDeck.run(self.alpha.root, work.folder, route, "Goal", False, reply, session=conversation,
                                       label=TaskLabel("scope", "action"), completion=binding)
                accepted = json.loads(reply.with_suffix(".agent.json").read_text())
                self.assertNotIn(QuestionTerminal.receipt_key, accepted)
                self.assertEqual(accepted["agent_session_id"], "agent-original")

    async def test_named_followup_can_answer_despite_earlier_closed_conversation(self) -> None:
        work = self.owner(self.alpha, "worker", "resumed", worker=True, followup=True)
        binding = work.completion
        turn = binding.path(self.alpha, work.folder).parent
        pending = turn / ".termdeck.json"
        receipt = binding.receipt(self.alpha, work.folder)
        saved = DomainSession(package=".", route=Route.model_validate(receipt["route"]), backend="termdeck",
                              native_memory=False, session_id="agent-resumed")
        Workspace.save(work.folder / SESSION, saved.model_dump_json())
        closed = SessionRecord(session_id="earlier", title="Earlier run", title_user_set=False, command="codex",
                               cwd=str(self.alpha.root), agent_kind="codex", agent_session_id=saved.session_id,
                               created_at_est="2026-12-16 09:00:00", draft="", project="alpha").to_dict()
        closed["closed_at_est"] = "2026-12-16 09:30:00"
        self.closed.append(closed)
        question = self.ask(work, "resumed")

        self.closed.append({**closed, "session_id": "resumed"})
        self.assertEqual((await self.post(question)).status_code, 409)
        self.closed.pop()
        active = self.manager._sessions["resumed"]
        self.manager._sessions["duplicate"] = SimpleNamespace(
            record=SimpleNamespace(**{**vars(active.record), "session_id": "duplicate"}))
        self.assertEqual((await self.post(question)).status_code, 409)
        del self.manager._sessions["duplicate"]
        self.native.assert_not_awaited()
        self.assertEqual((await self.post(question)).json(), {"status": "queued"})

        async def finish(*_: object) -> float:
            work.finish_work("Confirmed resumed terminal only")
            return 0

        with patch.object(Deck, "request", side_effect=self.deck_http), patch.object(
                TermDeck, "check_worker", side_effect=finish):
            result = await asyncio.wait_for(TermDeck.interactive_result(
                None, self.alpha, work.folder, pending, receipt, None), 3)
        self.assertEqual(json.loads(result)["answer"], "Confirmed resumed terminal only")
        self.native.assert_awaited_once_with("resumed", f"User answer to Agentoon question #{question.number}:\nNorth", True)

    async def test_ask_and_cancel_require_current_native_generation(self) -> None:
        for worker, sid in ((True, "managed"), (False, "coordinator")):
            with self.subTest(worker=worker):
                work = self.owner(self.alpha, sid, sid, worker=worker)
                terminal = self.manager._sessions[sid]
                record = terminal.record
                path = work.folder / Question.filename
                sequence = self.alpha.root / ".agentoon/questions/sequence"
                before = sequence.read_bytes() if sequence.exists() else None
                with patch.dict(os.environ, {"TERMDECK_PROJECT": "alpha", "TERMDECK_SESSION_ID": sid}):
                    record.agent_session_id = "replacement"
                    with self.assertRaisesRegex(ValueError, "exact task"):
                        work.ask_user("Replaced")
                    del self.manager._sessions[sid]
                    with self.assertRaisesRegex(ValueError, "exact task"):
                        work.ask_user("Absent")
                    self.assertFalse(path.exists())
                    self.assertEqual(sequence.read_bytes() if sequence.exists() else None, before)

                    record.agent_session_id = f"agent-{sid}"
                    self.manager._sessions[sid] = terminal
                    question = self.ask(work, sid)
                    saved = path.read_bytes()
                    receipt = work.completion.receipt(self.alpha, work.folder) if worker else None
                    record.agent_session_id = "replacement"
                    with self.assertRaisesRegex(ValueError, "exact task"):
                        work.cancel_question(question.number)
                    record.agent_session_id = f"agent-{sid}"
                    terminal.running = False
                    with self.assertRaisesRegex(ValueError, "exact task"):
                        work.cancel_question(question.number)
                    self.assertEqual(path.read_bytes(), saved)
                    if worker:
                        self.assertEqual(work.completion.receipt(self.alpha, work.folder), receipt)
                    terminal.running = True
                    self.assertTrue(self.cancel(work, question.number))

    async def test_ask_rechecks_round_after_unlocked_native_read(self) -> None:
        work = self.owner(self.alpha, "worker", "worker", worker=True)
        binding = work.completion
        path = work.folder / ".termdeck.json"

        def advance(url: str, **options: object) -> Response:
            with Completion.question_guard(self.alpha, work.folder):
                receipt = binding.receipt(self.alpha, work.folder)
                receipt["answer_round"] = 1
                Workspace.save(path, json.dumps(receipt))
            return self.native_read(url, **options)

        with patch.dict(os.environ, {"TERMDECK_PROJECT": "alpha", "TERMDECK_SESSION_ID": "worker"}), patch(
                "httpx.get", side_effect=advance):
            with self.assertRaisesRegex(ValueError, "exact task"):
                work.ask_user("Round changed")
        self.assertIsNone(Question.load(self.alpha, work.folder))
        self.assertEqual(binding.receipt(self.alpha, work.folder)["answer_round"], 1)

    async def test_reloaded_binding_refuses_enter_after_paste_and_retry(self) -> None:
        for boundary, expected_enters in (("ready", 0), ("paste", 0), ("retry", 1)):
            with self.subTest(boundary=boundary):
                await self.stale_prompt_boundary(boundary, expected_enters)

    async def stale_prompt_boundary(self, boundary: str, expected_enters: int) -> None:
        sid = f"boundary-{boundary}"
        work = self.owner(self.alpha, sid, sid, worker=True)
        binding = work.completion
        pending = binding.path(self.alpha, work.folder).parent / ".termdeck.json"
        initial = binding.receipt(self.alpha, work.folder)
        question = self.ask(work, sid)
        self.assertEqual((await self.post(question)).status_code, 200)
        store = QuestionStore(self.alpha, work.folder, "alpha")
        with Completion.question_guard(self.alpha, work.folder):
            queued = store.current(question.number)
            store.claim_answer(queued)

        fields = vars(self.manager._sessions[sid].record)
        record = SessionRecord(title="", title_user_set=False, command="codex", draft="", **fields)
        live = ManagedSession(record)
        live.proc = MagicMock(alive=True)
        native = TerminalSessionManager.__new__(TerminalSessionManager)
        native._sessions = {sid: live}
        native.registry = self.manager.registry
        native._closed_store = SimpleNamespace(load_all=lambda: [])
        native._transcript_service = object()
        native.replay = SimpleNamespace(schedule_checkpoint=MagicMock())
        agent = MagicMock()
        agent.prepare_composer_clear = AsyncMock(return_value="")
        agent.prompt_blocked_by.return_value = ""
        agent.has_pending_question.return_value = False
        agent.in_escapable_mode.return_value = False

        def invalidate() -> None:
            current = binding.receipt(self.alpha, work.folder)
            Workspace.save(pending, json.dumps({**current, "waiting": "replaced-token"}))

        async def readiness(_: ManagedSession) -> None:
            if boundary == "ready":
                invalidate()

        async def settle(_: ManagedSession) -> None:
            if boundary == "paste":
                invalidate()

        def confirm(*_: object) -> bool:
            if boundary == "retry":
                invalidate()
            return False

        route = f"at/questions/{question.number}/deliver?project=alpha"
        with patch.object(self.server, "manager", native), patch("termdeck.session_manager.agents.agent_cli",
                return_value=agent), patch.object(native, "_wait_for_prompt_ready", side_effect=readiness), patch.object(
                native, "_wait_for_paste_to_settle", side_effect=settle), patch.object(
                native, "_processing_state", return_value=False), patch.object(
                native, "_prompt_was_taken", side_effect=confirm), patch.object(
                native, "_apply_draft_change"), patch.object(native, "_broadcast_activity_if_due"), patch.object(
                TermdeckConfig, "PROMPT_SUBMIT_CONFIRM_POLL_SECONDS", 0.001):
            outcome = await asyncio.wait_for(self.deck_http(route, {"task": sid, "claim": queued.claim}), 3)
        calls = [call.args[0] for call in live.proc.write.call_args_list]
        if boundary == "ready":
            self.assertEqual(calls, [])
        else:
            self.assertTrue(any(question.prompt.partition("\n")[0].encode() in data for data in calls))
        self.assertEqual(calls.count(b"\r"), expected_enters)
        self.assertEqual(outcome["delivery"], "unconfirmed")
        self.assertEqual(binding.receipt(self.alpha, work.folder)["since"], "initial")
        self.assertTrue(Question.load(self.alpha, work.folder).sending)
        Workspace.save(pending, json.dumps(initial))
        with patch.object(Deck, "request", side_effect=AssertionError("Attempt must not resend")) as transport:
            monitor = asyncio.create_task(TermDeck.interactive_result(None, self.alpha, work.folder, pending, initial, None))
            await asyncio.sleep(.025)
            monitor.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await monitor
        transport.assert_not_awaited()

    async def test_lost_confirmed_response_and_restarted_monitor(self) -> None:
        work = self.owner(self.alpha, "worker", "original", worker=True)
        binding = work.completion
        pending = binding.path(self.alpha, work.folder).parent / ".termdeck.json"
        first = self.ask(work, "original")
        self.assertEqual((await self.post(first)).status_code, 200)
        stale = binding.receipt(self.alpha, work.folder)
        confirmed = asyncio.Event()

        async def lose_response(route: str, payload: dict[str, str]) -> dict[str, str]:
            result = await self.deck_http(route, payload)
            self.assertEqual(result["delivery"], "confirmed")
            self.assertEqual(binding.receipt(self.alpha, work.folder)["answer_round"], 1)
            self.assertIsNone(Question.load(self.alpha, work.folder))
            confirmed.set()
            await asyncio.Event().wait()
            raise AssertionError("Unexpected response")

        with patch.object(Deck, "request", side_effect=lose_response):
            old = asyncio.create_task(TermDeck.interactive_result(None, self.alpha, work.folder, pending, stale, None))
            await asyncio.wait_for(confirmed.wait(), 3)
            old.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await old
        self.assertEqual(await self.questions(), [])
        work.finish_work("Finished after delivery")
        with patch.object(Deck, "request", side_effect=AssertionError("Do not resend")):
            reply = await TermDeck.interactive_result(None, self.alpha, work.folder, pending, stale, None)
        self.assertEqual(json.loads(reply)["answer"], "Finished after delivery")
        self.assertEqual(stale["since"], "answer-stamp")
        self.native.assert_awaited_once()

    async def test_delivery_endpoint_rechecks_provider_and_settles_failure(self) -> None:
        work = self.owner(self.alpha, "worker", "original", worker=True)
        question = self.ask(work, "original")
        self.assertEqual((await self.post(question)).status_code, 200)
        store = QuestionStore(self.alpha, work.folder, "alpha")
        with Completion.question_guard(self.alpha, work.folder):
            queued = store.current(question.number)
            store.claim_answer(queued)
        self.manager._sessions["original"].record.agent_session_id = "before-send-replacement"
        route = f"at/questions/{question.number}/deliver?project=alpha"
        result = await self.deck_http(route, {"task": "worker", "claim": queued.claim})
        self.assertEqual(result, {"delivery": "failed"})
        self.native_bridge.assert_not_awaited()
        self.manager._sessions["original"].record.agent_session_id = "agent-original"
        self.assertEqual((await self.post(question)).status_code, 409)
        self.assertEqual((await self.post(question, revision=Question.load(self.alpha, work.folder).revision)).status_code, 200)

    async def test_disconnected_request_does_not_cancel_durable_settlement(self) -> None:
        work = self.owner(self.alpha, "worker", "original", worker=True)
        question = self.ask(work, "original")
        self.assertEqual((await self.post(question)).status_code, 200)
        store = QuestionStore(self.alpha, work.folder, "alpha")
        with Completion.question_guard(self.alpha, work.folder):
            queued = store.current(question.number)
            store.claim_answer(queued)
        started = asyncio.Event()
        finish = asyncio.Event()

        async def native(*_: object) -> PromptDelivery:
            started.set()
            await finish.wait()
            return PromptDelivery(False, "confirmed")

        self.native.side_effect = native
        request = asyncio.create_task(self.deck_http(
            f"at/questions/{question.number}/deliver?project=alpha", {"task": "worker", "claim": queued.claim}))
        try:
            await asyncio.wait_for(started.wait(), 2)
            request.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await request
        finally:
            finish.set()
        for _ in range(40):
            if not await self.questions():
                break
            await asyncio.sleep(.025)
        self.assertEqual(await self.questions(), [])
        self.assertEqual(work.completion.receipt(self.alpha, work.folder)["since"], "answer-stamp")
        self.native.assert_awaited_once()


class NativePromptBoundaryFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        record = SessionRecord(session_id="native", title="", title_user_set=False, command="codex",
                               cwd="/fixture", agent_kind="codex", agent_session_id="conversation",
                               created_at_est="created", draft="", project="fixture")
        self.session = ManagedSession(record)
        self.manager = TerminalSessionManager.__new__(TerminalSessionManager)
        self.manager._sessions = {"native": self.session}

    async def test_detached_only_and_dead_socket(self) -> None:
        self.session.detached_live = True
        self.session.lazy_start_pending = True
        proc = MagicMock(alive=True)
        checked: list[object] = []
        def attach(session: ManagedSession, **options: bool) -> None:
            self.assertTrue(options["attach_only"])
            self.assertEqual(checked, [None])
            session.proc = proc
        @contextmanager
        def recheck() -> Iterator[None]:
            checked.append(self.session.proc)
            yield
        with patch.object(self.manager, "_spawn", side_effect=attach) as spawn, patch.object(
                self.manager, "submit_prompt", new=AsyncMock(return_value=PromptDelivery(False, "confirmed"))) as send:
            result = await self.manager.submit_existing_prompt(self.session, "answer", True, recheck)
            self.assertEqual(result.outcome, "confirmed")
            spawn.assert_called_once()
            send.assert_awaited_once()
            self.assertEqual(checked, [None, proc])
        socket = Path("/fixture/dtach")
        self.assertEqual(PtyProcess._build_argv("ignored", socket, attach_only=True),
                         [TermdeckConfig.DTACH_BIN, "-a", str(socket), *TermdeckConfig.DTACH_ARGS])
        self.session.proc = None
        with patch.object(self.manager, "_dtach_socket", return_value=socket), patch.object(
                self.manager, "_dtach_socket_live", return_value=False), patch(
                "termdeck.session_manager.PtyProcess") as spawn, patch.object(
                self.manager, "submit_prompt", new=AsyncMock()) as send:
            result = await self.manager.submit_existing_prompt(self.session, "answer", True, recheck)
            self.assertEqual(result.outcome, "failed")
            spawn.assert_not_called()
            send.assert_not_awaited()

    async def test_changed_provider_or_recreated_native_between_await_and_write(self) -> None:
        for changed in ("provider", "native"):
            self.session.record.agent_session_id = "conversation"
            self.session.proc = MagicMock(alive=True)
            replacement = ManagedSession(self.session.record)
            replacement.proc = MagicMock(alive=True)
            self.manager._sessions["native"] = self.session

            async def before_write(*_: object) -> PromptDelivery:
                await asyncio.sleep(0)
                if changed == "provider":
                    self.session.record.agent_session_id = "new-conversation"
                else:
                    self.manager._sessions["native"] = replacement
                self.manager.write_input("native", "answer")
                raise AssertionError("Stale terminal accepted a write")

            with patch.object(self.manager, "_wait_for_prompt_ready", new=AsyncMock()), patch.object(
                    self.manager, "_submit_prompt_now", side_effect=before_write):
                outcome = await self.manager.submit_existing_prompt(self.session, "answer", True, nullcontext)
            self.assertEqual(outcome.outcome, "failed")
            self.session.proc.write.assert_not_called()
            replacement.proc.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
