import asyncio
import fcntl
import hashlib
import json
import os
import re
from datetime import datetime
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode
from uuid import uuid4

from agentoon.config import CONFIG, Scope
from agentoon.planner_tasks import PlannerTasks
from agentoon.work_tools import Question

if TYPE_CHECKING:
    from agentoon.board import Board


class TaskChatService:
    pending_name = ".chat-pending.json"
    owner_name = ".chat-owner.json"
    session_pattern = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
    stamp_pattern = re.compile(r"([^~]+)~([a-f0-9]{12})\Z")

    def __init__(self, board: "Board") -> None:
        self.board = board
        self.project = board.project

    def path(self, folder: Path, name: str) -> Path:
        return self.project.checked((folder / name).relative_to(self.project.root))

    def task(self, name: str) -> Path:
        folder = self.project.task(name)
        if self.project.task_name(folder) != name:
            raise ValueError("Noncanonical task")
        self.board.task_kind(self.project, folder)
        return folder

    def owner(self, task: Path) -> Path | None:
        for folder in reversed(self.project.task_chain(task)[1:]):
            kind, _ = self.board.task_kind(self.project, folder)
            if kind == "task" and not self.path(folder, ".run.json").exists():
                return folder
        return None

    def binding(self, owner: Path) -> str:
        path = self.path(owner, ".coordinator.json")
        data = json.loads(self.project.read(path))
        session = data.get("session_id") if isinstance(data, dict) else None
        if not isinstance(session, str) or not self.session_pattern.fullmatch(session):
            raise ValueError("Coordinator is offline; start or resume explicitly")
        count = 0
        for folder, files in self.project.folders():
            if not self.project.task_base(folder):
                continue
            states = [folder]
            turns = self.path(folder, ".turns")
            if turns.is_dir():
                states.extend(path for path in turns.iterdir() if path.is_dir() and not path.is_symlink())
            for state in states:
                receipt = self.path(state, ".termdeck.json")
                if receipt.is_file() and (state == folder or not self.path(state, "result.json").exists()):
                    try:
                        pending = json.loads(self.project.read(receipt))
                    except (OSError, ValueError, UnicodeError):
                        raise ValueError("Cannot verify worker bindings") from None
                    if isinstance(pending, dict) and pending.get("session_id") == session:
                        raise ValueError("Coordinator collides with a worker session")
            if ".coordinator.json" not in files:
                continue
            try:
                record = json.loads(self.project.read(self.path(folder, ".coordinator.json")))
            except (OSError, ValueError, UnicodeError):
                raise ValueError("Cannot verify coordinator bindings") from None
            if isinstance(record, dict) and record.get("session_id") == session:
                count += 1
        if count != 1:
            raise ValueError("Ambiguous coordinator binding")
        return session

    async def registration(self) -> str:
        projects = self.board.request_projects
        if projects is None:
            projects = await self.board.registered_projects()
        matches = [name for name, root in projects.items() if root == self.project.root]
        name = self.board.registration_name or (matches[0] if len(matches) == 1 else "")
        if not name or projects.get(name) != self.project.root:
            raise ValueError("Project registration is unavailable")
        return name

    def compose_key(self, task: Path, owner: Path, session: str, state: dict[str, Any], registration: str) -> str:
        fields = [str(self.project.root), registration, self.project.task_name(task), self.project.task_name(owner),
                  session, state.get("agent_kind"), state.get("agent_session_id")]
        return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()

    @contextmanager
    def guard(self, owner: Path) -> Any:
        descriptor = os.open(self.path(owner, ".chat.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as output:
            try:
                fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("Chat operation in progress; wait before clearing") from error
            yield

    def questions_clear(self, task: Path, owner: Path) -> None:
        for folder in {task, owner}:
            path = self.path(folder, Question.filename)
            if path.exists():
                question = Question.load(self.project, folder)
                if question and question.blocking and not question.answer:
                    raise ValueError("Answer the blocking question first")

    async def check(self, task: Path, owner: Path, session: str, *, idle: bool = False,
                    readable: bool = False) -> dict[str, Any]:
        if self.owner(task) != owner or self.binding(owner) != session:
            raise ValueError("Coordinator binding changed")
        if not readable:
            self.questions_clear(task, owner)
        project = await self.registration()
        query = urlencode({"project": project, "worktree_id": "root"})
        sessions = await self.board.deck.request("sessions?" + query)
        matches = [row for row in sessions if row.get("session_id") == session]
        if len(matches) != 1:
            raise ValueError("Coordinator is offline or ambiguous")
        state = matches[0]
        if (state.get("project") != project or state.get("worktree_id") != "root"
                or state.get("agent_kind") not in {"codex", "claude"}
                or state.get("running") is not True or state.get("dormant") is not False
                or (not readable and state.get("needs_attention") is not False)):
            raise ValueError("Coordinator is unavailable; start or resume explicitly")
        if idle and state.get("processing") is not False:
            raise ValueError("Coordinator is busy")
        if self.owner(task) != owner or self.binding(owner) != session:
            raise ValueError("Coordinator binding changed")
        if not readable:
            self.questions_clear(task, owner)
        return state

    @staticmethod
    def compact(page: Any) -> list[dict[str, str]]:
        turns = page.get("turns", []) if isinstance(page, dict) else []
        return [{"role": turn["role"], "text": turn["text"][-12000:]}
                for turn in turns if isinstance(turn, dict) and turn.get("role") in {"user", "assistant"}
                and isinstance(turn.get("text"), str) and turn["text"].strip()][-20:]

    async def choices(self, owner: Path, agent: str) -> dict[str, list[str]]:
        if agent != "codex":
            return {}
        directory = await asyncio.to_thread(self.project.directory, self.project.root)
        available = directory["available"]
        scope = self.project.task_scope(owner) if self.path(owner, CONFIG).is_file() else Scope()
        agents = self.project.task_settings(owner, scope)[2]
        catalog = await self.board.deck.request("agents/codex/models")
        choices: dict[str, list[str]] = {}
        for entry in catalog.get("models", []):
            model = entry.get("id")
            route = "codex:" + model if isinstance(model, str) else ""
            if route not in available or not self.project.config.fresh_allowed(route, agents, available):
                continue
            efforts = [row.get("value") for row in entry.get("reasoning_efforts", []) if isinstance(row, dict)]
            choices[model] = [effort for effort in available[route] if effort in efforts]
        return {model: efforts for model, efforts in choices.items() if efforts}

    async def read(self, name: str) -> dict[str, Any]:
        task = self.task(name)
        owner = self.owner(task)
        result: dict[str, Any] = {"recipient": self.project.task_name(owner) if owner else None, "online": False,
                                  "status": "offline", "binding": None,
                                  "storage_scope": hashlib.sha256(str(self.project.root).encode()).hexdigest(),
                                  "messages": [], "model": None, "effort": None, "choices": {}}
        record: dict[str, Any] = {}
        try:
            record = self.pending(task)
            previous_owner = self.project.task(record["owner"])
            if (record.get("task") == name and record.get("project") == str(self.project.root)
                    and isinstance(record.get("reply"), list)):
                result["task_reply"] = self.compact({"turns": record["reply"]})
            reserved = json.loads(self.project.read(self.path(previous_owner, self.owner_name)))
            if (record.get("task") == name and record.get("project") == str(self.project.root)
                    and reserved == {"task": name, "token": record.get("token")}
                    and isinstance(record.get("token"), str)):
                result["pending"] = {"token": record["token"], "state": "pending" if record.get("since") else "unconfirmed",
                                     "recipient": record["owner"]}
                try:
                    with self.guard(previous_owner):
                        pass
                except ValueError:
                    result["pending"]["state"] = "sending"
        except (OSError, ValueError, KeyError, TypeError, UnicodeError):
            pass
        if not result.get("pending") and owner is not None:
            try:
                reservation = json.loads(self.project.read(self.path(owner, self.owner_name)))
                if (isinstance(reservation, dict) and reservation.get("task") == name
                        and isinstance(reservation.get("token"), str)):
                    status = "unconfirmed"
                    try:
                        with self.guard(owner):
                            pass
                    except ValueError:
                        status = "sending"
                    result["pending"] = {"token": reservation["token"], "state": status,
                                         "recipient": self.project.task_name(owner)}
            except (OSError, ValueError, UnicodeError):
                pass
        try:
            if owner is None:
                raise ValueError("No owning coordinator")
            session = self.binding(owner)
            state = await self.check(task, owner, session, readable=True)
            registration = await self.registration()
            result["binding"] = self.compose_key(task, owner, session, state, registration)
            if result.get("pending") and record.get("token") == result["pending"]["token"] and (record.get("session") != session or record.get("owner") != self.project.task_name(owner)
                                          or record.get("binding") != result["binding"]):
                result["pending"]["state"] = "replaced"
            provider_session = state.get("agent_session_id")
            if (task == owner and isinstance(provider_session, str) and self.session_pattern.fullmatch(provider_session)
                    and state.get("cwd") == str(self.project.root)):
                self.project.save(self.path(task, ".chat-history.json"), json.dumps(
                    {"provider": state["agent_kind"], "session": provider_session}))
            try:
                self.questions_clear(task, owner)
                result["online"] = state.get("needs_attention") is False and state.get("processing") is False
                result["status"] = "ready" if result["online"] else "waiting" if state.get("needs_attention") else "busy"
            except ValueError:
                result["online"] = False
                result["status"] = "waiting"
            if task == owner:
                page = await self.board.deck.request(f"sessions/{session}/history-page")
                await self.check(task, owner, session, readable=True)
                result["messages"] = self.compact(page)
            else:
                result["messages"] = await self.worker_history(task)
                await self.check(task, owner, session, readable=True)
            try:
                usage = await self.board.deck.request(f"sessions/{session}/usage")
                result["model"] = usage.get("model") if isinstance(usage.get("model"), str) else None
                result["effort"] = usage.get("reasoning_effort") if isinstance(usage.get("reasoning_effort"), str) else None
            except (RuntimeError, TimeoutError):
                pass
            state = await self.check(task, owner, session, readable=True)
            result["binding"] = self.compose_key(task, owner, session, state, registration)
            try:
                result["choices"] = await self.choices(owner, state["agent_kind"])
            except (RuntimeError, TimeoutError):
                pass
            await self.check(task, owner, session, readable=True)
        except (OSError, ValueError, RuntimeError, TimeoutError):
            result["online"] = False
            result["binding"] = None
            result["messages"] = []
        if not result["messages"] and task != owner:
            try:
                result["messages"] = await self.worker_history(task)
            except (OSError, ValueError, RuntimeError, TimeoutError):
                pass
        if not result["messages"]:
            receipt = PlannerTasks(self.project).agent_receipt(task)
            if not receipt and task == owner:
                try:
                    saved = json.loads(self.project.read(self.path(task, ".chat-history.json")))
                    if (saved.get("provider") in {"codex", "claude"} and isinstance(saved.get("session"), str)
                            and self.session_pattern.fullmatch(saved["session"])):
                        receipt = ("history", saved["provider"], saved["session"])
                except (OSError, ValueError, UnicodeError, AttributeError):
                    pass
            if receipt:
                try:
                    from termdeck.transcript_service import TranscriptService
                    page = await asyncio.to_thread(TranscriptService().history_page, receipt[1], str(self.project.root), receipt[2])
                    result["messages"] = self.compact(page)
                except (OSError, ValueError, RuntimeError, ImportError):
                    pass
        return result

    async def worker_history(self, task: Path) -> list[dict[str, str]]:
        session = PlannerTasks(self.project).agent_receipts(task)[1]
        if not session or not self.unique_worker(task, session):
            return []
        project = await self.registration()
        query = "sessions?" + urlencode({"project": project, "worktree_id": "root"})
        rows = await self.board.deck.request(query)
        matches = [row for row in rows if row.get("session_id") == session and row.get("project") == project
                   and row.get("worktree_id") == "root" and row.get("agent_kind") in {"codex", "claude"}]
        if len(matches) != 1:
            return []
        page = await self.board.deck.request(f"sessions/{session}/history-page")
        rows = await self.board.deck.request(query)
        matches = [row for row in rows if row.get("session_id") == session and row.get("project") == project
                   and row.get("worktree_id") == "root" and row.get("agent_kind") in {"codex", "claude"}]
        if len(matches) != 1 or not self.unique_worker(task, session):
            return []
        return self.compact(page)

    def pending(self, task: Path) -> dict[str, Any]:
        path = self.path(task, self.pending_name)
        data = json.loads(self.project.read(path))
        if not isinstance(data, dict):
            raise ValueError("Invalid chat receipt")
        return data

    def unique_worker(self, task: Path, session: str) -> bool:
        if not self.session_pattern.fullmatch(session):
            return False
        tasks = PlannerTasks(self.project)
        matches: list[Path] = []
        for folder, files in self.project.folders():
            if not self.project.task_base(folder):
                continue
            if ".coordinator.json" in files:
                try:
                    data = json.loads(self.project.read(self.path(folder, ".coordinator.json")))
                    if isinstance(data, dict) and data.get("session_id") == session:
                        return False
                except (OSError, ValueError, UnicodeError):
                    return False
            if "task.md" in files or "desc.md" in files or "task.yaml" in files:
                if tasks.agent_receipts(folder)[1] == session:
                    matches.append(folder)
        return matches == [task]

    async def verify_compose(self, task: Path, owner: Path, session: str, binding: str) -> dict[str, Any]:
        registration = await self.registration()
        state = await self.check(task, owner, session, idle=True)
        if not binding or self.compose_key(task, owner, session, state, registration) != binding:
            raise ValueError("Recipient changed; review and confirm before sending")
        return state

    async def send(self, name: str, text: str, model: str, effort: str, binding: str) -> dict[str, str]:
        if not isinstance(text, str) or not text.strip() or len(text) > 24000 or text.lstrip().startswith("/"):
            raise ValueError("Enter a non-command message of at most 24000 characters")
        task = self.task(name)
        owner = self.owner(task)
        if owner is None:
            raise ValueError("No owning coordinator task")
        session = self.binding(owner)
        await self.verify_compose(task, owner, session, binding)
        with self.guard(owner):
            return await self.send_locked(name, text, model, effort, binding, task, owner, session)

    async def send_locked(self, name: str, text: str, model: str, effort: str, binding: str,
                          task: Path, owner: Path, session: str) -> dict[str, str]:
        await self.verify_compose(task, owner, session, binding)
        token = uuid4().hex
        owner_path = self.path(owner, self.owner_name)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=owner) as stage:
            json.dump({"task": name, "token": token}, stage)
            stage.flush()
            os.link(stage.name, owner_path)
        record = {"task": name, "owner": self.project.task_name(owner), "session": session, "token": token, "binding": binding,
                  "project": str(self.project.root), "since": ""}
        try:
            self.project.save(self.path(task, self.pending_name), json.dumps(record))
        except (OSError, ValueError):
            owner_path.unlink()
            raise
        attempted = False
        try:
            state = await self.verify_compose(task, owner, session, binding)
            if model or effort:
                usage = await self.board.deck.request(f"sessions/{session}/usage")
                current_model, current_effort = usage.get("model"), usage.get("reasoning_effort")
                if not model or not effort or not current_model or not current_effort:
                    raise ValueError("Current model or effort is unavailable")
                if (model, effort) != (current_model, current_effort):
                    choices = await self.choices(owner, state["agent_kind"])
                    if effort not in choices.get(model, []):
                        raise ValueError("Unsupported model or effort")
                    await self.verify_compose(task, owner, session, binding)
                    ack = await self.board.deck.request(f"sessions/{session}/model", {"model_id": model, "reasoning_effort": effort})
                    if ack.get("model") != model or ack.get("reasoning_effort") != effort:
                        raise RuntimeError("Model change was not confirmed; check the terminal")
            await self.verify_compose(task, owner, session, binding)
            prompt = f"Task: {name}\n\n{text.strip()}"
            attempted = True
            response = await self.board.deck.request(f"sessions/{session}/prompt", {"text": prompt})
            stamp = response.get("since")
            mark = self.stamp_pattern.fullmatch(stamp) if isinstance(stamp, str) else None
            expected = hashlib.sha256(" ".join(prompt.split()).encode()).hexdigest()[:12]
            if (response.get("prompt_submitted") is not True or response.get("delivery") != "confirmed"
                    or response.get("queued") is not False
                    or not mark or mark.group(2) != expected or response.get("session", {}).get("session_id") != session):
                raise RuntimeError("Delivery was not confirmed; check the terminal before retrying")
            datetime.fromisoformat(mark.group(1).replace("Z", "+00:00"))
            await self.check(task, owner, session)
            record["since"] = stamp
            self.project.save(self.path(task, self.pending_name), json.dumps(record))
            return {"token": token, "recipient": record["owner"]}
        except (ValueError, RuntimeError, OSError, TimeoutError):
            if not attempted:
                self.path(owner, self.owner_name).unlink()
                self.path(task, self.pending_name).unlink()
                raise
            return {"token": token, "recipient": record["owner"], "unconfirmed": "true"}

    async def poll(self, name: str, token: str) -> dict[str, Any]:
        task = self.task(name)
        record = self.pending(task)
        owner = self.owner(task)
        if owner is None:
            raise ValueError("No owning coordinator task")
        session = self.binding(owner)
        if (not token or record.get("token") != token or record.get("task") != name
                or record.get("owner") != self.project.task_name(owner) or record.get("session") != session
                or record.get("project") != str(self.project.root) or not record.get("since")):
            raise ValueError("Chat receipt does not match this task and coordinator")
        registration = await self.registration()
        state = await self.check(task, owner, session)
        if record.get("binding") != self.compose_key(task, owner, session, state, registration):
            raise ValueError("Coordinator identity changed; inspect terminal before clearing")
        if isinstance(record.get("reply"), list):
            with self.guard(owner):
                if self.pending(task) != record:
                    raise ValueError("Chat receipt changed")
                owner_path = self.path(owner, self.owner_name)
                if owner_path.exists():
                    reservation = json.loads(self.project.read(owner_path))
                    if reservation == {"task": name, "token": token}:
                        owner_path.unlink()
            return {"messages": self.compact({"turns": record["reply"]}), "pending": False}
        response = await self.board.deck.request(f"sessions/{session}/response/final?" + urlencode({"since": record["since"]}))
        registration = await self.registration()
        state = await self.check(task, owner, session)
        if record.get("binding") != self.compose_key(task, owner, session, state, registration):
            raise ValueError("Coordinator identity changed; inspect terminal before clearing")
        if response.get("session_id") != session:
            raise ValueError("Response session changed")
        replies = self.compact({"turns": response.get("responses", [])})
        replies = [row for row in replies if row["role"] == "assistant"]
        if replies:
            with self.guard(owner):
                current = self.pending(task)
                owner_record = json.loads(self.project.read(self.path(owner, self.owner_name)))
                if current != record or owner_record != {"task": name, "token": token}:
                    raise ValueError("Chat reservation changed")
                record["reply"] = replies
                self.project.save(self.path(task, self.pending_name), json.dumps(record))
                self.path(owner, self.owner_name).unlink()
        return {"messages": replies, "pending": not bool(replies)}

    def clear_unconfirmed(self, name: str, token: str) -> None:
        task = self.task(name)
        try:
            record = self.pending(task)
        except (OSError, ValueError):
            owner = self.owner(task)
            if owner is None:
                raise ValueError("No owning coordinator") from None
            with self.guard(owner):
                owner_path = self.path(owner, self.owner_name)
                if not token or json.loads(self.project.read(owner_path)) != {"task": name, "token": token}:
                    raise ValueError("Chat reservation changed")
                owner_path.unlink()
            return
        owner = self.project.task(record["owner"])
        if (record.get("token") != token and isinstance(record.get("reply"), list)
                and record.get("task") == name and record.get("project") == str(self.project.root)):
            with self.guard(owner):
                owner_path = self.path(owner, self.owner_name)
                if self.pending(task) != record or json.loads(self.project.read(owner_path)) != {"task": name, "token": token}:
                    raise ValueError("Chat reservation changed")
                owner_path.unlink()
            return
        if (not token or record.get("token") != token or record.get("task") != name
                or record.get("owner") != self.project.task_name(owner) or record.get("project") != str(self.project.root)):
            raise ValueError("Chat receipt does not match this task")
        with self.guard(owner):
            owner_path = self.path(owner, self.owner_name)
            if self.pending(task) != record or json.loads(self.project.read(owner_path)) != {"task": name, "token": token}:
                raise ValueError("Chat reservation changed")
            owner_path.unlink()
            self.path(task, self.pending_name).unlink()
