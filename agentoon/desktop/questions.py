from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError

from agentoon.completion import Completion
from agentoon.config import Schema
from agentoon.desktop import core
from agentoon.work_tools import Question, QuestionStore, QuestionTerminal
from agentoon.workspace import Workspace

if TYPE_CHECKING:
    from termdeck.server import TermdeckServer
    from termdeck.session_manager import ManagedSession


class InboxAnswer(Schema):
    answer: str = Field(min_length=1, max_length=Question.answer_limit)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class WorkerClaim(Schema):
    task: str = Field(min_length=1, max_length=2000)
    claim: str = Field(pattern=r"^[a-f0-9]{32}$")


class QuestionInbox:
    offline: ClassVar[str] = "The original terminal is unavailable. No new terminal was started."
    busy: ClassVar[str] = "The terminal is not ready to take an answer yet."
    invalid: ClassVar[str] = "The question's original owner could not be verified."

    def __init__(self, server: TermdeckServer, slug: str, project: Workspace) -> None:
        self.server: TermdeckServer = server
        self.slug: str = slug
        self.project: Workspace = project
        self.bindings: dict[str, set[Path]] = defaultdict(set)
        self.tasks: dict[Path, list[tuple[Completion, Path]]] = {}

    def collect(self) -> None:
        coordinators: list[Path] = []
        for folder, files in self.project.folders():
            base = self.project.task_base(folder)
            if base is None or base == folder:
                continue
            if self.project.archived(folder):
                continue
            if "task.yaml" in files or "task.md" in files or ".coordinator.json" in files:
                coordinators.append(folder)
            if self.project.record(folder) and not {Question.filename, ".termdeck.json", ".turns"}.intersection(files):
                continue
            store = QuestionStore(self.project, folder, self.slug, desktop=True)
            direct = store.path(".termdeck.json")
            turns = store.path(".turns")
            links = [direct] if direct.name in files else []
            if turns.is_dir():
                links.extend(self.project.checked((turn / ".termdeck.json").relative_to(self.project.root))
                             for turn in turns.iterdir() if turn.is_dir() and not turn.is_symlink())
            completions: list[tuple[Completion, Path]] = []
            for path in links:
                try:
                    record = json.loads(self.project.read(path))
                except FileNotFoundError:
                    continue
                session = record["session_id"]
                if not isinstance(session, str) or not session:
                    raise ValueError(self.invalid)
                self.bindings[session].add(path)
                if "completion" in record:
                    completions.append((Completion.model_validate(record["completion"]), path))
            if completions or Question.filename in files:
                self.tasks[folder] = completions
        if self.tasks:
            for folder in coordinators:
                store = QuestionStore(self.project, folder, self.slug, desktop=True)
                coordinator, _ = store.coordinator_identity()
                if coordinator:
                    self.bindings[coordinator].add(store.path(".coordinator.json"))

    def loaded(self, task: Path) -> Question | None:
        with Completion.question_guard(self.project, task):
            for completion, pending in self.tasks[task]:
                if completion.path(self.project, task).parent / ".termdeck.json" != pending:
                    raise ValueError(self.invalid)
                try:
                    receipt = completion.receipt(self.project, task)
                except FileNotFoundError:
                    continue
                round_number = completion.round(receipt)
                completion.recover_retirement(self.project, task, receipt)
                decision = completion.decision(completion.path(self.project, task), round_number)
                source = self.project.checked((decision / "question").relative_to(self.project.root))
                if source.is_file() and Question.model_validate_json(self.project.read(source)).number is not None:
                    completion.recover_locked(self.project, task, round_number)
            return Question.load(self.project, task)

    def questions(self) -> list[tuple[QuestionStore, Question]]:
        items: list[tuple[QuestionStore, Question]] = []
        numbers: set[int] = set()
        for task in self.tasks:
            question = self.loaded(task)
            if question and question.number is not None:
                if question.number in numbers:
                    raise ValueError(self.invalid)
                numbers.add(question.number)
                items.append((QuestionStore(self.project, task, self.slug, desktop=True), question))
        return sorted(items, key=lambda item: item[1].number or 0)

    def find(self, number: int) -> QuestionStore:
        for store, question in self.questions():
            if question.number == number:
                return store
        raise ValueError(QuestionStore.changed)

    def terminal(self, store: QuestionStore, question: Question, *, ready: bool = True
                 ) -> tuple[QuestionTerminal, ManagedSession]:
        from termdeck.agents import agent_cli

        path, provider = store.verify(question)
        owner = question.owner
        manager = self.server.manager
        if (owner is None or owner.terminal is None or owner.terminal.project != self.slug
                or self.bindings.get(owner.session) != {path} or manager is None):
            raise ValueError(self.invalid)
        session = manager._sessions.get(owner.session)
        registered = manager.registry.root_for(self.slug)
        if session is None or registered is None or Path(registered).resolve() != self.project.root:
            raise ValueError(self.offline)
        record = session.record
        if (record.session_id != owner.session or record.project != self.slug or record.worktree_id != "root"
                or record.cwd != str(self.project.root) or record.agent_kind not in {"codex", "claude"}
                or (provider is not None and record.agent_kind != provider)
                or record.worktree_path or record.worktree_managed or record.imported_transcript_id
                or record.fork_parent_agent_session_id
                or not record.agent_session_id or not record.created_at_est
                or not session.running or session.dormant
                or (session.lazy_start_pending and not session.detached_live)):
            raise ValueError(self.offline)
        if any(candidate is not session
               and candidate.record.agent_kind == record.agent_kind
               and candidate.record.agent_session_id == record.agent_session_id
               for candidate in manager._sessions.values()):
            raise ValueError(self.invalid)
        target = QuestionTerminal(project=self.slug, provider=record.agent_kind, conversation=record.agent_session_id,
                                  created=record.created_at_est)
        if any(expected is not None and expected != target for expected in (question.terminal, owner.terminal)):
            raise ValueError(self.offline)
        managed_followup = owner.completion is not None and path.parent.parent == store.path(".turns")
        for row in manager.list_closed_sessions(None):
            if row["session_id"] == record.session_id:
                raise ValueError(self.invalid)
            if (row["agent_kind"], row["agent_session_id"]) == (record.agent_kind, record.agent_session_id):
                if (not managed_followup or row["project"] != self.slug or row["cwd"] != record.cwd
                        or row["worktree_id"] != "root"):
                    raise ValueError(self.invalid)
        if ready and (session.attention_required or session.prompt_going_in
                or (session.prompt_submit_lock and session.prompt_submit_lock.locked())
                or session.command_interaction_lock.locked() or agent_cli(record.agent_kind).has_pending_question(session)
                or (question.blocking and manager._processing_state(session))):
            raise ValueError(self.busy)
        return target, session

    def public(self, store: QuestionStore, question: Question, sending: bool) -> dict[str, object]:
        error = question.error
        retryable = not question.answer and not question.sending
        unavailable = ""
        if retryable or question.answer and not question.sending:
            try:
                self.terminal(store, question)
            except ValueError as failure:
                detail = str(failure)
                unavailable = detail if detail in {self.invalid, self.offline, self.busy} else self.invalid
            except (FileNotFoundError, KeyError, TypeError):
                unavailable = self.invalid
        if sending:
            status = "sending"
        elif question.sending:
            status, error = "unconfirmed", QuestionStore.unconfirmed
        elif question.answer and not unavailable:
            status = "queued"
        elif error or unavailable:
            status = "error"
        else:
            status = "open"
        return {"number": question.number, "revision": question.revision, "task_id": self.project.task_name(store.task),
                "task_title": self.project.description(store.task) or store.task.name, "question": question.question,
                "options": question.options, "recommendation": question.recommendation, "blocking": question.blocking,
                "status": status, "can_answer": retryable and not unavailable, "error": error or unavailable}


class QuestionRoutes:
    body_limit: ClassVar[int] = 96 * 1024

    def __init__(self, server: TermdeckServer) -> None:
        self.server: TermdeckServer = server
        self.sending: set[tuple[Path, int, str]] = set()
        self.submissions: set[asyncio.Task[dict[str, str]]] = set()

    async def inbox(self, request: Request) -> QuestionInbox:
        slugs = request.query_params.getlist("project")
        if len(slugs) != 1 or not slugs[0]:
            raise HTTPException(400, "Choose a registered Agentoon project.")
        project = core.workspace(self.server, slugs[0])
        inbox = QuestionInbox(self.server, slugs[0], project)
        try:
            await asyncio.to_thread(inbox.collect)
        except (OSError, ValueError, KeyError, TypeError):
            raise HTTPException(409, "Could not verify this project's question bindings.") from None
        return inbox

    @classmethod
    async def read_body(cls, request: Request) -> object:
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "Expected application/json")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > cls.body_limit:
                raise HTTPException(413, "Question request is too large.")
            data.extend(chunk)
        try:
            return json.loads(data)
        except (ValueError, RecursionError):
            raise HTTPException(400, "Expected a JSON object.") from None

    async def get(self, request: Request) -> JSONResponse:
        inbox = await self.inbox(request)
        try:
            questions = await asyncio.to_thread(inbox.questions)
            rows = [inbox.public(store, question, (inbox.project.root, question.number, question.claim) in self.sending)
                    for store, question in questions if question.number is not None]
            from agentoon.dream_review import DreamReview

            rows.extend(DreamReview(inbox.project).public())
        except (OSError, ValueError, KeyError, TypeError):
            raise HTTPException(409, "Could not read this project's questions.") from None
        return JSONResponse({"questions": rows, "count": len(rows)}, headers={"Cache-Control": "no-store"})

    async def answer(self, number: int, request: Request) -> dict[str, str]:
        try:
            body = InboxAnswer.model_validate(await self.read_body(request))
            answer = Question.clean_answer(body.answer)
        except (ValidationError, ValueError):
            raise HTTPException(422, f"Enter an answer of 1–{Question.answer_limit} characters for the current question.") from None
        inbox = await self.inbox(request)
        try:
            if number < 0:
                from agentoon.dream_review import DreamReview

                reviews = DreamReview(inbox.project)
                if reviews.number(body.revision) != number:
                    raise ValueError(QuestionStore.changed)
                await asyncio.to_thread(reviews.answer, body.revision, answer)
                return {"status": "delivered"}
            store = await asyncio.to_thread(inbox.find, number)
            with Completion.question_guard(inbox.project, store.task):
                question = store.current(number, revision=body.revision)
                if question.answer or question.sending:
                    raise ValueError(QuestionStore.changed)
                terminal, _ = inbox.terminal(store, question)
                managed = question.owner is not None and question.owner.completion is not None
                store.queue(question, terminal, answer, claim_now=not managed)
        except (FileNotFoundError, ValueError, KeyError, TypeError) as error:
            detail = str(error)
            safe = {inbox.invalid, inbox.offline, inbox.busy, QuestionStore.changed}
            raise HTTPException(409, detail if detail in safe else inbox.invalid) from None
        if managed:
            return {"status": "queued"}
        try:
            delivery = await self.submit(inbox, store, number, question.claim, managed=False)
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            raise HTTPException(409, store.unconfirmed) from None
        if delivery["delivery"] == "confirmed":
            return {"status": "delivered"}
        if delivery["delivery"] == "failed":
            raise HTTPException(409, store.failed)
        raise HTTPException(409, store.unconfirmed)

    async def deliver(self, number: int, request: Request) -> dict[str, str]:
        try:
            body = WorkerClaim.model_validate(await self.read_body(request))
        except ValidationError:
            raise HTTPException(422, "Expected a worker delivery claim.") from None
        inbox = await self.inbox(request)
        try:
            task = inbox.project.task(body.task)
            store = QuestionStore(inbox.project, task, inbox.slug, desktop=True)
            return await self.submit(inbox, store, number, body.claim, managed=True)
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            raise HTTPException(409, "The worker's claim is no longer valid.") from None

    async def submit(self, inbox: QuestionInbox, store: QuestionStore, number: int, claim: str, *,
                     managed: bool) -> dict[str, str]:
        with Completion.question_guard(inbox.project, store.task):
            question = store.current(number, claim=claim)
            if (question.dispatched or not question.sending or not question.answer or question.owner is None
                    or question.terminal is None or managed != (question.owner.completion is not None)):
                raise HTTPException(409, "This question does not have an unused delivery claim.")
            try:
                _, session = inbox.terminal(store, question)
            except (FileNotFoundError, ValueError, KeyError, TypeError):
                store.fail(question, store.failed)
                return {"delivery": "failed"}
            question.dispatched = True
            store.save(question)
            prompt = question.prompt
        key = (inbox.project.root, number, claim)
        submission = asyncio.create_task(self.send_and_settle(inbox, store, session, key, prompt, managed))
        self.submissions.add(submission)
        submission.add_done_callback(self.submission_done)
        return await asyncio.shield(submission)

    def submission_done(self, submission: asyncio.Task[dict[str, str]]) -> None:
        self.submissions.discard(submission)
        if not submission.cancelled():
            submission.exception()

    async def send_and_settle(self, inbox: QuestionInbox, store: QuestionStore, session: ManagedSession,
                              key: tuple[Path, int, str], prompt: str, managed: bool) -> dict[str, str]:
        _, number, claim = key
        manager = self.server.manager
        self.sending.add(key)
        try:
            since = self.server._now_stamp(prompt)
            delivery = await manager.submit_existing_prompt(session, prompt, True,
                                                            SubmissionCheck(inbox, store, session, number, claim))
            confirmed = delivery.outcome == "confirmed" and not delivery.queued
            if confirmed or delivery.outcome == "failed":
                with Completion.question_guard(inbox.project, store.task):
                    current = store.current(number, claim=claim)
                    if confirmed:
                        store.retire(current, since if managed else "")
                    else:
                        store.fail(current, store.failed)
                if confirmed:
                    return {"delivery": "confirmed", "since": since}
                return {"delivery": "failed"}
            return {"delivery": "unconfirmed"}
        except (KeyError, OSError, RuntimeError, TimeoutError, ValueError):
            return {"delivery": "unconfirmed"}
        finally:
            self.sending.discard(key)


class SubmissionCheck:
    def __init__(self, inbox: QuestionInbox, store: QuestionStore, session: ManagedSession,
                 number: int, claim: str) -> None:
        self.inbox: QuestionInbox = inbox
        self.store: QuestionStore = store
        self.session: ManagedSession = session
        self.number: int = number
        self.claim: str = claim

    @contextmanager
    def __call__(self) -> Iterator[None]:
        with Completion.question_guard(self.inbox.project, self.store.task):
            question = self.store.current(self.number, claim=self.claim)
            if not question.sending or not question.dispatched or not question.answer:
                raise ValueError(self.store.changed)
            _, session = self.inbox.terminal(self.store, question, ready=False)
            if session is not self.session:
                raise ValueError(self.inbox.offline)
            yield


def install(app: FastAPI, server: TermdeckServer) -> None:
    routes = QuestionRoutes(server)
    app.add_api_route("/api/at/questions", routes.get, methods=["GET"])
    app.add_api_route("/api/at/questions/{number}/answer", routes.answer, methods=["POST"])
    app.add_api_route("/api/at/questions/{number}/deliver", routes.deliver, methods=["POST"])
