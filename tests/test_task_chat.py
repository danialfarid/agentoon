import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from agentoon.board import Board
from agentoon.chat import TaskChatService
from agentoon.config import Scope
from agentoon.workspace import GOAL, Workspace


class MockDeck:
    def __init__(self) -> None:
        self.port = 8530
        self.url = "http://127.0.0.1:8530"
        self.state = {"session_id": "owner123", "project": "test", "worktree_id": "root", "agent_kind": "codex",
                      "running": True, "dormant": False, "processing": False, "needs_attention": False}
        self.calls: list[tuple[str, object]] = []
        self.response_session = "owner123"
        self.answers: list[dict[str, str]] = []

    async def request(self, path: str, payload: dict | None = None) -> object:
        self.calls.append((path, payload))
        if path.startswith("sessions?"):
            return [dict(self.state)]
        if path.endswith("/usage"):
            return {"model": "model-a", "reasoning_effort": "high"}
        if path.endswith("/history-page"):
            return {"turns": [{"role": "user", "text": "hello"}, {"role": "tool", "text": "private"}]}
        if path.endswith("/model"):
            return {"model": payload["model_id"], "reasoning_effort": payload["reasoning_effort"]}
        if path.endswith("/prompt"):
            mark = hashlib.sha256(" ".join(payload["text"].split()).encode()).hexdigest()[:12]
            return {"prompt_submitted": True, "delivery": "confirmed", "queued": False, "since": "2026-01-01T00:00:00Z~" + mark,
                    "session": {"session_id": "owner123"}}
        if "/response/final?" in path:
            return {"session_id": self.response_session, "responses": self.answers}
        raise AssertionError(path)


class TaskChatTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        Workspace.initialize(self.root)
        self.project = Workspace(self.root)
        self.owner = self.root / "tasks" / "parent"
        self.project.create_scope(self.owner, Scope(kind="task", description="Parent"), "Parent goal")
        self.child = self.owner / "child"
        self.child.mkdir()
        (self.child / GOAL).write_text("Child goal", encoding="utf-8")
        (self.child / "agentoon.toml").write_text('kind = "code"\n', encoding="utf-8")
        (self.owner / ".coordinator.json").write_text('{"session_id":"owner123"}', encoding="utf-8")
        self.board = Board(self.project)
        self.deck = MockDeck()
        self.board.deck = self.deck
        self.board.registration_name = "test"
        self.board.request_projects = {"test": self.root}
        self.chat = TaskChatService(self.board)
        self.chat.choices = AsyncMock(return_value={"model-a": ["high"], "model-b": ["medium"]})

    async def send(self, name: str, text: str, model: str, effort: str) -> dict[str, str]:
        task = self.chat.task(name)
        owner = self.chat.owner(task)
        binding = self.chat.compose_key(task, owner, "owner123", self.deck.state, "test")
        return await self.chat.send(name, text, model, effort, binding)

    async def test_task_bound_receipt_and_no_cross_task_or_stale_session(self) -> None:
        receipt = await self.send("parent/child", "Hello", "", "")
        prompt = next(payload["text"] for path, payload in self.deck.calls if path.endswith("/prompt"))
        self.assertEqual(prompt, "Task: parent/child\n\nHello")
        self.assertEqual(receipt["recipient"], "parent")
        with self.assertRaises((ValueError, OSError)):
            await self.chat.poll("parent", receipt["token"])
        with self.assertRaises(ValueError):
            await self.chat.poll("parent/child", "wrong")
        self.assertTrue((await self.chat.poll("parent/child", receipt["token"]))["pending"])
        query = next(path for path, _ in self.deck.calls if "/response/final?" in path)
        self.assertIn("~", parse_qs(urlsplit(query).query)["since"][0])
        self.deck.response_session = "other"
        with self.assertRaises(ValueError):
            await self.chat.poll("parent/child", receipt["token"])
        self.deck.response_session = "owner123"
        self.deck.answers = [{"role": "assistant", "text": "answer"}]
        response = await self.chat.poll("parent/child", receipt["token"])
        self.assertEqual(response["messages"], [{"role": "assistant", "text": "answer"}])
        self.assertFalse((self.owner / ".chat-owner.json").exists())
        self.assertEqual(await self.chat.poll("parent/child", receipt["token"]), response)

    async def test_offline_waiting_and_duplicate_never_send(self) -> None:
        for changed in ({"dormant": True}, {"running": False}, {"processing": True}, {"needs_attention": True},
                        {"project": "other"}, {"worktree_id": "other"}):
            original = dict(self.deck.state)
            self.deck.state.update(changed)
            with self.assertRaises(ValueError):
                await self.send("parent/child", "hello", "", "")
            self.deck.state = original
        other = self.root / "tasks" / "other"
        other.mkdir()
        (other / ".coordinator.json").write_text('{"session_id":"owner123"}')
        with self.assertRaises(ValueError):
            await self.send("parent/child", "hello", "", "")
        self.assertFalse(any(path.endswith("/prompt") or path.endswith("/model") for path, _ in self.deck.calls))

    async def test_unsupported_model_rejected_before_prompt(self) -> None:
        with self.assertRaises(ValueError):
            await self.send("parent/child", "hello", "bad", "high")
        self.assertFalse((self.owner / ".chat-owner.json").exists())
        self.assertFalse(any(path.endswith("/prompt") or path.endswith("/model") for path, _ in self.deck.calls))
        await self.send("parent/child", "hello", "model-b", "medium")
        paths = [path for path, _ in self.deck.calls]
        self.assertLess(paths.index("sessions/owner123/model"), paths.index("sessions/owner123/prompt"))

    async def test_catalog_intersection_and_unavailable_usage(self) -> None:
        chat = TaskChatService(self.board)
        original = self.deck.request

        async def catalog(path: str, payload: dict | None = None) -> object:
            if path == "agents/codex/models":
                return {"models": [{"id": "model-a", "reasoning_efforts": [{"value": "low"}, {"value": "high"}]},
                                   {"id": "missing", "reasoning_efforts": [{"value": "high"}]}]}
            if path.endswith("/usage"):
                raise RuntimeError("usage unavailable")
            return await original(path, payload)

        self.deck.request = catalog
        with patch.object(self.project, "directory", return_value={"available": {"codex:model-a": ["high"]}}), \
             patch.object(self.project, "task_settings", return_value=(None, None, None)):
            self.assertEqual(await chat.choices(self.owner, "codex"), {"model-a": ["high"]})
            read = await chat.read("parent")
            self.assertTrue(read["online"])
            self.assertIsNone(read["model"])
            await chat.send("parent", "No model change", "", "", chat.compose_key(self.owner, self.owner, "owner123", self.deck.state, "test"))
            self.assertTrue(any(path.endswith("/prompt") for path, _ in self.deck.calls))

    async def test_failed_model_ack_never_sends(self) -> None:
        original = self.deck.request

        async def bad_ack(path: str, payload: dict | None = None) -> object:
            if path.endswith("/model"):
                return {"model": "wrong", "reasoning_effort": "medium"}
            return await original(path, payload)

        self.deck.request = bad_ack
        with self.assertRaises(RuntimeError):
            await self.send("parent", "hello", "model-b", "medium")
        self.assertFalse(any(path.endswith("/prompt") for path, _ in self.deck.calls))

    async def test_worker_does_not_receive_owner_history(self) -> None:
        result = await self.chat.read("parent/child")
        self.assertEqual(result["recipient"], "parent")
        self.assertEqual(result["messages"], [])
        self.assertFalse(any(path.endswith("/history-page") for path, _ in self.deck.calls))
        owner_result = await self.chat.read("parent")
        self.assertEqual(owner_result["messages"], [{"role": "user", "text": "hello"}])

    async def test_no_implicit_resume_or_commands(self) -> None:
        self.deck.state["dormant"] = True
        with self.assertRaises(ValueError):
            await self.send("parent", "hello", "", "")
        self.deck.state["dormant"] = False
        with self.assertRaises(ValueError):
            await self.send("parent", "/model", "", "")
        self.assertFalse(any(path.endswith("/prompt") for path, _ in self.deck.calls))

    async def test_binding_rechecked_after_await_and_question_blocks_send(self) -> None:
        (self.child / ".question.json").write_text(json.dumps({"token": "a", "question": "?", "options": [],
            "recommendation": "", "blocking": True, "answer": "", "sending": False}))
        with self.assertRaises(ValueError):
            await self.send("parent/child", "hello", "", "")
        (self.child / ".question.json").unlink()
        original = self.deck.request

        async def changed(path: str, payload: dict | None = None) -> object:
            value = await original(path, payload)
            if path.startswith("sessions?"):
                (self.owner / ".coordinator.json").write_text('{"session_id":"changed"}')
            return value

        self.deck.request = changed
        with self.assertRaises(ValueError):
            await self.send("parent/child", "hello", "", "")
        self.assertFalse(any(path.endswith("/prompt") for path, _ in self.deck.calls))

    async def test_unconfirmed_send_is_not_automatically_retried(self) -> None:
        original = self.deck.request

        async def uncertain(path: str, payload: dict | None = None) -> object:
            if path.endswith("/prompt"):
                self.deck.calls.append((path, payload))
                raise RuntimeError("connection lost")
            return await original(path, payload)

        self.deck.request = uncertain
        result = await self.send("parent/child", "hello", "", "")
        self.assertEqual(result["unconfirmed"], "true")
        with self.assertRaises(FileExistsError):
            await self.send("parent/child", "hello", "", "")
        self.assertEqual(sum(path.endswith("/prompt") for path, _ in self.deck.calls), 1)
        with self.assertRaises(ValueError):
            self.chat.clear_unconfirmed("parent/child", "wrong")
        self.chat.clear_unconfirmed("parent/child", result["token"])
        self.assertFalse((self.owner / ".chat-owner.json").exists())

    async def test_selected_project_dispatch_and_same_origin_guard(self) -> None:
        app = web.Application(middlewares=[self.board.guard])
        app.router.add_post("/chat/read", self.board.chat)
        client = TestClient(TestServer(app, host="127.0.0.1"))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        origin = str(client.make_url("/")).rstrip("/")
        with patch.object(Board, "registered_projects", AsyncMock(return_value={"test": self.root})), \
             patch("agentoon.deck.Deck.request", new=self.deck.request), \
             patch.object(TaskChatService, "choices", AsyncMock(return_value={})):
            response = await client.post("/chat/read?project=test", json={"name": "parent"}, headers={"Origin": origin})
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["recipient"], "parent")
            rejected = await client.post("/chat/read?project=wrong", json={"name": "parent"}, headers={"Origin": origin})
            self.assertEqual(rejected.status, 400)
            forbidden = await client.post("/chat/read?project=test", json={"name": "parent"}, headers={"Origin": "http://evil"})
            self.assertEqual(forbidden.status, 403)

    async def test_stale_compose_and_worker_turn_collision_never_send(self) -> None:
        read = await self.chat.read("parent/child")
        self.deck.state["agent_session_id"] = "newidentity"
        with self.assertRaises(ValueError):
            await self.chat.send("parent/child", "hello", "model-b", "medium", read["binding"])
        self.deck.state.pop("agent_session_id")
        turn = self.child / ".turns" / "one"
        turn.mkdir(parents=True)
        (turn / ".termdeck.json").write_text('{"session_id":"owner123"}')
        with self.assertRaises(ValueError):
            await self.send("parent/child", "hello", "", "")
        self.assertFalse(any(path.endswith(("/prompt", "/model")) for path, _ in self.deck.calls))

    async def test_lost_receipt_and_replaced_session_recovery(self) -> None:
        receipt = await self.send("parent/child", "hello", "", "")
        read = await self.chat.read("parent/child")
        self.assertEqual(read["pending"]["token"], receipt["token"])
        self.assertEqual(read["pending"]["state"], "pending")
        self.assertNotIn("pending", await self.chat.read("parent"))
        self.deck.state["agent_session_id"] = "changed"
        read = await self.chat.read("parent/child")
        self.assertEqual(read["pending"]["state"], "replaced")
        with self.assertRaises(ValueError):
            await self.chat.poll("parent/child", receipt["token"])
        self.chat.clear_unconfirmed("parent/child", receipt["token"])
        self.assertFalse((self.owner / ".chat-owner.json").exists())
        self.assertEqual(sum(path.endswith("/prompt") for path, _ in self.deck.calls), 1)

    async def test_clear_cannot_race_inflight_or_remove_new_receipt(self) -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.deck.request

        async def delayed(path: str, payload: dict | None = None) -> object:
            if path.endswith("/prompt"):
                entered.set()
                await release.wait()
            return await original(path, payload)

        self.deck.request = delayed
        running = asyncio.create_task(self.send("parent/child", "hello", "", ""))
        await entered.wait()
        read = await self.chat.read("parent/child")
        self.assertEqual(read["pending"]["state"], "sending")
        with self.assertRaises(ValueError):
            self.chat.clear_unconfirmed("parent/child", read["pending"]["token"])
        release.set()
        first = await running
        self.chat.clear_unconfirmed("parent/child", first["token"])
        self.deck.request = original
        second = await self.send("parent/child", "new message", "", "")
        with self.assertRaises(ValueError):
            self.chat.clear_unconfirmed("parent/child", first["token"])
        self.assertEqual((await self.chat.read("parent/child"))["pending"]["token"], second["token"])

    async def test_no_owner_remains_read_only(self) -> None:
        lone = self.root / "tasks" / "lone"
        lone.mkdir()
        (lone / GOAL).write_text("Standalone worker")
        (lone / "agentoon.toml").write_text('kind = "code"\n')
        read = await self.chat.read("lone")
        self.assertIsNone(read["recipient"])
        self.assertFalse(read["online"])
        with self.assertRaises(ValueError):
            await self.chat.send("lone", "hello", "", "", "guess")

    async def test_stale_poll_cannot_overwrite_new_send(self) -> None:
        first = await self.send("parent/child", "first", "", "")
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.deck.request
        self.deck.answers = [{"role": "assistant", "text": "first reply"}]

        async def delayed(path: str, payload: dict | None = None) -> object:
            if "/response/final?" in path:
                entered.set()
                await release.wait()
            return await original(path, payload)

        self.deck.request = delayed
        poll = asyncio.create_task(self.chat.poll("parent/child", first["token"]))
        await entered.wait()
        self.chat.clear_unconfirmed("parent/child", first["token"])
        second = await self.send("parent/child", "second", "", "")
        release.set()
        with self.assertRaises(ValueError):
            await poll
        self.assertEqual(self.chat.pending(self.child)["token"], second["token"])
        self.assertTrue((self.owner / ".chat-owner.json").exists())

    async def test_activity_excludes_foreign_descendant_worktree(self) -> None:
        async def sessions(path: str, payload: dict | None = None) -> object:
            if path.startswith("sessions?"):
                return [self.deck.state, {**self.deck.state, "session_id": "descendant", "worktree_id": "branch"}]
            if path.startswith("terminal-groups?"):
                return {"terminal_groups": []}
            raise AssertionError(path)

        self.deck.request = sessions
        result = await self.board.terminals()
        self.assertIn("owner123", result["_observations"])
        self.assertNotIn("descendant", result["_observations"])

    async def test_interrupted_reservation_is_visible_and_clearable(self) -> None:
        (self.owner / ".chat-owner.json").write_text(json.dumps({"task": "parent/child", "token": "orphan"}))
        result = await self.chat.read("parent/child")
        self.assertEqual(result["pending"]["token"], "orphan")
        self.assertEqual(result["pending"]["state"], "unconfirmed")
        self.chat.clear_unconfirmed("parent/child", "orphan")
        self.assertFalse((self.owner / ".chat-owner.json").exists())
