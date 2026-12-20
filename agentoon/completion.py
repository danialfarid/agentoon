import errno
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from copy import copy
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field

from agentoon.config import Route, Schema, Text
from agentoon.workspace import GOAL, Workspace


class Completion(Schema):
    version: Literal[1]
    request: str = Field(pattern=r"^[a-f0-9]{32}$")
    owner: Text
    reply: str = Field(pattern=r"^(\.turns/[A-Za-z0-9]+/)?\.(plan\.json|follow-up\.json|final)\.reply$")
    first: bool
    final: bool
    write: bool
    termdeck_port: int | None = None

    @classmethod
    def prepare(cls, project: Workspace, task: Path, reply: Path, first: bool, final: bool,
                write: bool) -> "Completion | None":
        pending = project.checked((reply.parent / ".termdeck.json").relative_to(project.root))
        project.checked(reply.relative_to(project.root))
        receipt = None
        if pending.exists():
            receipt = json.loads(project.read(pending))
            if not isinstance(receipt, dict):
                raise ValueError("Invalid pending receipt")
            if "completion" not in receipt:
                return None
        request = cls.model_validate(receipt["completion"]).request if receipt is not None else uuid4().hex
        port = cls.model_validate(receipt["completion"]).termdeck_port if receipt is not None else project.termdeck_port
        binding = cls(version=1, request=request, owner=project.task_name(task), reply=str(reply.relative_to(task)),
                      first=first, final=final, write=write, termdeck_port=port)
        if binding.path(project, task) != reply:
            raise ValueError("Unexpected completion target")
        if receipt is not None:
            binding.verify(receipt)
        return binding

    def path(self, project: Workspace, task: Path) -> Path:
        if project.task(self.owner) != task or project.task_name(task) != self.owner:
            raise ValueError("Wrong completion owner")
        relative = task.relative_to(project.root)
        reply = project.checked(relative / self.reply)
        if self.final != (reply.name == ".final.reply"):
            raise ValueError("Wrong completion phase")
        for path in (reply.parent / ".termdeck.json", reply.parent / GOAL, task / GOAL,
                     reply.parent / "result.json", task / ".question.json", reply.with_suffix(".agent.json"),
                     reply.with_suffix(".accepted.json")):
            project.checked(path.relative_to(project.root))
        if not (reply.parent / GOAL).is_file() or not (task / GOAL).is_file():
            raise ValueError("Missing task or turn")
        return reply

    def verify(self, receipt: dict[str, object]) -> None:
        if Completion.model_validate(receipt["completion"]) != self:
            raise ValueError("Stale completion request")
        Route.model_validate(receipt["route"])
        for key in ("session_id", "since"):
            value = receipt[key]
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Invalid TermDeck receipt")

    @classmethod
    def accepted(cls, project: Workspace, task: Path, reply: Path, text: str, first: bool,
                 final: bool, write: bool) -> bool:
        marker = reply.with_suffix(".accepted.json")
        if not marker.is_file():
            return False
        try:
            proof = json.loads(project.read(marker))
            for receipt_path in (reply.parent / ".termdeck.json", reply.with_suffix(".agent.json")):
                if not receipt_path.is_file():
                    continue
                receipt = json.loads(project.read(receipt_path))
                binding = cls.model_validate(receipt["completion"])
                binding.verify(receipt)
                if (binding.path(project, task) == reply and binding.first == first and binding.final == final
                        and binding.write == write and proof == {
                            "request": binding.request,
                            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        }):
                    return True
        except (ValueError, KeyError, TypeError):
            return False
        return False

    @staticmethod
    @contextmanager
    def question_guard(project: Workspace, task: Path) -> Iterator[None]:
        path = project.checked(project.runtime(task, True).relative_to(project.root) / ".question.lock")
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def receipt(self, project: Workspace, task: Path) -> dict[str, object]:
        pending = self.path(project, task).parent / ".termdeck.json"
        receipt = json.loads(project.read(pending))
        self.verify(receipt)
        return receipt

    def recover_retirement(self, project: Workspace, task: Path, receipt: dict[str, object]) -> None:
        retired = receipt.get("retired_question", receipt.get("answered_question"))
        if retired is None:
            return
        if (not isinstance(retired, dict) or type(retired.get("round")) is not int or retired["round"] < 0
                or retired["round"] + 1 != self.round(receipt)
                or not isinstance(retired.get("token"), str) or not retired["token"]):
            raise ValueError("Invalid retired question")
        self.retire_question(project, task, retired["round"], retired["token"])

    def active(self, project: Workspace, task: Path) -> tuple[Path, int]:
        pending = self.path(project, task).parent / ".termdeck.json"
        for _ in range(20):
            if pending.exists():
                break
            time.sleep(0.1)
        with self.question_guard(project, task):
            return self.active_locked(project, task)

    def active_locked(self, project: Workspace, task: Path) -> tuple[Path, int]:
        from agentoon.work_tools import Question

        reply = self.path(project, task)
        receipt = self.receipt(project, task)
        self.recover_retirement(project, task, receipt)
        round_number = self.round(receipt)
        checkpoint = reply.parent / reply.name.removeprefix(".").removesuffix(".reply")
        description, _ = project.task_description(task)
        if description and description.status == "done":
            raise ValueError("Task already finished")
        if any(path.exists() for path in (reply, reply.parent / "result.json", checkpoint,
                                          reply.with_suffix(".agent.json"))):
            raise ValueError("Request already completed")
        if "waiting" in receipt or Question.load(project, task):
            raise ValueError("Await the outstanding question")
        return reply, round_number

    @staticmethod
    def round(receipt: dict[str, object]) -> int:
        value = receipt.get("answer_round", 0)
        if type(value) is not int or value < 0:
            raise ValueError("Invalid answer round")
        return value

    def decision(self, reply: Path, round_number: int) -> Path:
        return reply.parent / f".decision-{self.request}-{round_number}"

    def publish(self, project: Workspace, task: Path, round_number: int, files: dict[str, str]) -> None:
        with self.question_guard(project, task):
            self.publish_locked(project, task, round_number, files)
        self.recover(project, task, round_number)

    def publish_locked(self, project: Workspace, task: Path, round_number: int, files: dict[str, str]) -> None:
        reply = self.path(project, task)
        decision = project.checked(self.decision(reply, round_number).relative_to(project.root))
        stage = Path(tempfile.mkdtemp(prefix=".decision-stage-", dir=reply.parent))
        try:
            for name, contents in files.items():
                (stage / name).write_text(contents, encoding="utf-8")
            (stage / "kind").write_text("question" if "question" in files else "reply", encoding="utf-8")
            current_reply, current_round = self.active_locked(project, task)
            if current_reply != reply or current_round != round_number:
                raise ValueError("Stale answer round")
            if "proof" in files:
                try:
                    orphan = json.loads(project.read(reply.with_suffix(".accepted.json")))
                except FileNotFoundError:
                    pass
                else:
                    self.validate_proof(orphan)
                    os.link(stage / "proof", stage / "repair")
            try:
                os.rename(stage, decision)
            except OSError as error:
                if error.errno in (errno.EEXIST, errno.ENOTEMPTY):
                    raise ValueError("Request already has a decision") from error
                raise
        finally:
            if stage.exists():
                for name in (*files, "kind", "repair"):
                    (stage / name).unlink(missing_ok=True)
                stage.rmdir()

    def recover(self, project: Workspace, task: Path, round_number: int) -> None:
        self.recover_locked(project, task, round_number, question_locked=False)

    def recover_locked(self, project: Workspace, task: Path, round_number: int, *, question_locked: bool = True) -> None:
        from agentoon.work_tools import Question

        reply = self.path(project, task)
        decision = project.checked(self.decision(reply, round_number).relative_to(project.root))
        if not self.recoverable(project, reply, decision, round_number):
            return
        if not decision.is_dir():
            return
        kind = (decision / "kind").read_text(encoding="utf-8")
        if kind == "question":
            source = project.checked((decision / "question").relative_to(project.root))
            try:
                original = Question.model_validate_json(project.read(source))
            except FileNotFoundError:
                self.recoverable(project, reply, decision, round_number)
                return
            if original.number is not None and not question_locked:
                with self.question_guard(project, task):
                    self.recover_locked(project, task, round_number)
                return
            targets = (("question", task / Question.filename),)
        elif kind == "reply":
            targets = (("proof", reply.with_suffix(".accepted.json")), ("reply", reply))
        else:
            raise ValueError("Invalid decision")
        for name, target in targets:
            source = project.checked((decision / name).relative_to(project.root))
            if not self.recoverable(project, reply, decision, round_number):
                return
            try:
                try:
                    os.link(source, target)
                except FileExistsError:
                    if name == "question":
                        original = Question.model_validate_json(project.read(source))
                        current = Question.load(project, task)
                        if current and current.token == original.token:
                            continue
                    elif name == "proof":
                        self.repair_proof(project, reply, decision, source, target)
                        continue
                    elif target.read_bytes() == source.read_bytes():
                        continue
                    raise ValueError("Conflicting published decision")
                if name == "proof":
                    (decision / "repair").unlink(missing_ok=True)
            except FileNotFoundError:
                if source.exists():
                    raise
                self.recoverable(project, reply, decision, round_number)
                return

    def validate_proof(self, proof: object) -> None:
        if (not isinstance(proof, dict) or set(proof) != {"request", "sha256"}
                or proof["request"] != self.request or not isinstance(proof["sha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", proof["sha256"])):
            raise ValueError("Invalid orphan proof")

    def repair_proof(self, project: Workspace, reply: Path, decision: Path, source: Path, target: Path) -> None:
        repair = project.checked((decision / "repair").relative_to(project.root))
        expected = source.read_bytes()
        current = target.read_bytes()
        if current == expected:
            repair.unlink(missing_ok=True)
            return
        self.validate_proof(json.loads(current))
        if reply.exists():
            if target.read_bytes() != expected:
                raise ValueError("Conflicting published reply")
            repair.unlink(missing_ok=True)
            return
        try:
            os.replace(repair, target)
        except FileNotFoundError:
            if target.read_bytes() != expected:
                raise ValueError("Conflicting published proof")

    def recoverable(self, project: Workspace, reply: Path, decision: Path, round_number: int) -> bool:
        pending = reply.parent / ".termdeck.json"
        try:
            text = project.read(pending)
        except FileNotFoundError:
            saved = json.loads(project.read(reply.with_suffix(".agent.json")))
            self.verify(saved)
            agent_session_id = saved.get("agent_session_id")
            if (self.round(saved) != round_number or not isinstance(agent_session_id, str)
                    or not agent_session_id.strip() or (decision / "kind").read_text(encoding="utf-8") != "reply"
                    or any((decision / name).exists() for name in ("reply", "proof", "repair"))):
                raise ValueError("Invalid consumed decision evidence")
            return False
        receipt = json.loads(text)
        self.verify(receipt)
        return self.round(receipt) == round_number

    def retire_question(self, project: Workspace, task: Path, round_number: int, token: str) -> None:
        from agentoon.work_tools import Question

        reply = self.path(project, task)
        source = project.checked((self.decision(reply, round_number) / "question").relative_to(project.root))
        try:
            original = Question.model_validate_json(project.read(source))
        except FileNotFoundError:
            pass
        else:
            if original.token != token:
                raise ValueError("Question retirement does not match its decision")
            source.unlink(missing_ok=True)
        question = Question.load(project, task)
        if question and question.token == token:
            project.checked(task.relative_to(project.root) / Question.filename).unlink(missing_ok=True)

    def retire_reply(self, project: Workspace, task: Path, round_number: int) -> None:
        reply = self.path(project, task)
        decision = project.checked(self.decision(reply, round_number).relative_to(project.root))
        for name in ("reply", "proof"):
            project.checked((decision / name).relative_to(project.root)).unlink(missing_ok=True)

    def submit(self, project: Workspace, task: Path, data: dict[str, object]) -> str:
        from agentoon.runner import Runner

        reply, round_number = self.active(project, task)
        project = copy(project)
        if self.termdeck_port is not None:
            project.termdeck_port = self.termdeck_port
        runner = Runner(project, write=self.write)
        runner.project.interactive = True
        context = runner.project.context(task)
        if reply.parent != task:
            context.goal = project.read(reply.parent / GOAL)
            context.follow_up = task.name
        try:
            response = runner.validate_response(task, context, data, self.first, self.final)
        except (ValueError, FileExistsError, FileNotFoundError) as error:
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError(str(error)) from error
        text = response.model_dump_json(by_alias=True, exclude_unset=True)
        proof = json.dumps({"request": self.request, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
        self.publish(project, task, round_number, {"proof": proof, "reply": text})
        return "Accepted. Stop now."
