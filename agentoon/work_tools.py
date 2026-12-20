import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import datetime
from time import sleep
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal
from uuid import uuid4

from pydantic import Field

from agentoon.completion import Completion
from agentoon.config import DESCRIPTION_LIMIT, Provider, Route, Schema, Scope, Text
from agentoon.labels import TaskLabel
from agentoon.progress import Progress
from agentoon.task_description import CalendarDate, Size, TaskDescription
from agentoon.workspace import GOAL, TASK_NAME, Workspace

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer


class QuestionTerminal(Schema):
    receipt_key: ClassVar[str] = "question_terminal"
    native_id: ClassVar[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_-]{1,200}")
    project: Text
    provider: Provider
    conversation: Text
    created: Text

    @classmethod
    def from_native(cls, record: dict[str, object], root: Path) -> "QuestionTerminal":
        for field in ("session_id", "agent_session_id"):
            value = record[field]
            if not isinstance(value, str) or not cls.native_id.fullmatch(value):
                raise ValueError("Invalid native session identity")
        if (record["cwd"] != str(root) or record["worktree_id"] != "root" or record.get("worktree_path")
                or record.get("worktree_managed") or record.get("imported_transcript_id")
                or record.get("fork_parent_agent_session_id")):
            raise ValueError("Invalid native workspace")
        stamp = record["created_at_est"]
        if (not isinstance(stamp, str) or (" " not in stamp and "T" not in stamp)
                or datetime.fromisoformat(stamp).tzinfo is not None):
            raise ValueError("Invalid native creation stamp")
        return cls(project=record["project"], provider=record["agent_kind"],
                   conversation=record["agent_session_id"], created=stamp)


class QuestionOwner(Schema):
    task: Text
    session: str = Field(pattern=r"^[A-Za-z0-9_-]{1,200}$")
    completion: Completion | None = None
    round: int | None = Field(default=None, ge=0)
    terminal: QuestionTerminal | None = None


class Question(Schema):
    filename: ClassVar[str] = ".question.json"
    answer_limit: ClassVar[int] = 12000
    token: str
    question: Text = Field(max_length=1500)
    options: list[Text] = Field(max_length=8)
    recommendation: str
    blocking: bool
    number: int | None = Field(default=None, gt=0)
    owner: QuestionOwner | None = Field(default=None, exclude=True)
    answer: str = ""
    sending: bool = False
    terminal: QuestionTerminal | None = Field(default=None, exclude=True)
    claim: str = Field(default="", exclude=True)
    dispatched: bool = Field(default=False, exclude=True)
    error: str = ""
    retired: bool = False
    retry_revision: str = Field(default="", exclude=True)

    @property
    def revision(self) -> str:
        return hashlib.sha256((self.token + self.retry_revision).encode("utf-8")).hexdigest()

    @property
    def prompt(self) -> str:
        return f"User answer to Agentoon question #{self.number}:\n{self.answer}"

    @classmethod
    def clean_answer(cls, value: str) -> str:
        answer = value.strip()
        if not answer or len(answer) > cls.answer_limit:
            raise ValueError(f"Enter an answer of 1–{cls.answer_limit} characters.")
        if any(char not in "\n\t" and (ord(char) < 32 or 127 <= ord(char) <= 159
                                       or 0xD800 <= ord(char) <= 0xDFFF) for char in answer):
            raise ValueError("The answer contains unsupported control characters.")
        return answer

    @classmethod
    def load(cls, project: Workspace, folder: Path) -> "Question | None":
        path = project.checked(project.runtime(folder).relative_to(project.root) / cls.filename)
        try:
            question = cls.model_validate_json(project.read(path))
        except FileNotFoundError:
            return None
        return None if question.retired else question

    def save(self, folder: Path) -> None:
        Workspace.save(folder / self.filename, self.stored_json())

    def stored_json(self) -> str:
        if self.number is None:
            return self.model_dump_json(include={"token", "question", "options", "recommendation",
                                                 "blocking", "answer", "sending"})
        return json.dumps({**self.model_dump(), "claim": self.claim, "dispatched": self.dispatched,
                           "retry_revision": self.retry_revision,
                           "owner": self.owner.model_dump() if self.owner else None,
                           "terminal": self.terminal.model_dump() if self.terminal else None})


class QuestionStore:
    """Task-local transitions for numbered questions. The caller holds the question guard for mutations."""

    unavailable: ClassVar[str] = "The question is no longer bound to this exact task and terminal."
    changed: ClassVar[str] = "The question changed or has already been answered. Refresh the inbox."
    unconfirmed: ClassVar[str] = "Delivery is unconfirmed. Check the terminal; do not resend."
    failed: ClassVar[str] = "The terminal did not receive the answer. Check the terminal and retry."
    bootstrap_checks: ClassVar[int] = 160
    bootstrap_interval: ClassVar[float] = 0.1
    launch_checks: ClassVar[int] = 20
    native_read_timeout: ClassVar[float] = 2.0

    def __init__(self, project: Workspace, task: Path, slug: str = "", *, desktop: bool | None = None) -> None:
        self.slug: str = slug or os.environ.get("TERMDECK_PROJECT", "")
        self.desktop: bool = bool(os.environ.get("AGENTOON_DESKTOP_PORT")) if desktop is None else desktop
        self.project: Workspace = project
        self.task: Path = task
        self.relative: Path = project.runtime(task).relative_to(project.root)

    def path(self, name: str) -> Path:
        return self.project.checked(self.relative / name)

    def coordinator_identity(self) -> tuple[str | None, QuestionTerminal | None]:
        if self.desktop:
            from fastapi import HTTPException
            from agentoon.desktop.sessions import Bindings

            if not self.slug:
                raise ValueError(self.unavailable)
            try:
                active = Bindings.current_for_task(self.project, self.slug, self.project.task_name(self.task))
            except HTTPException as error:
                raise ValueError(self.unavailable) from error
            if active is None:
                return None, None
            return active.session_id, QuestionTerminal(project=self.slug, provider=active.route.provider,
                                                       conversation=active.agent_session_id,
                                                       created=active.created_at_est)
        path = self.path(".coordinator.json")
        try:
            return json.loads(self.project.read(path))["session_id"], None
        except FileNotFoundError:
            return None, None

    def owner(self, session: str, completion: Completion | None) -> QuestionOwner:
        task_name = self.project.task_name(self.task)
        if self.project.task(task_name) != self.task:
            raise ValueError(self.unavailable)
        owner = QuestionOwner(task=task_name, session=session, completion=completion)
        if completion:
            receipt = completion.receipt(self.project, self.task)
            if receipt["session_id"] != session:
                raise ValueError(self.unavailable)
            owner.round = completion.round(receipt)
            saved = receipt.get(QuestionTerminal.receipt_key)
            if saved is not None:
                owner.terminal = QuestionTerminal.model_validate(saved)
                if (owner.terminal.provider != Route.model_validate(receipt["route"]).provider
                        or (self.slug and owner.terminal.project != self.slug)):
                    raise ValueError(self.unavailable)
            elif self.desktop:
                raise ValueError("The original desktop worker generation was not recorded.")
        else:
            active_session, terminal = self.coordinator_identity()
            if active_session != session:
                raise ValueError(self.unavailable)
            owner.terminal = terminal
        return owner

    def await_coordinator(self, session: str) -> None:
        if not session:
            raise ValueError(self.unavailable)
        for _ in range(self.bootstrap_checks):
            if self.coordinator_identity()[0] == session:
                return
            sleep(self.bootstrap_interval)

    def await_worker_receipt(self, completion: Completion) -> None:
        receipt = completion.path(self.project, self.task).parent / ".termdeck.json"
        for _ in range(self.launch_checks):
            if receipt.is_file():
                return
            sleep(self.bootstrap_interval)

    def native_record(self, session: str) -> dict[str, object]:
        import httpx

        port = int(os.environ.get("AGENTOON_DESKTOP_PORT", "0"))
        if not self.desktop or not 1 <= port <= 65535 or not QuestionTerminal.native_id.fullmatch(session):
            raise ValueError(self.unavailable)
        try:
            response = httpx.get(f"http://127.0.0.1:{port}/api/sessions/{session}",
                                 timeout=self.native_read_timeout, trust_env=False, follow_redirects=False)
            response.raise_for_status()
            record = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise ValueError(self.unavailable) from error
        if not isinstance(record, dict):
            raise ValueError(self.unavailable)
        return record

    def require_live_owner(self, owner: QuestionOwner) -> None:
        try:
            record = self.native_record(owner.session)
            actual = QuestionTerminal.from_native(record, self.project.root)
            if (owner.terminal is not None and actual == owner.terminal and record["session_id"] == owner.session
                    and record["running"] is True and record["dormant"] is False):
                return
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError(self.unavailable) from error
        raise ValueError(self.unavailable)

    def verify(self, question: Question) -> tuple[Path, Provider | None]:
        owner = question.owner
        if question.number is None or owner is None or self.owner(owner.session, owner.completion) != owner:
            raise ValueError(self.unavailable)
        if owner.completion is None:
            return self.path(".coordinator.json"), None
        completion = owner.completion
        reply = completion.path(self.project, self.task)
        receipt = completion.receipt(self.project, self.task)
        checkpoint = reply.name.removeprefix(".").removesuffix(".reply")
        concluded = (reply, reply.parent / "result.json", reply.parent / checkpoint, reply.with_suffix(".agent.json"))
        if (receipt["session_id"] != owner.session or completion.round(receipt) != owner.round
                or receipt.get("waiting", question.token) != question.token
                or any(self.project.checked(path.relative_to(self.project.root)).exists() for path in concluded)):
            raise ValueError(self.unavailable)
        decision = completion.decision(reply, completion.round(receipt))
        if self.project.read(self.path(str((decision / "kind").relative_to(self.task)))) != "question":
            raise ValueError(self.unavailable)
        source = Question.model_validate_json(
            self.project.read(self.path(str((decision / "question").relative_to(self.task)))))
        if ((source.token, source.number, source.owner, source.question, source.options, source.recommendation,
             source.blocking) != (question.token, question.number, owner, question.question, question.options,
                                 question.recommendation, question.blocking)):
            raise ValueError(self.unavailable)
        return reply.parent / ".termdeck.json", Route.model_validate(receipt["route"]).provider

    def allocate(self) -> int:
        directory = self.project.checked(Path(".agentoon/questions"))
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        relative = directory.relative_to(self.project.root)
        sequence = self.project.checked(relative / "sequence")
        descriptor = os.open(sequence, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Expected an unlinked regular question sequence")
            if os.write(descriptor, b".") != 1:
                raise OSError("Incomplete question number reservation")
            return os.lseek(descriptor, 0, os.SEEK_CUR)
        finally:
            os.close(descriptor)

    @staticmethod
    def persist(path: Path, content: str) -> None:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stage:
            temporary = Path(stage.name)
            try:
                stage.write(content)
                stage.flush()
                os.fsync(stage.fileno())
                os.replace(temporary, path)
                directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                temporary.unlink(missing_ok=True)

    def save(self, question: Question) -> None:
        self.persist(self.path(Question.filename), question.stored_json())

    def save_receipt(self, pending: Path, receipt: dict[str, object]) -> None:
        checked = self.project.checked(pending.relative_to(self.project.root))
        self.persist(checked, json.dumps(receipt))

    def current(self, number: int, *, revision: str = "", claim: str = "") -> Question:
        question = Question.load(self.project, self.task)
        if (question is None or question.number != number or (revision and revision != question.revision)
                or (claim and claim != question.claim)):
            raise ValueError(self.changed)
        self.verify(question)
        return question

    def queue(self, question: Question, terminal: QuestionTerminal, answer: str, *, claim_now: bool = False) -> None:
        if question.answer or question.sending:
            raise ValueError(self.changed)
        question.answer = answer
        question.terminal = terminal
        question.error = ""
        if claim_now:
            self.claim_answer(question)
        else:
            self.save(question)

    def claim_answer(self, question: Question) -> None:
        if not question.answer or question.terminal is None or question.sending:
            raise ValueError(self.changed)
        question.sending = True
        question.claim = uuid4().hex
        self.save(question)

    def fail(self, question: Question, message: str) -> None:
        question.answer = ""
        question.sending = False
        question.claim = ""
        question.dispatched = False
        question.retry_revision = uuid4().hex
        question.error = message
        self.save(question)

    def retire(self, question: Question, since: str = "") -> None:
        owner = question.owner
        if owner is None:
            raise ValueError(self.unavailable)
        if self.desktop:
            from agentoon.desktop.conversation_log import ConversationLog

            log = ConversationLog((str(self.project.root), owner.task))
            if question.answer:
                log.append(f"You · Answer #{question.number}", question.answer, "user", question.prompt)
            else:
                log.append(f"Question #{question.number}", "Withdrawn", "withdrawn")
        completion = owner.completion
        if completion:
            if owner.round is None:
                raise ValueError(self.unavailable)
            receipt = completion.receipt(self.project, self.task)
            if receipt["session_id"] != owner.session or completion.round(receipt) != owner.round:
                raise ValueError(self.unavailable)
            marker = {"round": owner.round, "token": question.token}
            receipt["answer_round"] = owner.round + 1
            receipt.pop("waiting", None)
            receipt.pop("answered_question", None)
            receipt.pop("retired_question", None)
            if since:
                receipt["since"] = since
                receipt["answered_question"] = marker
            else:
                receipt["retired_question"] = marker
            self.save_receipt(completion.path(self.project, self.task).parent / ".termdeck.json", receipt)
            completion.recover_retirement(self.project, self.task, receipt)
        else:
            question.retired = True
            question.answer = ""
            self.save(question)
            self.path(Question.filename).unlink(missing_ok=True)


class WorkTools:
    def __init__(self, project: Workspace, folder: Path) -> None:
        self.project = project
        self.folder = folder
        self.kind, self.packages = project.task_ownership(folder)
        self.progress = Progress(folder, project)
        self.completion: Completion | None = None
        self.interactive: bool = False

    def finish_work(self, answer: str) -> str:
        if not self.completion:
            raise ValueError("Missing worker request")
        return self.completion.submit(self.project, self.folder, {"answer": answer})

    def submit_plan(self, children: list[dict[str, object]]) -> str:
        if not self.completion:
            raise ValueError("Missing worker request")
        return self.completion.submit(self.project, self.folder, {"children": children})

    def ask_user(self, question: str, options: list[str] | None = None, recommendation: str = "",
                 blocking: bool = True) -> str:
        request = Question(token=uuid4().hex, question=question, options=options or [],
                           recommendation=recommendation, blocking=blocking)
        if self.interactive and os.environ.get("AGENTOON_DESKTOP_PORT"):
            self.publish_numbered(request)
            if self.project.is_request(self.folder) and self.completion is None:
                return f"#{request.number}"
        elif self.completion:
            _, round_number = self.completion.active(self.project, self.folder)
            self.completion.publish(self.project, self.folder, round_number, {"question": request.model_dump_json()})
        else:
            target = self.project.checked(self.project.runtime(self.folder, True).relative_to(self.project.root) / Question.filename)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent) as stage:
                stage.write(request.model_dump_json())
                stage.flush()
                try:
                    os.link(stage.name, target)
                except FileExistsError as error:
                    raise ValueError("An unanswered question already exists") from error
        instruction = ("End this turn with the single word `Waiting` and await the user's answer." if blocking
                       else "Continue independent work.")
        return f"Question #{request.number}. {instruction}" if request.number else instruction

    def publish_numbered(self, request: Question) -> None:
        completion = self.completion
        store = QuestionStore(self.project, self.folder)
        session = os.environ.get("TERMDECK_SESSION_ID", "")
        if completion:
            store.await_worker_receipt(completion)
        else:
            store.await_coordinator(session)
        owner = store.owner(session, completion)
        store.require_live_owner(owner)
        with Completion.question_guard(self.project, self.folder):
            if store.owner(session, completion) != owner:
                raise ValueError(store.unavailable)
            request.owner = owner
            if Question.load(self.project, self.folder):
                raise ValueError("An unanswered question already exists")
            request.number = store.allocate()
            if completion:
                _, round_number = completion.active_locked(self.project, self.folder)
                completion.publish_locked(self.project, self.folder, round_number,
                                          {"question": request.stored_json()})
                completion.recover_locked(self.project, self.folder, round_number)
            else:
                store.save(request)
            from agentoon.desktop.conversation_log import ConversationLog

            details = [request.question, *(f"• {option}" for option in request.options)]
            if request.recommendation:
                details.append(f"Recommended: {request.recommendation}")
            ConversationLog((str(self.project.root), owner.task)).append(
                f"Question #{request.number}", "\n".join(details), "question")

    def cancel_question(self, number: int) -> str:
        store = QuestionStore(self.project, self.folder)
        session = os.environ.get("TERMDECK_SESSION_ID", "")
        owner = store.owner(session, self.completion)
        question = store.current(number)
        if question.owner != owner or question.answer or question.sending:
            raise ValueError("Only the current owner may cancel an unanswered, unclaimed question")
        store.require_live_owner(owner)
        with Completion.question_guard(self.project, self.folder):
            current = store.current(number)
            if (current.token != question.token or current.owner != owner
                    or store.owner(session, self.completion) != owner or current.answer or current.sending):
                raise ValueError("Only the current owner may cancel an unanswered, unclaimed question")
            store.retire(current)
        return f"Cancelled question #{number}."

    def update_work(self, status: str = "", memory: list[str] | None = None,
                    scope: Literal["task", "domain"] = "task", points: float | None = None,
                    impact: int | None = None, size: Size | None = None, eta_date: CalendarDate | None = None) -> str:
        if scope == "domain" and self.kind != "domain":
            raise ValueError("Domain notes require an owning domain worker")
        if not self.project.record(self.folder) and not (self.folder / GOAL).is_file():
            raise ValueError("Expected a task")
        if points is not None or impact is not None or size is not None or eta_date is not None:
            self.estimate(points, impact, size=size, eta_date=eta_date, fill_only=True)
        if memory:
            owner = self.project.package(self.packages[0]) if scope == "domain" else self.folder
            self.project.append_memory(owner, "\n".join("- " + note.strip().removeprefix("- ")
                                                         for note in memory if note.strip()))
        if status:
            self.progress.report_milestone(status)
        return "ok"

    def estimate(self, points: float | None, impact: int | None, *, fill_only: bool,
                 size: Size | None = None, eta_date: CalendarDate | None = None,
                 specified: set[str] | None = None) -> None:
        with self.project.checked(self.project.runtime(self.folder, True).relative_to(self.project.root) / ".state.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current, body = self.project.task_description(self.folder)
            if not current:
                current = TaskDescription(status="auto")
            fields = current.model_dump()
            for key, value in (("points", points), ("impact", impact), ("size", size), ("eta_date", eta_date)):
                if specified is not None and key not in specified:
                    continue
                if fill_only and key == "size" and fields["points"] is not None:
                    continue
                if fill_only and key == "points" and fields["size"] is not None:
                    continue
                if not fill_only or (fields[key] is None and value is not None):
                    fields[key] = value
            updated = TaskDescription.model_validate(fields)
            if updated != current:
                self.project.save_task_description(self.folder, updated, body)

    def create_subtask(self, name: str, description: str, goal: str, points: float | None = None,
                       impact: int | None = None, size: Size | None = None, eta_date: CalendarDate | None = None) -> str:
        if self.kind not in {"task", "domain"} or not TASK_NAME.fullmatch(name):
            raise ValueError("Use a task or domain parent and a single subtask name")
        TaskLabel.validate_child(name, description)
        if len(description) > DESCRIPTION_LIMIT:
            raise ValueError("Shorten the subtask description")
        folder = self.project.checked(self.folder.relative_to(self.project.root) / name)
        estimates = {key: value for key, value in {"points": points, "impact": impact, "size": size, "eta_date": eta_date}.items() if value is not None}
        metadata = TaskDescription.model_validate({"status": "backlog", **estimates})
        self.project.create_scope(folder, Scope(kind="task", description=description, packages=[]),
                                  goal, plan=metadata)
        return self.project.task_name(folder)

    def remember(self, text: str) -> str:
        if self.kind not in {"task", "domain"}:
            raise ValueError("Only tasks and domain owners can record notes")
        if not text.strip():
            raise ValueError("Supply a decision or lesson")
        return self.update_work(memory=text.splitlines(), scope="task")

    def list_domains(self, path: str = ".", depth: int | None = None, search: str = "") -> str:
        domain = self.project.package(path.removeprefix("/") or ".")
        return self.project.outline(domain, depth, search, tasks=False)

    def list_tasks(self, task_id: str = "", depth: int | None = None, search: str = "") -> str:
        start = self.project.task(task_id) if task_id else self.folder
        if not start.is_relative_to(self.folder):
            raise ValueError("Choose the current task or one of its descendants")
        return self.project.outline(start, depth, search, tasks=True)

    def plan_subtask(self, name: str, description: str, goal: str) -> str:
        return self.create_subtask(name, description, goal)

    def register(self, server: "MCPServer", interactive: bool, completion: str | None = None) -> None:
        self.interactive = interactive
        if interactive and completion is None and os.environ.get("AGENTOON_DESKTOP_PORT"):
            from agentoon.request_tools import RequestTools

            RequestTools(self).register(server)
            return
        if completion is not None:
            if not interactive:
                raise ValueError("Completion needs an interactive worker")
            self.completion = Completion.model_validate_json(completion)
            self.completion.path(self.project, self.folder)
            server.tool(description="Submit the completed result once.")(self.finish_work)
            depth = len(self.folder.relative_to(self.project.top_task(self.folder)).parts)
            if self.kind in {"task", "domain"} and not self.completion.final and depth < self.project.config.max_depth:
                server.tool(description="Submit independent child assignments for execution.")(self.submit_plan)
        if self.kind in {"task", "domain"}:
            server.tool(structured_output=False, description="Save a short decision or lesson for this task or owning domain. Separate notes with newlines.")(self.remember)
            server.tool(structured_output=False, description="List domain paths and short descriptions under path. Depth counts folder levels. Search matches path or description.")(self.list_domains)
            server.tool(structured_output=False, description="List this task and its descendants by ID and title. Optionally narrow by task_id, depth or search text.")(self.list_tasks)
            server.tool(name="create_subtask", description="Track a separate task without launching it.")(self.plan_subtask)
        if interactive:
            server.tool(description="Ask only for missing user decisions. Combine all known questions into one numbered message. For multiple questions use a free-text reply and omit options. One request may be pending.")(
                self.ask_user)
            server.tool(description="Cancel your unanswered Agentoon question by number.")(self.cancel_question)
