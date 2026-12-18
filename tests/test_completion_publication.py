import asyncio
import hashlib
import json
import os
import tempfile
import threading
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from mcp.server.mcpserver.exceptions import ToolError

from agentoon.completion import Completion
from agentoon.config import Route
from agentoon.labels import TaskLabel
from agentoon.providers import TermDeck
from agentoon.trace import PromptTrace
from agentoon.work_tools import Question, WorkTools
from agentoon.workspace import Workspace


class CompletionPublicationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()
        Workspace.initialize(self.root, legacy_tasks=True)
        self.task = self.root / "tasks" / "worker"
        self.task.mkdir()
        (self.task / "task.md").write_text("goal", encoding="utf-8")
        self.project = Workspace(self.root)
        self.reply = self.task / ".final.reply"
        self.binding = Completion(version=1, request="a" * 32, owner="worker", reply=self.reply.name,
                                  first=True, final=True, write=False)
        self.route = Route(provider="codex", name="test", effort="high")
        self.receipt = {"completion": self.binding.model_dump(), "route": self.route.model_dump(),
                        "session_id": "session", "since": "first"}
        self.pending = self.task / ".termdeck.json"
        self.save_receipt()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def save_receipt(self) -> None:
        Workspace.save(self.pending, json.dumps(self.receipt))

    def ask(self) -> str:
        worker = WorkTools(self.project, self.task)
        worker.completion = self.binding
        return worker.ask_user("What next?")

    def finish(self, answer: str = "done") -> str:
        return self.binding.submit(self.project, self.task, {"answer": answer})

    def race(self, calls: list[Callable[[], str]]) -> list[str | Exception]:
        barrier = threading.Barrier(len(calls))
        def execute(call: Callable[[], str]) -> str | Exception:
            barrier.wait(timeout=5)
            try:
                return call()
            except (ValueError, FileExistsError) as error:
                return error
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            return list(pool.map(execute, calls))

    def test_question_reply_and_reply_reply_races(self) -> None:
        results = self.race([self.ask, self.finish])
        self.assertEqual(sum(isinstance(value, str) for value in results), 1)
        self.assertNotEqual(self.reply.exists(), (self.task / Question.filename).exists())
        if self.reply.exists():
            text = self.reply.read_text(encoding="utf-8")
            self.assertEqual(json.loads(self.reply.with_suffix(".accepted.json").read_text()),
                             {"request": self.binding.request, "sha256": hashlib.sha256(text.encode()).hexdigest()})

    def test_two_replies(self) -> None:
        results = self.race([lambda: self.finish("one"), lambda: self.finish("two")])
        self.assertEqual(sum(isinstance(value, str) for value in results), 1)
        text = self.reply.read_text(encoding="utf-8")
        self.assertTrue(Completion.accepted(self.project, self.task, self.reply, text, True, True, False))

    def test_bound_question_duplicates(self) -> None:
        results = self.race([self.ask, self.ask])
        self.assertEqual(sum(isinstance(value, str) for value in results), 1)
        self.assertIsNotNone(Question.load(self.project, self.task))

    def test_standalone_question_duplicates(self) -> None:
        results = self.race([lambda: WorkTools(self.project, self.task).ask_user("one"),
                             lambda: WorkTools(self.project, self.task).ask_user("two")])
        self.assertEqual(sum(isinstance(value, str) for value in results), 1)
        self.assertIsNotNone(Question.load(self.project, self.task))

    def test_invalid_and_stale_do_not_claim(self) -> None:
        with self.assertRaises(ToolError):
            self.finish("")
        self.assertFalse(self.binding.decision(self.reply, 0).exists())
        stale = self.binding.model_copy(update={"request": "b" * 32})
        with self.assertRaisesRegex(ValueError, "Stale"):
            stale.submit(self.project, self.task, {"answer": "answer"})
        self.assertFalse(stale.decision(self.reply, 0).exists())

    def test_recover_after_decision_and_between_proof_and_reply(self) -> None:
        original = os.link
        def interrupted(source: str | Path, target: str | Path) -> None:
            if Path(source).name == "reply":
                raise OSError("interrupted")
            return original(source, target)
        with patch("agentoon.completion.os.link", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.finish()
        self.assertTrue(self.reply.with_suffix(".accepted.json").exists())
        self.assertFalse(self.reply.exists())
        self.binding.recover(self.project, self.task, 0)
        text = self.reply.read_text(encoding="utf-8")
        self.assertTrue(Completion.accepted(self.project, self.task, self.reply, text, True, True, False))

    def test_interruption_before_decision_cleans_stage_and_allows_retry(self) -> None:
        with patch("agentoon.completion.os.rename", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.finish()
        self.assertFalse(self.binding.decision(self.reply, 0).exists())
        self.assertEqual(list(self.task.glob(".decision-stage-*")), [])
        self.finish()
        self.assertTrue(self.reply.exists())

    def test_changed_retry_repairs_matching_request_orphan(self) -> None:
        proof = self.reply.with_suffix(".accepted.json")
        Workspace.save(proof, json.dumps({"request": self.binding.request, "sha256": "1" * 64}))
        self.finish("changed")
        text = self.reply.read_text(encoding="utf-8")
        self.assertEqual(json.loads(text)["answer"], "changed")
        self.assertTrue(Completion.accepted(self.project, self.task, self.reply, text, True, True, False))
        self.assertFalse((self.binding.decision(self.reply, 0) / "repair").exists())

    def test_matching_orphan_proof_is_preserved(self) -> None:
        staged: dict[str, str] = {}

        def capture(project: Workspace, task: Path, round_number: int, files: dict[str, str]) -> None:
            staged.update(files)

        with patch.object(Completion, "publish", side_effect=capture):
            self.finish()
        proof = self.reply.with_suffix(".accepted.json")
        Workspace.save(proof, staged["proof"])
        inode = proof.stat().st_ino
        self.finish()
        self.assertEqual(proof.stat().st_ino, inode)
        self.assertTrue(Completion.accepted(self.project, self.task, self.reply,
                                            self.reply.read_text(), True, True, False))

    def test_concurrent_orphan_recoverers_consume_single_repair(self) -> None:
        proof = self.reply.with_suffix(".accepted.json")
        Workspace.save(proof, json.dumps({"request": self.binding.request, "sha256": "1" * 64}))
        with patch.object(Completion, "recover", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.finish()
        waiting = threading.Event()
        proceed = threading.Event()
        original = os.replace

        def delayed(source: str | Path, target: str | Path) -> None:
            if Path(source).name == "repair" and not waiting.is_set():
                waiting.set()
                self.assertTrue(proceed.wait(5))
            original(source, target)

        with ThreadPoolExecutor(max_workers=1) as pool, patch("agentoon.completion.os.replace", side_effect=delayed):
            future = pool.submit(self.binding.recover, self.project, self.task, 0)
            self.assertTrue(waiting.wait(5))
            self.binding.recover(self.project, self.task, 0)
            proceed.set()
            future.result(timeout=5)
        text = self.reply.read_text()
        self.assertTrue(Completion.accepted(self.project, self.task, self.reply, text, True, True, False))

    def test_recoverer_rechecks_old_proof_after_competing_reply(self) -> None:
        proof = self.reply.with_suffix(".accepted.json")
        Workspace.save(proof, json.dumps({"request": self.binding.request, "sha256": "1" * 64}))
        with patch.object(Completion, "recover", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.finish()
        waiting = threading.Event()
        proceed = threading.Event()
        original = Path.read_bytes

        def delayed(path: Path) -> bytes:
            result = original(path)
            if path == proof and threading.current_thread() is not threading.main_thread() and not waiting.is_set():
                waiting.set()
                self.assertTrue(proceed.wait(5))
            return result

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(Path, "read_bytes", delayed):
            future = pool.submit(self.binding.recover, self.project, self.task, 0)
            self.assertTrue(waiting.wait(5))
            self.binding.recover(self.project, self.task, 0)
            proceed.set()
            future.result(timeout=5)
        text = self.reply.read_text(encoding="utf-8")
        self.assertTrue(Completion.accepted(self.project, self.task, self.reply, text, True, True, False))

    def test_matching_proof_does_not_accept_divergent_reply(self) -> None:
        self.finish()
        Workspace.save(self.reply, "divergent")
        with self.assertRaisesRegex(ValueError, "Conflicting published decision"):
            self.binding.recover(self.project, self.task, 0)

    def test_interrupted_orphan_repair_replays(self) -> None:
        proof = self.reply.with_suffix(".accepted.json")
        Workspace.save(proof, json.dumps({"request": self.binding.request, "sha256": "1" * 64}))
        original = os.link

        def interrupted(source: str | Path, target: str | Path) -> None:
            if Path(source).name == "reply":
                raise OSError("interrupted")
            return original(source, target)

        with patch("agentoon.completion.os.link", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.finish("changed")
        self.assertFalse(self.reply.exists())
        self.assertFalse((self.binding.decision(self.reply, 0) / "repair").exists())
        self.binding.recover(self.project, self.task, 0)
        text = self.reply.read_text(encoding="utf-8")
        self.assertTrue(Completion.accepted(self.project, self.task, self.reply, text, True, True, False))

    def test_bad_orphan_does_not_claim_or_replace(self) -> None:
        proof = self.reply.with_suffix(".accepted.json")
        for value in ({"request": "b" * 32, "sha256": "1" * 64},
                      {"request": self.binding.request, "sha256": "A" * 64},
                      {"request": self.binding.request, "sha256": "1" * 64, "extra": 1}, None):
            with self.subTest(value=value):
                text = json.dumps(value)
                Workspace.save(proof, text)
                with self.assertRaises(ValueError):
                    self.finish()
                self.assertEqual(proof.read_text(), text)
                self.assertFalse(self.binding.decision(self.reply, 0).exists())

    def test_orphan_never_repaired_when_reply_already_exists(self) -> None:
        proof = self.reply.with_suffix(".accepted.json")
        Workspace.save(proof, json.dumps({"request": self.binding.request, "sha256": "1" * 64}))
        with patch.object(Completion, "recover", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.finish()
        self.reply.write_text("legacy reply", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Conflicting published reply"):
            self.binding.recover(self.project, self.task, 0)
        self.assertEqual(json.loads(proof.read_text())["sha256"], "1" * 64)

    def test_delayed_winner_after_consumption(self) -> None:
        waiting = threading.Event()
        proceed = threading.Event()
        original = os.rename

        def delayed(source: str | Path, target: str | Path) -> None:
            original(source, target)
            waiting.set()
            self.assertTrue(proceed.wait(5))

        with ThreadPoolExecutor(max_workers=1) as pool, patch("agentoon.completion.os.rename", side_effect=delayed):
            future = pool.submit(self.finish)
            self.assertTrue(waiting.wait(5))
            self.binding.recover(self.project, self.task, 0)
            Workspace.save(self.reply.with_suffix(".agent.json"), json.dumps({**self.receipt,
                                                                            "agent_session_id": "provider"}))
            self.binding.retire_reply(self.project, self.task, 0)
            self.pending.unlink()
            self.reply.unlink()
            self.reply.with_suffix(".accepted.json").unlink()
            proceed.set()
            self.assertEqual(future.result(timeout=5), "Accepted. Stop now.")
        self.assertFalse(self.reply.exists())

    def test_missing_pending_requires_matching_retired_saved_receipt(self) -> None:
        self.finish()
        self.binding.retire_reply(self.project, self.task, 0)
        self.pending.unlink()
        saved = self.reply.with_suffix(".agent.json")
        with self.assertRaises(FileNotFoundError):
            self.binding.recover(self.project, self.task, 0)
        for changes in ({"agent_session_id": ""}, {"agent_session_id": "provider", "answer_round": 1},
                        {"agent_session_id": "provider", "completion": {**self.binding.model_dump(),
                                                                           "request": "b" * 32}}):
            with self.subTest(changes=changes):
                Workspace.save(saved, json.dumps({**self.receipt, **changes}))
                with self.assertRaises(ValueError):
                    self.binding.recover(self.project, self.task, 0)
        Workspace.save(saved, json.dumps({**self.receipt, "agent_session_id": "provider"}))
        self.binding.recover(self.project, self.task, 0)

    def test_pending_errors_are_not_hidden(self) -> None:
        with patch.object(self.project, "read", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(PermissionError, "denied"):
                self.binding.recover(self.project, self.task, 0)
        self.pending.unlink()
        with self.assertRaises(FileNotFoundError):
            self.binding.recover(self.project, self.task, 0)

    def test_pending_disappears_during_projection_without_retired_sources(self) -> None:
        with patch.object(Completion, "recover", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.finish()
        Workspace.save(self.reply.with_suffix(".agent.json"), json.dumps({**self.receipt,
                                                                        "agent_session_id": "provider"}))
        original = self.project.read
        reads = 0

        def vanish(path: Path) -> str:
            nonlocal reads
            if path == self.pending:
                reads += 1
                if reads == 2:
                    self.pending.unlink()
            return original(path)

        with patch.object(self.project, "read", side_effect=vanish):
            with self.assertRaisesRegex(ValueError, "consumed decision evidence"):
                self.binding.recover(self.project, self.task, 0)
        self.assertFalse(self.reply.exists())

    def test_recover_before_question_projection_and_updated_token(self) -> None:
        with patch("agentoon.completion.os.link", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.ask()
        self.assertIsNone(Question.load(self.project, self.task))
        self.binding.recover(self.project, self.task, 0)
        question = Question.load(self.project, self.task)
        question.answer = "yes"
        question.save(self.task)
        self.binding.recover(self.project, self.task, 0)
        self.assertEqual(Question.load(self.project, self.task).answer, "yes")

    def test_answer_then_finish_and_resume_cleanup(self) -> None:
        self.ask()
        question = Question.load(self.project, self.task)
        question.answer = "yes"
        question.save(self.task)
        async def send(client: Any, name: str, **kwargs: Any) -> dict[str, str]:
            if name == "send_prompt":
                return {"since": "second"}
            raise AssertionError(name)
        async def later(client: Any, session_id: str, deadline: float, reply: Path) -> float:
            self.finish()
            return deadline
        with patch.object(TermDeck, "call", side_effect=send), patch.object(TermDeck, "check_worker", side_effect=later):
            text = asyncio.run(TermDeck.interactive_result(None, self.project, self.task, self.pending, self.receipt, None))
        self.assertEqual(json.loads(text)["answer"], "done")
        self.assertEqual(self.receipt["answer_round"], 1)
        self.assertFalse((self.task / Question.filename).exists())
        self.assertFalse((self.binding.decision(self.reply, 0) / "question").exists())
        self.binding.recover(self.project, self.task, 0)
        self.assertFalse((self.task / Question.filename).exists())

    def test_resume_after_answer_receipt_before_retirement(self) -> None:
        self.ask()
        question = Question.load(self.project, self.task)
        question.answer = "yes"
        question.save(self.task)

        async def deliver(client: Any, name: str, **kwargs: Any) -> dict[str, str]:
            return {"since": "second"}

        with patch.object(TermDeck, "call", side_effect=deliver), patch.object(
                Completion, "retire_question", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                asyncio.run(TermDeck.interactive_result(None, self.project, self.task, self.pending, self.receipt, None))
        saved = json.loads(self.pending.read_text())
        self.assertEqual(saved["answer_round"], 1)
        self.assertTrue((self.task / Question.filename).exists())

        async def finish_later(client: Any, session_id: str, deadline: float, reply: Path) -> float:
            self.finish()
            return deadline

        with patch.object(TermDeck, "check_worker", side_effect=finish_later):
            text = asyncio.run(TermDeck.interactive_result(None, self.project, self.task, self.pending, saved, None))
        self.assertEqual(json.loads(text)["answer"], "done")
        self.assertFalse((self.task / Question.filename).exists())

    def test_delayed_question_publisher_cannot_resurrect(self) -> None:
        self.ask()
        original = os.link
        waiting = threading.Event()
        proceed = threading.Event()

        def delayed(source: str | Path, target: str | Path) -> None:
            waiting.set()
            self.assertTrue(proceed.wait(5))
            return original(source, target)

        with ThreadPoolExecutor(max_workers=1) as pool, patch("agentoon.completion.os.link", side_effect=delayed):
            future = pool.submit(self.binding.recover, self.project, self.task, 0)
            self.assertTrue(waiting.wait(5))
            question = Question.load(self.project, self.task)
            self.receipt["answer_round"] = 1
            self.receipt["answered_question"] = {"round": 0, "token": question.token}
            self.save_receipt()
            self.binding.retire_question(self.project, self.task, 0, question.token)
            proceed.set()
            future.result(timeout=5)
        self.assertFalse((self.task / Question.filename).exists())

    def test_reply_source_retired_before_projection_cleanup(self) -> None:
        self.finish()
        self.binding.retire_reply(self.project, self.task, 0)
        self.reply.unlink()
        self.reply.with_suffix(".accepted.json").unlink()
        self.binding.recover(self.project, self.task, 0)
        self.assertFalse(self.reply.exists())

    def test_run_records_reply_before_retiring_source(self) -> None:
        self.finish()
        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=None)
        manager.__aexit__ = AsyncMock(return_value=False)

        async def call(client: Any, name: str, **kwargs: Any) -> dict[str, str]:
            if name == "get_session":
                return {"agent_session_id": "provider-session"}
            if name == "close_session":
                self.assertTrue(self.reply.with_suffix(".agent.json").exists())
                self.assertFalse((self.binding.decision(self.reply, 0) / "reply").exists())
                return {}
            raise AssertionError(name)

        with patch.object(TermDeck, "client", return_value=manager), patch.object(
                PromptTrace, "listen", return_value=manager), patch.object(TermDeck, "call", side_effect=call):
            text = asyncio.run(TermDeck.run(self.root, self.task, self.route, "prompt", False, self.reply,
                                            label=TaskLabel("scope", "action"), completion=self.binding))
        self.assertEqual(json.loads(text)["answer"], "done")
        self.assertFalse(self.pending.exists())
        self.assertTrue(self.reply.exists())

    def test_answer_delivery_failure_and_uncertainty_preserve_waiting(self) -> None:
        for delivery in ({"delivery": "failed"}, {"delivery": "unconfirmed"}):
            with self.subTest(delivery=delivery):
                if not Question.load(self.project, self.task):
                    self.ask()
                question = Question.load(self.project, self.task)
                question.answer = "yes"
                question.sending = False
                question.save(self.task)
                with patch.object(TermDeck, "call", new=AsyncMock(return_value=delivery)):
                    with self.assertRaisesRegex(RuntimeError, "delivery"):
                        asyncio.run(TermDeck.interactive_result(None, self.project, self.task, self.pending,
                                                               self.receipt, None))
                saved = Question.load(self.project, self.task)
                self.assertEqual(saved.sending, delivery["delivery"] == "unconfirmed")
                self.assertEqual(self.receipt["waiting"], question.token)
                self.assertNotIn("answer_round", self.receipt)

    def test_followup_bound_and_legacy_receipt(self) -> None:
        turn = self.task / ".turns" / "abc"
        turn.mkdir(parents=True)
        (turn / "task.md").write_text("followup", encoding="utf-8")
        reply = turn / ".final.reply"
        binding = self.binding.model_copy(update={"request": "c" * 32, "reply": ".turns/abc/.final.reply"})
        receipt = {**self.receipt, "completion": binding.model_dump()}
        Workspace.save(turn / ".termdeck.json", json.dumps(receipt))
        binding.submit(self.project, self.task, {"answer": "followup"})
        self.assertTrue(reply.exists())
        legacy = {"route": self.route.model_dump(), "session_id": "session", "since": "first"}
        Workspace.save(self.pending, json.dumps(legacy))
        self.assertIsNone(Completion.prepare(self.project, self.task, self.reply, True, True, False))


if __name__ == "__main__":
    unittest.main()
