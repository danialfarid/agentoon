from __future__ import annotations

import asyncio
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shlex
import stat
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, ClassVar, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import Field, StringConstraints, ValidationError

from agentoon.board import Board
from agentoon.code_tools import CodeTools
from agentoon.coordinator import Coordinator, OpeningWorkspace
from agentoon.completion import Completion
from agentoon.config import CONFIG, ModelName, Provider, Route, Schema, Scope
from agentoon.desktop import core
from agentoon.instructions import Instructions
from agentoon.model_catalog import _rows
from agentoon.planner_tasks import PlannerTasks
from agentoon.project_map import ProjectMap
from agentoon.task_description import DESCRIPTION, TICKET
from agentoon.work_tools import Question, QuestionTerminal
from agentoon.workspace import GOAL, SESSION, Workspace
from termdeck.agents import agent_cli
from termdeck.agents.base import UUID_RE
from termdeck.config import TermdeckConfig
from termdeck.models import SessionRecord
from termdeck.platform_paths import PlatformPaths
from termdeck.server import CreateSessionRequest, RestartSessionRequest, SubmitPromptRequest, TermdeckServer
from termdeck.session_manager import ManagedSession, TerminalSessionManager

NativeId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,200}$", strip_whitespace=False)]
TaskId = Annotated[str, StringConstraints(min_length=1, strip_whitespace=False)]
State = Literal["busy", "unbound", "running", "dormant", "stopped", "closed", "legacy", "unavailable"]
Record = dict[str, object]
Thread = tuple[str, str]
PROVIDERS = frozenset({"codex", "claude"})


class Transition(Schema):
    id: TaskId
    action: Literal["play", "restart", "renew", "fork", "resume", "adopt"]
    first_message: Annotated[str, StringConstraints(max_length=TermdeckConfig.DRAFT_MAX_CHARS, strip_whitespace=False)] = ""
    expected_session_id: NativeId | None
    key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    model: ModelName | None = None
    effort: Annotated[str, Field(pattern=r"^[a-z]+$")] | None = None
    permission: Annotated[str, Field(pattern=r"^[a-z-]+$")] | None = None
    disable_effects: bool = False
    retry_retirement: bool = False
    lifecycle_token: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class Prompt(Schema):
    id: TaskId
    session_id: NativeId
    text: Annotated[str, StringConstraints(min_length=1, max_length=TermdeckConfig.DRAFT_MAX_CHARS, strip_whitespace=False)]
    after_bootstrap: bool = False


class Generation(Schema):
    session_id: NativeId
    route: Route
    agent_session_id: NativeId
    created_at_est: str
    bootstrap_since: str


class Binding(Schema):
    root: str
    project: str
    id: str
    current: Generation
    previous_requests: list[str] = Field(default_factory=list)
    retired: list[Generation] = Field(default_factory=list)


@dataclass(frozen=True)
class Ticket:
    workspace: Workspace
    project: str
    id: str
    folder: Path
    role: str
    coordinator: bool
    planned: bool
    cwds: tuple[Path, ...]

    @classmethod
    def resolve(cls, server: TermdeckServer, project: str, id: str) -> Ticket:
        if not server.desktop_mode or server.manager is None:
            raise HTTPException(403, "Desktop session state is unavailable")
        ws = core.workspace(server, project)
        try:
            folder = ws.task(id)
            if ws.task_name(folder) != id:
                raise ValueError("Use the full canonical task ID")
            if not ws.record(folder) and not folder.is_dir():
                raise HTTPException(404, "Task not found")
            kind, planned = Board.task_kind(ws, folder)
            role, packages = ws.task_ownership(folder)
            if not planned and role != kind:
                raise ValueError("Ambiguous task role")
            owner = ws.task_owner(folder)
            coordinator = kind == "task" or ws.is_request(folder)
            source = ws.source_root(packages[0]) if packages and not coordinator else owner
            cwds = tuple(dict.fromkeys((source, ws.root))) if not coordinator else (ws.root,)
        except (ValueError, OSError) as error:
            raise HTTPException(409, f"Task is not available: {error}") from error
        return cls(ws, project, id, folder, kind, coordinator, planned, cwds)

    @property
    def key(self) -> tuple[str, str]:
        return str(self.workspace.root), self.id

    def busy(self) -> bool:
        if ProjectMap.running(self.folder) or ProjectMap.archiving(self.workspace.top_task(self.folder)):
            return True
        if os.path.lexists(self.workspace.runtime(self.folder) / Question.filename):
            return True
        return any(self.lock_held(self.workspace.runtime(self.folder) / name) for name in (".chat.lock", ".state.lock", ".question.lock"))

    @staticmethod
    def lock_held(path: Path) -> bool:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return True
            try:
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False
        finally:
            os.close(descriptor)

    def eligible(self, allow_busy: bool = False) -> None:
        """`allow_busy`: Restart with settings is allowed at any time; the person confirms interrupting work."""
        if not self.coordinator:
            raise HTTPException(403, "Managed runs are read-only here")
        if not allow_busy and self.busy():
            raise HTTPException(409, "This task has active work, a pending question or another action in progress")


class Bindings:
    DIRECTORY: str = "agentoon-coordinators"

    @classmethod
    def path(cls, ticket: Ticket) -> Path:
        return cls.path_for_key(ticket.key)

    @classmethod
    def path_for_key(cls, key: tuple[str, str]) -> Path:
        digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        return TermdeckConfig.DATA_DIR / cls.DIRECTORY / f"{digest}.json"

    @classmethod
    def load(cls, path: Path) -> Binding | None:
        try:
            if path.resolve() != path or (path.exists() and path.stat().st_nlink != 1):
                raise ValueError("Linked desktop binding")
            saved = Binding.model_validate_json(path.read_bytes())
            generations = (saved.current, *saved.retired)
            if (path != cls.path_for_key((saved.root, saved.id))
                    or len({g.session_id for g in generations}) != len(generations)
                    or len({(g.route.provider, g.agent_session_id) for g in generations}) != len(generations)):
                raise ValueError("Binding does not uniquely identify this task")
            return saved
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise HTTPException(409, "Coordinator binding cannot be validated; no session was selected") from error

    @classmethod
    def read(cls, ticket: Ticket) -> Binding | None:
        saved = cls.load(cls.path(ticket))
        if saved and ((saved.root, saved.id) != ticket.key or saved.project != ticket.project):
            raise HTTPException(409, "Coordinator binding cannot be validated; no session was selected")
        return saved

    @classmethod
    def generations(cls) -> Iterator[Generation]:
        directory = TermdeckConfig.DATA_DIR / cls.DIRECTORY
        try:
            for path in directory.iterdir():
                if re.fullmatch(r"[a-f0-9]{64}\.json", path.name) and (binding := cls.load(path)):
                    yield binding.current
                    yield from binding.retired
        except FileNotFoundError:
            return
        except OSError as error:
            raise HTTPException(409, "Could not verify desktop coordinator ownership") from error

    @classmethod
    def current_for_task(cls, ws: Workspace, project: str, task_id: str) -> Generation | None:
        """Read metadata for the board; routing must use resolve_session instead."""
        try:
            folder = ws.task(task_id)
            if ws.task_name(folder) != task_id:
                return None
            role, planned = Board.task_kind(ws, folder)
            if role != "task" and not ws.is_request(folder):
                return None
            binding = cls.read(Ticket(ws, project, task_id, folder, role, True, planned, (ws.root,)))
        except (HTTPException, OSError, ValueError):
            return None
        return binding.current if binding else None

    @classmethod
    def write(cls, ticket: Ticket, binding: Binding) -> None:
        cls.atomic_write(cls.path(ticket), binding.model_dump_json())

    @staticmethod
    def atomic_write(path: Path, value: str) -> None:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as output:
                temporary = Path(output.name)
                output.write(value)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


class RecordedLaunch:
    """Resume a worker the way it ran: its TermDeck launch record, else the settings its provider transcript recorded."""

    PROXY: ClassVar[re.Pattern[str]] = re.compile(r"^model_providers?(\.[A-Za-z0-9_-]+\.[A-Za-z0-9_.-]+)?=")
    CODEX: ClassVar[dict[str, str]] = {"read-only": "read-only", "workspace-write": "workspace-write",
                                       "danger-full-access": "full-access"}
    CLAUDE: ClassVar[dict[str, str]] = {"bypassPermissions": "full-access", "acceptEdits": "accept-edits", "plan": "plan",
                                        "dontAsk": "dontask", "auto": "auto", "default": "default"}

    def __init__(self, lookup: SessionLookup, entry: HistoryEntry) -> None:
        self.lookup: SessionLookup = lookup
        self.entry: HistoryEntry = entry

    def command(self) -> str | None:
        entry = self.entry
        rows = [row for row in self.lookup.legacy.rows("closed_sessions.json")
                if (row.get("agent_kind"), row.get("agent_session_id")) == (entry.provider, entry.agent_session_id)
                and isinstance(row.get("command"), str) and row["command"].strip()]
        if not rows:
            return None
        return self.without_proxy(agent_cli(entry.provider).resume_command(rows[-1]["command"], entry.agent_session_id))

    @classmethod
    def without_proxy(cls, command: str) -> str:
        """Drop a finished run's per-run model proxy; it is gone once that run ends."""
        parts = shlex.split(command)
        kept: list[str] = []
        index = 0
        while index < len(parts):
            if parts[index] == "-c" and index + 1 < len(parts) and cls.PROXY.match(parts[index + 1]):
                index += 2
                continue
            kept.append(parts[index])
            index += 1
        return shlex.join(kept)

    def transcript(self) -> list[Record]:
        entry = self.entry
        path = self.lookup.server.transcripts.source_path(entry.provider, entry.cwd, entry.agent_session_id)
        rows: list[Record] = []
        try:
            with Path(path).open(encoding="utf-8") as lines:
                for line in lines:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
        except (OSError, TypeError):
            return []
        return rows

    def settings(self) -> tuple[str, str | None, str | None] | None:
        rows = self.transcript()
        if self.entry.provider == "codex":
            contexts = [row["payload"] for row in rows if row.get("type") == "turn_context" and isinstance(row.get("payload"), dict)]
            if not contexts:
                return None
            context = contexts[-1]
            sandbox = context.get("sandbox_policy")
            permission = self.CODEX.get(sandbox.get("type") if isinstance(sandbox, dict) else sandbox)
            return (permission, context.get("model"), context.get("effort")) if permission else None
        modes = [row.get("permissionMode") for row in rows if row.get("type") == "permission-mode" or "permissionMode" in row]
        models = [row["message"].get("model") for row in rows
                  if row.get("type") == "assistant" and isinstance(row.get("message"), dict)]
        permission = self.CLAUDE.get(next((mode for mode in reversed(modes) if mode), ""))
        return (permission, next((model for model in reversed(models) if model), None), None) if permission else None

    def request(self, project: str) -> CreateSessionRequest:
        settings = self.settings()
        if settings is None:
            raise HTTPException(409, "This conversation's original permissions were not recorded, so it was not resumed")
        permission, model, effort = settings
        args = ((["-c", f'model_reasoning_effort="{effort}"'] if self.entry.provider == "codex" else ["--effort", effort])
                if isinstance(effort, str) and re.fullmatch(r"[a-z]+", effort) else [])
        model_name = model if isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_-]*(?:\[1m\])?", model) else ""
        return CreateSessionRequest(project=project, worktree_id="root", cwd=self.entry.cwd, title=self.entry.title,
                                    model=self.entry.provider, permission=permission, model_name=model_name,
                                    additional_args=shlex.join(args), session_ref=self.entry.agent_session_id)


class Resumes:
    """Worker conversations the user resumed from the desktop composer; only these accept desktop prompts."""

    DIRECTORY: str = "agentoon-resumes"

    @classmethod
    def path(cls, ticket: Ticket) -> Path:
        return TermdeckConfig.DATA_DIR / cls.DIRECTORY / Bindings.path_for_key(ticket.key).name

    @classmethod
    def session(cls, ticket: Ticket) -> str | None:
        try:
            saved = json.loads(cls.path(ticket).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(saved, dict) or [saved.get("root"), saved.get("id"), saved.get("project")] != [*ticket.key, ticket.project]:
            return None
        return WorkerReceipt.identifier(saved.get("session_id"))

    @classmethod
    def write(cls, ticket: Ticket, sid: str) -> None:
        Bindings.atomic_write(cls.path(ticket), json.dumps(
            {"root": ticket.key[0], "id": ticket.id, "project": ticket.project, "session_id": sid}))


@dataclass(frozen=True)
class HistoryEntry:
    identity: str
    title: str
    provider: Provider
    cwd: str
    agent_session_id: str
    closed_at_est: str | None = None
    native_stamp: str = ""
    legacy: bool = False
    pollable: bool = False


@dataclass(frozen=True)
class Snapshot:
    state: State
    session: ManagedSession | None = None
    binding: Binding | None = None
    history: tuple[HistoryEntry, ...] = ()
    retirement_pending: bool = False
    current_history: HistoryEntry | None = None
    legacy_history: HistoryEntry | None = None
    unavailable_reason: str | None = None
    uncertain_attempt: bool = False


class LegacyFingerprint(Schema):
    session_id: NativeId
    provider: Provider
    conversation: NativeId
    stamp: str

    @classmethod
    def capture(cls, entry: HistoryEntry) -> LegacyFingerprint:
        return cls(session_id=entry.identity, provider=entry.provider,
                   conversation=entry.agent_session_id, stamp=entry.native_stamp)


class LegacyLineage(Schema):
    root: str
    project: str
    task: str
    current: LegacyFingerprint
    retired: list[LegacyFingerprint]
    retirement: NativeId | None = None


@dataclass(frozen=True)
class WorkerReceipt:
    PENDING: ClassVar[str] = ".termdeck.json"
    NAMES: ClassVar[tuple[str, ...]] = (PENDING, ".plan.json.agent.json", ".follow-up.json.agent.json", ".final.agent.json")

    path: Path
    data: Record
    modified_ns: int

    @staticmethod
    def identifier(value: object) -> str | None:
        return value if isinstance(value, str) and QuestionTerminal.native_id.fullmatch(value) else None

    @staticmethod
    def conversation(provider: object, agent_id: object) -> Thread | None:
        identity = WorkerReceipt.identifier(agent_id)
        return (provider, identity) if isinstance(provider, str) and provider in PROVIDERS and identity else None

    @property
    def pending(self) -> bool:
        return self.path.name == self.PENDING

    @property
    def native_id(self) -> str | None:
        return self.identifier(self.data.get("session_id"))

    @property
    def provider(self) -> object:
        route = self.data.get("route")
        return route.get("provider") if isinstance(route, dict) else None

    @property
    def thread(self) -> Thread | None:
        return self.conversation(self.provider, self.data.get("agent_session_id"))

    @property
    def fingerprint_thread(self) -> Thread | None:
        fingerprint = self.data.get(QuestionTerminal.receipt_key)
        if not isinstance(fingerprint, dict):
            return None
        return self.conversation(fingerprint.get("provider"), fingerprint.get("conversation"))

    def verify(self, ticket: Ticket, native: Record | None) -> None:
        try:
            if "completion" in self.data:
                completion = Completion.model_validate(self.data["completion"])
                reply = completion.path(ticket.workspace, ticket.folder)
                expected = reply.parent / self.PENDING if self.pending else reply.with_suffix(".agent.json")
                if expected != self.path or not self.native_id:
                    raise ValueError("Wrong managed completion receipt")
                completion.verify(self.data)
            if self.pending and native is not None and "route" in self.data and self.provider != native["agent_kind"]:
                raise ValueError("Wrong managed receipt provider")
            if QuestionTerminal.receipt_key in self.data:
                fingerprint = QuestionTerminal.model_validate(self.data[QuestionTerminal.receipt_key])
                if (fingerprint.project != ticket.project or fingerprint.provider != self.provider
                        or not self.fingerprint_thread or (not self.pending and self.thread != self.fingerprint_thread)
                        or (native is not None and fingerprint != QuestionTerminal.from_native(native, Path(str(native["cwd"]))))):
                    raise ValueError("Wrong managed terminal generation")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise HTTPException(409, "The managed receipt does not match this task or terminal") from error


class ReceiptOwnership:
    """Check live and historical claims against canonical tickets without adopting receipts."""

    def __init__(self, ticket: Ticket) -> None:
        self.ticket: Ticket = ticket

    def directories(self, folder: Path) -> Iterator[Path]:
        yield folder
        turns = folder / ".turns"
        if turns.is_dir() and not turns.is_symlink():
            yield from (path for path in turns.iterdir() if path.is_dir() and not path.is_symlink())

    def receipts(self, folder: Path) -> Iterator[WorkerReceipt]:
        workspace = self.ticket.workspace
        for directory in self.directories(folder):
            for name in WorkerReceipt.NAMES:
                if name == WorkerReceipt.PENDING and directory != folder and (
                    (directory / "result.json").exists() or (directory / "result.json").is_symlink()
                ):
                    continue
                path = directory / name
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    data = json.loads(workspace.read(path))
                    if isinstance(data, dict):
                        receipt = WorkerReceipt(path, data, path.stat().st_mtime_ns)
                        identity = receipt.native_id if receipt.pending else receipt.thread
                        if identity is not None:
                            yield receipt
                except (OSError, ValueError, RecursionError):
                    continue

    def selected(self, pending: str | None, saved: Thread | None) -> tuple[WorkerReceipt | None, WorkerReceipt | None]:
        receipts = sorted(self.receipts(self.ticket.folder), key=lambda receipt: (receipt.modified_ns, receipt.path))
        active = next((receipt for receipt in reversed(receipts) if receipt.pending and receipt.native_id == pending), None)
        accepted = next((receipt for receipt in reversed(receipts) if not receipt.pending and receipt.thread == saved), None)
        if (pending and active is None) or (saved and accepted is None):
            raise HTTPException(409, "Managed receipt changed while resolving the task")
        return active, accepted

    def all_tickets(self) -> Iterator[tuple[Path, list[str]]]:
        workspace = self.ticket.workspace
        for folder, files in workspace.folders():
            if not {GOAL, TICKET, DESCRIPTION}.intersection(files):
                continue
            try:
                if workspace.task(workspace.task_name(folder)) != folder:
                    continue
            except ValueError:
                continue
            yield folder, files

    def other_tickets(self) -> Iterator[tuple[Path, list[str]]]:
        for folder, files in self.all_tickets():
            if folder != self.ticket.folder:
                yield folder, files

    def other_receipts(self) -> Iterator[WorkerReceipt]:
        for folder, files in self.other_tickets():
            if (folder / ".turns").is_dir() or set(WorkerReceipt.NAMES).intersection(files):
                yield from self.receipts(folder)

    def require_legacy_exclusive(self, row: Record) -> None:
        identity = row["session_id"]
        thread = (row["agent_kind"], row["agent_session_id"])
        self.require_exclusive((), (row,))
        for folder, files in self.other_tickets():
            if LegacyCoordinator.MARKER in files and LegacyCoordinator.claims(
                    folder / LegacyCoordinator.MARKER, identity, thread,
                    (self.ticket.key[0], self.ticket.workspace.task_name(folder))):
                raise ValueError("Another task also claims this standalone terminal")
            if any(candidate == thread for candidate in LegacyCoordinator.history_claims(folder)):
                raise ValueError("Another task also claims this standalone conversation")
        for receipt in self.receipts(self.ticket.folder):
            if receipt.native_id == identity or receipt.thread == thread or receipt.fingerprint_thread == thread:
                raise ValueError("A worker receipt also claims this standalone terminal")

    def require_exclusive(self, receipts: tuple[WorkerReceipt | None, ...], natives: tuple[Record | None, ...]) -> None:
        native_ids: set[str] = {sid for receipt in receipts if receipt and (sid := receipt.native_id)}
        threads: set[Thread] = {
            thread for receipt in receipts if receipt for thread in (receipt.thread, receipt.fingerprint_thread) if thread
        }
        for native in natives:
            if native:
                native_ids.add(str(native["session_id"]))
                if thread := WorkerReceipt.conversation(native["agent_kind"], native["agent_session_id"]):
                    threads.add(thread)
        for generation in Bindings.generations():
            if generation.session_id in native_ids or (generation.route.provider, generation.agent_session_id) in threads:
                raise HTTPException(409, "A desktop coordinator owns the managed receipt's session or conversation")
        for other in self.other_receipts():
            if other.native_id in native_ids or other.thread in threads or other.fingerprint_thread in threads:
                raise HTTPException(409, "Managed receipt claims the same session or conversation as another task")


class LaunchAttempt:
    """Reserve the bootstrap send durably; an interrupted or uncertain send is never replayed implicitly."""

    @staticmethod
    def path(ticket: Ticket) -> Path:
        return Bindings.path(ticket).with_suffix(".attempt")

    @staticmethod
    def legacy_path(ticket: Ticket) -> Path:
        return Bindings.path(ticket).with_suffix(".legacy-attempt")

    @classmethod
    def legacy_claim(cls, ticket: Ticket, entry: HistoryEntry, action: str) -> None:
        path = cls.legacy_path(ticket)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            json.dump({"task": ticket.id, "original": LegacyFingerprint.capture(entry).model_dump(), "action": action}, output)
            output.flush()
            os.fsync(output.fileno())

    @classmethod
    def exists(cls, ticket: Ticket) -> bool:
        path = cls.path(ticket)
        return path.exists() or path.is_symlink()

    @classmethod
    def claim(cls, ticket: Ticket, sid: str, previous: Binding | None) -> None:
        path = cls.path(ticket)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            json.dump({"root": ticket.key[0], "task": ticket.id, "session": sid,
                       "previous": previous.current.session_id if previous else None}, output)
            output.flush()
            os.fsync(output.fileno())

    @classmethod
    def settled(cls, ticket: Ticket, generation: Generation) -> None:
        try:
            cls.path(ticket).unlink()
        except OSError as error:
            logging.warning("Published coordinator %s still has an attempt marker: %s", generation.session_id, error)

    @classmethod
    def blocks(cls, ticket: Ticket, binding: Binding | None) -> bool:
        if not cls.exists(ticket):
            return False
        if binding is None:
            return True
        try:
            saved = LegacyCoordinator.read_json(cls.path(ticket))
            return not isinstance(saved, dict) or (
                saved.get("root"), saved.get("task"), saved.get("session")
            ) != (*ticket.key, binding.current.session_id)
        except (OSError, ValueError, RecursionError):
            return True


class LegacyCoordinator:
    """Resolve only a canonical ticket marker against immutable identity evidence from local files."""

    MARKER: ClassVar[str] = ".coordinator.json"
    LINEAGE: ClassVar[str] = "agentoon_lifecycle"
    PROOF: ClassVar[str] = "agentoon_lifecycle_proof"
    WORKTREE_FIELDS: ClassVar[tuple[str, ...]] = (
        "worktree_path", "worktree_repository", "worktree_branch", "worktree_base_ref",
        "worktree_base_commit", "worktree_managed",
    )

    def __init__(self, server: TermdeckServer, directory: Path | None = None) -> None:
        self.server: TermdeckServer = server
        self.directory: Path = directory if directory is not None else PlatformPaths.default_data_dir()

    @staticmethod
    def read_json(path: Path) -> object:
        if not path.is_absolute() or path.resolve() != path:
            raise ValueError("Linked or noncanonical state path")
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, encoding="utf-8") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Expected an unlinked regular state file")
            return json.load(source)

    @classmethod
    def marker_id(cls, path: Path) -> str | None:
        try:
            record = cls.read_json(path)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            return None
        return WorkerReceipt.identifier(record.get("session_id")) if isinstance(record, dict) else None

    @classmethod
    def claims(cls, path: Path, sid: str, thread: Thread, owner: tuple[str, str]) -> bool:
        current = cls.marker_id(path)
        if current == sid:
            return True
        try:
            marker = cls.read_json(path)
            if current and isinstance(marker, dict) and cls.LINEAGE not in marker:
                marker = cls.read_json(cls.lineage_path(owner, current))
            if not isinstance(marker, dict) or cls.LINEAGE not in marker:
                return False
            lineage = LegacyLineage.model_validate(marker[cls.LINEAGE])
            return ((lineage.root, lineage.task, lineage.current.session_id) == (*owner, current)
                    and any(row.session_id == sid or (row.provider, row.conversation) == thread
                            for row in (lineage.current, *lineage.retired)))
        except (OSError, ValueError, RecursionError):
            return False

    def lineage(self, ticket: Ticket, marker: Record) -> LegacyLineage | None:
        evidence = marker
        if self.LINEAGE not in evidence:
            # An ordinary standalone delegation can refresh the marker with just session_id.
            try:
                evidence = self.read_json(self.lineage_path(ticket.key, str(marker["session_id"])))
            except FileNotFoundError:
                return None
            if not isinstance(evidence, dict):
                raise ValueError("Standalone lineage evidence is invalid")
        lineage = LegacyLineage.model_validate(evidence[self.LINEAGE])
        proof = evidence.get(self.PROOF)
        expected = self.sign_lineage(ticket, lineage)
        if not isinstance(proof, str) or not hmac.compare_digest(proof, expected):
            raise ValueError("The retired standalone terminal claims are not from a verified renewal")
        rows = [lineage.current, *lineage.retired]
        if ((lineage.root, lineage.task, lineage.project, lineage.current.session_id) !=
                (*ticket.key, ticket.project, marker.get("session_id"))
                or len({row.session_id for row in rows}) != len(rows)
                or len({(row.provider, row.conversation) for row in rows}) != len(rows)
                or (lineage.retirement and lineage.retirement not in {row.session_id for row in lineage.retired})):
            raise ValueError("Standalone coordinator lineage does not match this ticket")
        return lineage

    @staticmethod
    def lineage_path(owner: tuple[str, str], sid: str) -> Path:
        generation = hashlib.sha256(sid.encode()).hexdigest()
        return Bindings.path_for_key(owner).with_suffix(f".legacy-{generation}.json")

    @staticmethod
    def sign_lineage(ticket: Ticket, lineage: LegacyLineage, *, initialize: bool = False) -> str:
        path = Bindings.path(ticket).with_suffix(".legacy-key")
        if initialize and not os.path.lexists(path):
            path.parent.mkdir(mode=0o700, exist_ok=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                json.dump(secrets.token_hex(32), target)
                target.flush()
                os.fsync(target.fileno())
        key = LegacyCoordinator.read_json(path)
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("The standalone lineage key is invalid")
        return hmac.digest(bytes.fromhex(key), lineage.model_dump_json().encode(), "sha256").hex()

    def marker(self, ticket: Ticket) -> Record:
        record = self.read_json(ticket.folder / self.MARKER)
        if not isinstance(record, dict) or not WorkerReceipt.identifier(record.get("session_id")):
            raise ValueError("The task's standalone coordinator marker is invalid")
        return record

    @classmethod
    def history_claims(cls, folder: Path) -> Iterator[tuple[object, str]]:
        for name, field in ((SESSION, "session_id"), (".chat-history.json", "session")):
            try:
                receipt = cls.read_json(folder / name)
            except (OSError, ValueError, RecursionError):
                continue
            if isinstance(receipt, dict) and (identity := WorkerReceipt.identifier(receipt.get(field))):
                route = receipt.get("route")
                provider = route.get("provider") if isinstance(route, dict) else receipt.get("provider")
                yield provider, identity

    @classmethod
    def assigned_receipt(cls, ticket: Ticket) -> bool:
        ownership = ReceiptOwnership(ticket)
        if next(ownership.receipts(ticket.folder), None) is not None:
            return True
        return any(next(cls.history_claims(folder), None) is not None for folder in ownership.directories(ticket.folder))

    def rows(self, name: str) -> list[Record]:
        try:
            data = self.read_json(self.directory / name)
        except FileNotFoundError:
            return []
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise ValueError("Invalid standalone terminal store")
        return data

    def verify_root(self, ticket: Ticket) -> None:
        directory = self.directory.resolve()
        isolated = TermdeckConfig.DATA_DIR.resolve()
        if (directory != self.directory or directory.is_relative_to(isolated) or isolated.is_relative_to(directory)):
            raise ValueError("Standalone store is not separate from the desktop store")
        try:
            projects = self.read_json(self.directory / "projects.json")
        except FileNotFoundError:
            return
        root = projects.get(ticket.project) if isinstance(projects, dict) else None
        if (not isinstance(root, str) or not Path(root).is_absolute() or Path(root).resolve() != ticket.workspace.root
                or sum(isinstance(value, str) and Path(value).is_absolute() and Path(value).resolve() == ticket.workspace.root
                       for value in projects.values()) != 1):
            raise ValueError("Standalone project registration does not match this task")

    def record(self, ticket: Ticket, sid: str) -> tuple[HistoryEntry, Record]:
        self.verify_root(ticket)
        records = [(row, True) for row in self.rows("sessions.json")]
        records.extend((row, False) for row in self.rows("closed_sessions.json"))
        matches = [(row, pollable) for row, pollable in records if row.get("session_id") == sid]
        if len(matches) != 1:
            raise ValueError("The exact standalone terminal record is missing or ambiguous")
        raw, pollable = matches[0]
        provider, conversation, cwd = raw.get("agent_kind"), raw.get("agent_session_id"), raw.get("cwd")
        stamp = raw.get("created_at_est")
        if (not isinstance(provider, str) or provider not in PROVIDERS
                or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation)
                or not isinstance(cwd, str) or not Path(cwd).is_absolute()
                or Path(cwd).resolve(strict=True) != ticket.workspace.root
                or not isinstance(stamp, str) or (" " not in stamp and "T" not in stamp)
                or datetime.fromisoformat(stamp).tzinfo is not None
                or raw.get("project") != ticket.project or raw.get("worktree_id", "root") != "root"
                or any(raw.get(field) for field in (*self.WORKTREE_FIELDS, "imported_transcript_id",
                                                    "fork_parent_agent_session_id"))):
            raise ValueError("Standalone terminal identity does not match this task")
        if sum((row.get("agent_kind"), row.get("agent_session_id")) == (provider, conversation) for row, _ in records) != 1:
            raise ValueError("Standalone provider conversation is ambiguous")
        record = SessionRecord.from_dict(raw)
        ReceiptOwnership(ticket).require_legacy_exclusive(record.to_dict())
        self.source(provider, str(ticket.workspace.root), conversation)
        closed_at = raw.get("closed_at_est")
        return (HistoryEntry(sid, record.title, provider, str(ticket.workspace.root), conversation,
                             closed_at if isinstance(closed_at, str) else None, stamp, True, pollable), raw)

    def entry(self, ticket: Ticket, sid: str) -> HistoryEntry:
        return self.record(ticket, sid)[0]

    def owned(self, ticket: Ticket, saved: LegacyFingerprint) -> HistoryEntry:
        entry = self.entry(ticket, saved.session_id)
        if LegacyFingerprint.capture(entry) != saved:
            raise ValueError("The standalone terminal generation changed")
        return entry

    @staticmethod
    def codex_cwd(path: Path, agent_id: str, cwds: tuple[Path, ...]) -> str:
        with path.open("rb") as rollout:
            first = json.loads(rollout.readline(64 * 1024))
        meta = first["payload"]
        cwd = Path(meta["cwd"])
        if first["type"] != "session_meta" or meta["id"] != agent_id or cwd not in cwds or cwd.resolve() != cwd:
            raise ValueError("Codex transcript does not match its conversation and working directory")
        return str(cwd)

    @staticmethod
    def verify_claude(path: Path, cwd: str, agent_id: str) -> None:
        with path.open("rb") as transcript:
            for _ in range(64):
                raw = transcript.readline(256 * 1024)
                if not raw or not raw.endswith(b"\n"):
                    break
                row = json.loads(raw)
                if not isinstance(row, dict) or row.get("isSidechain"):
                    continue
                session, directory = row.get("sessionId"), row.get("cwd")
                if (session is not None and session != agent_id) or (directory is not None and directory != cwd):
                    raise ValueError("Claude transcript metadata conflicts with the terminal")
                if session == agent_id and directory == cwd:
                    return
        raise ValueError("Claude transcript has no matching conversation and working-directory metadata")

    def source(self, provider: Provider, cwd: str, agent_id: str) -> tuple[tuple[Path, int | None, int, int], ...]:
        agent = agent_cli(provider)
        path = self.server.transcripts.source_path(provider, cwd, agent_id)
        if (path is None or not path.is_absolute() or path.resolve(strict=True) != path
                or agent.session_id_from_path(path) != agent_id
                or (provider == "claude" and path != agent.project_dir(Path(cwd)) / f"{agent_id}.jsonl")):
            raise ValueError("Standalone transcript is missing or outside the provider's session scope")
        segments: list[tuple[Path, int | None, int, int]] = []
        for segment, end in agent.transcript_segments(path):
            if segment.resolve(strict=True) != segment or agent.session_id_from_path(segment) != agent_id:
                raise ValueError("Transcript segment is linked or belongs to a different conversation")
            info = segment.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (end is not None and not 0 <= end <= info.st_size):
                raise ValueError("Transcript segment is linked or invalid")
            if provider == "codex":
                self.codex_cwd(segment, agent_id, (Path(cwd),))
            else:
                self.verify_claude(segment, cwd, agent_id)
            segments.append((segment, end, info.st_dev, info.st_ino))
        return tuple(segments)

    def inspect(self, ticket: Ticket, *, ignore_attempt: bool = False) -> Snapshot:
        marker = ticket.folder / self.MARKER
        try:
            if not ignore_attempt and LaunchAttempt.blocks(ticket, None):
                return Snapshot("unavailable", unavailable_reason="An earlier desktop launch may have delivered its opening message.",
                                uncertain_attempt=True)
            if marker.exists() or marker.is_symlink():
                record = self.marker(ticket)
                lineage = self.lineage(ticket, record)
                entry = self.owned(ticket, lineage.current) if lineage else self.entry(ticket, str(record["session_id"]))
                history = []
                if lineage:
                    for saved in lineage.retired:
                        try:
                            history.append(self.owned(ticket, saved))
                        except (OSError, ValueError, HTTPException, RecursionError):
                            continue
                return Snapshot("legacy", legacy_history=entry, history=tuple(history),
                                retirement_pending=bool(lineage and lineage.retirement))
            if self.assigned_receipt(ticket):
                return Snapshot("unavailable", unavailable_reason="This task has an assigned conversation but no verified coordinator history.")
            if ticket.busy():
                return Snapshot("busy", unavailable_reason="This task is busy. Wait for active work to finish before sending.")
            return Snapshot("unbound")
        except (OSError, ValueError, KeyError, TypeError, RecursionError, HTTPException):
            return Snapshot("unavailable", unavailable_reason="The task's standalone coordinator history could not be verified.")

    def page(self, entry: HistoryEntry, before: int | None, after: int | None) -> Record:
        try:
            source = self.source(entry.provider, entry.cwd, entry.agent_session_id)
            page = self.server.transcripts.history_page(entry.provider, entry.cwd, entry.agent_session_id, before,
                                                        authorized_segments=tuple((p, end) for p, end, _, _ in source),
                                                        after=after)
            if source != self.source(entry.provider, entry.cwd, entry.agent_session_id):
                raise ValueError("Transcript source changed while reading")
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            raise HTTPException(409, "Standalone transcript identity changed") from error
        return {**page, "source_epoch": hashlib.sha256(repr(source).encode()).hexdigest()}


class SessionLookup:
    """Use only this task's receipts and exact native records, including for historical reads."""

    def __init__(self, server: TermdeckServer, standalone_data_dir: Path | None = None) -> None:
        self.server: TermdeckServer = server
        self.legacy: LegacyCoordinator = LegacyCoordinator(server, standalone_data_dir)

    @staticmethod
    def valid_id(value: object) -> bool:
        return WorkerReceipt.identifier(value) is not None

    @classmethod
    def validate(cls, ticket: Ticket, row: Record, sid: str, generation: Generation | None = None) -> None:
        cwd = row["cwd"]
        provider_id = row["agent_session_id"]
        if (row["session_id"] != sid or row["project"] != ticket.project or row["worktree_id"] != "root"
                or row["agent_kind"] not in {"codex", "claude"}
                or not isinstance(cwd, str) or Path(cwd) not in ticket.cwds or Path(cwd).resolve() != Path(cwd)
                or (provider_id is not None and not cls.valid_id(provider_id))
                or row.get("worktree_path") or row.get("worktree_managed")
                or row.get("imported_transcript_id") or row.get("fork_parent_agent_session_id")
                or (generation and (row["agent_kind"], provider_id, row["created_at_est"])
                    != (generation.route.provider, generation.agent_session_id, generation.created_at_est))):
            raise HTTPException(409, "The native session does not match this task's binding")

    def native(self, sid: str) -> ManagedSession | None:
        return self.server.manager._sessions.get(sid)

    def closed(self) -> list[Record]:
        return self.server.manager.list_closed_sessions(None)

    def unique_provider(self, row: Record, closed: list[Record]) -> None:
        key = row["agent_kind"], row["agent_session_id"]
        if key[1] and any(
            (other["agent_kind"], other["agent_session_id"]) == key and other["session_id"] != row["session_id"]
            for other in [*closed, *(ms.record.to_dict() for ms in self.server.manager._sessions.values())]
        ):
            raise HTTPException(409, "Provider conversation has multiple native records")

    def native_row(self, ticket: Ticket, sid: str, closed: list[Record],
                   generation: Generation | None = None) -> tuple[ManagedSession | None, Record | None]:
        ms = self.native(sid)
        matches = [row for row in closed if row["session_id"] == sid]
        if len(matches) + int(ms is not None) > 1:
            raise HTTPException(409, "Native session identity is ambiguous")
        row = ms.record.to_dict() if ms else matches[0] if matches else None
        if row is not None:
            self.validate(ticket, row, sid, generation)
            self.unique_provider(row, closed)
        return ms, row

    @staticmethod
    def state(ms: ManagedSession | None, closed: State) -> State:
        return ("running" if ms.running else "dormant" if ms.dormant else "stopped") if ms else closed

    @staticmethod
    def entry(row: Record) -> HistoryEntry | None:
        if not row["agent_session_id"]:
            return None
        return HistoryEntry(str(row["session_id"]), str(row["title"]), row["agent_kind"], str(row["cwd"]),
                            str(row["agent_session_id"]), row.get("closed_at_est"), native_stamp=str(row["created_at_est"]))

    def coordinator(self, ticket: Ticket, *, ignore_attempt: bool = False) -> Snapshot:
        binding = Bindings.read(ticket)
        if binding is None:
            return self.legacy.inspect(ticket, ignore_attempt=ignore_attempt)
        closed = self.closed()
        history: list[HistoryEntry] = []
        current, row = self.native_row(ticket, binding.current.session_id, closed, binding.current)
        pending = False
        for generation in reversed(binding.retired):
            try:
                ms, prior = self.native_row(ticket, generation.session_id, closed, generation)
            except HTTPException:
                pending = True
                continue
            if ms:
                pending = True
            elif prior is not None and (entry := self.entry(prior)):
                history.append(entry)
        if current is None and row and (entry := self.entry(row)):
            history.append(entry)
        stopped_history = self.entry(row) if row and not (current and current.running) else None
        return Snapshot(self.state(current, "closed" if row else "unavailable"), current, binding, tuple(history),
                        pending, stopped_history, uncertain_attempt=LaunchAttempt.blocks(ticket, binding))

    def receipt_source(self, ticket: Ticket, provider: Provider, agent_id: str) -> str | None:
        transcripts = self.server.transcripts
        if provider == "codex":
            # Codex looks up by conversation ID globally. Its rollout header, not the
            # cwd argument to source_path, supplies the working-directory evidence.
            path = transcripts.source_path(provider, str(ticket.cwds[0]), agent_id)
            if path is None:
                return None
            try:
                return LegacyCoordinator.codex_cwd(path, agent_id, ticket.cwds)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise HTTPException(409, "Saved Codex conversation cannot be verified in the expected working directory") from error
        sources = [str(cwd) for cwd in ticket.cwds if transcripts.source_path(provider, str(cwd), agent_id) is not None]
        if len(sources) > 1:
            raise HTTPException(409, "Receipt transcript location is ambiguous")
        return sources[0] if sources else None

    def worker(self, ticket: Ticket) -> Snapshot:
        saved, pending = PlannerTasks(ticket.workspace).agent_receipts(ticket.folder)
        if not saved and not pending:
            return Snapshot("unavailable")
        ownership = ReceiptOwnership(ticket)
        thread = (saved[1], saved[2]) if saved else None
        active, accepted = ownership.selected(pending, thread)
        closed = self.closed()
        ms, row = self.native_row(ticket, pending, closed) if pending else (None, None)
        if active:
            active.verify(ticket, row)
        received: Record | None = None
        if thread:
            candidates = [native for native in
                          [*closed, *(session.record.to_dict() for session in self.server.manager._sessions.values())]
                          if (native["agent_kind"], native["agent_session_id"]) == thread]
            if len(candidates) > 1:
                raise HTTPException(409, "Managed receipt matches multiple native records")
            if candidates:
                received = candidates[0]
                self.validate(ticket, received, str(received["session_id"]))
            if row and row["agent_kind"] != thread[0]:
                raise HTTPException(409, "Pending native provider conflicts with the accepted receipt")
        if accepted:
            evidence = received
            if accepted.native_id:
                _, evidence = self.native_row(ticket, accepted.native_id, closed)
                if evidence and (evidence["agent_kind"], evidence["agent_session_id"]) != thread:
                    raise HTTPException(409, "Saved worker receipt disagrees with the native conversation")
            accepted.verify(ticket, evidence)
        ownership.require_exclusive((active, accepted), (row, received))
        history: list[HistoryEntry] = []
        if row is not None and not (ms and ms.running) and (entry := self.entry(row)):
            history.append(entry)
        if received:
            if received["session_id"] != pending and (entry := self.entry(received)):
                history.append(entry)
        elif saved:
            _, provider, agent_id = saved
            if source := self.receipt_source(ticket, provider, agent_id):
                history.append(HistoryEntry(f"receipt:{provider}:{agent_id}", ticket.workspace.description(ticket.folder)
                                            or ticket.folder.name, provider, source, agent_id))
        if not (ms and ms.running) and (resumed := Resumes.session(ticket)) and resumed != pending:
            resumed_ms, resumed_row = self.native_row(ticket, resumed, closed)
            if resumed_ms:
                ms = resumed_ms
            if resumed_row and not (resumed_ms and resumed_ms.running) and (entry := self.entry(resumed_row)):
                history = [entry, *(item for item in history if item.identity != entry.identity)]
            elif resumed_ms and resumed_ms.running:
                history = [item for item in history if item.identity != resumed]
        return Snapshot(self.state(ms, "closed" if history else "unavailable"), ms, history=tuple(history))

    def resolve(self, ticket: Ticket) -> Snapshot:
        return self.coordinator(ticket) if ticket.coordinator else self.worker(ticket)

    def verify_desktop_source(self, entry: HistoryEntry) -> None:
        try:
            self.legacy.source(entry.provider, entry.cwd, entry.agent_session_id)
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            raise HTTPException(409, "The original provider conversation cannot be verified") from error


class LegacyPrompt(Schema):
    id: TaskId
    key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    text: Annotated[str, StringConstraints(min_length=1, max_length=TermdeckConfig.DRAFT_MAX_CHARS, strip_whitespace=False)]
    queued: bool = False


@dataclass(frozen=True)
class StandaloneRuntime:
    processing: bool
    attention: bool
    running: bool
    dormant: bool
    record: Record

    @property
    def busy(self) -> bool:
        return self.processing or self.attention


class TranscriptActivity:
    COUNTERS: ClassVar[tuple[str, ...]] = ("subagents", "background_jobs", "monitors")

    @classmethod
    def fields(cls, processing: bool, since: object, activity: object) -> Record:
        started = since if (processing and isinstance(since, (int, float)) and not isinstance(since, bool)
                            and 0 < since <= 253402300799) else None
        counters = {key: activity[key] for key in cls.COUNTERS
                    if type(activity.get(key)) is int and 0 < activity[key] <= 2**31 - 1} if processing and isinstance(activity, dict) else {}
        return {"processing": processing, "processing_since": started, "activity": counters}


class StandaloneBridge:
    """Explicit prompts only. Standalone GET validation and POST delivery are not atomic at the receiver."""

    ORIGIN: ClassVar[str] = "http://127.0.0.1:8530"
    GET_LIMIT: ClassVar[float] = 4.0
    POST_LIMIT: ClassVar[float] = 55.0

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport: httpx.AsyncBaseTransport | None = transport

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[httpx.AsyncClient]:
        transport = self.transport if self.transport is not None else httpx.AsyncHTTPTransport(retries=0, trust_env=False)
        async with httpx.AsyncClient(base_url=self.ORIGIN, transport=transport, trust_env=False,
                                     follow_redirects=False, timeout=httpx.Timeout(self.POST_LIMIT, connect=2.0)) as client:
            yield client

    @staticmethod
    def session_path(entry: HistoryEntry) -> str:
        if not WorkerReceipt.identifier(entry.identity):
            raise ValueError("Invalid standalone terminal ID")
        return f"/api/sessions/{entry.identity}"

    @staticmethod
    def matches(row: object, project: str, entry: HistoryEntry, *, require_thread: bool = True) -> bool:
        if not isinstance(row, dict):
            return False
        cwd = row.get("cwd")
        return (isinstance(cwd, str) and Path(cwd).is_absolute() and Path(cwd).resolve(strict=True) == Path(entry.cwd)
                and (not require_thread or row.get("agent_session_id") == entry.agent_session_id)
                and (row.get("session_id"), row.get("project"), row.get("agent_kind"),
                     row.get("created_at_est"), row.get("worktree_id")) ==
                (entry.identity, project, entry.provider, entry.native_stamp, "root")
                and not any(row.get(key) for key in (*LegacyCoordinator.WORKTREE_FIELDS,
                                                      "imported_transcript_id", "fork_parent_agent_session_id")))

    async def registered(self, client: httpx.AsyncClient, ticket: Ticket) -> bool:
        projects = await self.request(client, "GET", "/api/projects")
        if not isinstance(projects, list) or not all(isinstance(item, dict) for item in projects):
            return False
        matching = [item for item in projects if item.get("name") == ticket.project]
        if len(matching) != 1:
            return False
        root = matching[0].get("root")
        return (isinstance(root, str) and Path(root).is_absolute() and Path(root).resolve(strict=True) == ticket.workspace.root
                and sum(isinstance(item.get("root"), str) and Path(item["root"]).is_absolute()
                        and Path(item["root"]).resolve() == ticket.workspace.root for item in projects) == 1)

    async def request(self, client: httpx.AsyncClient, method: str, path: str, body: Record | None = None) -> object:
        client.cookies.clear()
        return (await client.request(method, path, json=body)).raise_for_status().json()

    async def checked(self, client: httpx.AsyncClient, ticket: Ticket, entry: HistoryEntry, *,
                      initializing: bool = False) -> StandaloneRuntime | None:
        try:
            async with asyncio.timeout(self.GET_LIMIT):
                if not await self.registered(client, ticket):
                    return None
                if entry.pollable:
                    row = await self.request(client, "GET", self.session_path(entry))
                    if (not isinstance(row, dict) or not self.matches(row, ticket.project, entry, require_thread=not initializing)
                            or any(type(row.get(key)) is not bool for key in
                                   ("running", "dormant", "processing", "needs_attention"))):
                        return None
                    return StandaloneRuntime(row["processing"], row["needs_attention"], row["running"], row["dormant"], row)
                rows = await self.request(client, "GET", "/api/closed")
                if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                    return None
                exact = [row for row in rows if row.get("session_id") == entry.identity]
                if len(exact) == 1 and self.matches(exact[0], ticket.project, entry):
                    client.cookies.clear()
                    live = await client.get(self.session_path(entry))
                    if live.status_code == 404:
                        return StandaloneRuntime(False, False, False, False, exact[0])
        except (httpx.HTTPError, OSError, ValueError, RuntimeError, TimeoutError, RecursionError):
            return None
        return None

    async def runtime(self, client: httpx.AsyncClient, ticket: Ticket, entry: HistoryEntry) -> StandaloneRuntime | None:
        online = await self.checked(client, ticket, entry) if entry.pollable else None
        return online if online and online.running and not online.dormant else None

    async def mutate(self, client: httpx.AsyncClient, method: str, path: str, body: Record | None = None) -> object:
        try:
            async with asyncio.timeout(self.POST_LIMIT):
                return await self.request(client, method, path, body)
        except (httpx.HTTPError, OSError, ValueError, RuntimeError, TimeoutError, RecursionError) as error:
            raise HTTPException(409, "Standalone lifecycle outcome not confirmed. Inspect the terminal before taking another action.") from error

    async def send(self, client: httpx.AsyncClient, ticket: Ticket, entry: HistoryEntry, text: str) -> Record:
        try:
            async with asyncio.timeout(self.POST_LIMIT):
                client.cookies.clear()
                response = await client.post(self.session_path(entry) + "/prompt", json={"text": text, "bracketed": True})
                result = response.raise_for_status().json()
                if (isinstance(result, dict) and self.matches(result.get("session"), ticket.project, entry)
                        and result.get("queued") is False):
                    if result.get("prompt_submitted") is True and result.get("delivery") == "confirmed":
                        return {"prompt_submitted": True, "delivery": "confirmed"}
                    if result.get("prompt_submitted") is False and result.get("delivery") == "failed":
                        return {"prompt_submitted": False, "delivery": "failed"}
        except (httpx.HTTPError, OSError, ValueError, RuntimeError, TimeoutError, RecursionError):
            pass
        return {"delivery": "unconfirmed"}


@dataclass(frozen=True)
class CoordinatorSettings:
    permission: str
    model: str | None
    effort: str | None
    effects_disabled: bool
    operations: bool

    @staticmethod
    def operations_args(ticket: Ticket, provider: Provider, writable: bool = False) -> list[str]:
        ws = ticket.workspace
        tools = CodeTools(ws.root, ws.config.tools, False, False, operations_only=True)
        tools.add_role_integrations(ticket.role)
        tools.add_operations(ws.root, ticket.id, ticket.role == "ops" and writable)
        tools.servers["agentoon_ops"]["args"].append("--interactive")
        return tools.arguments(provider)

    @classmethod
    def read(cls, ticket: Ticket, entry: HistoryEntry, record: Record) -> CoordinatorSettings:
        agent = agent_cli(entry.provider)
        command = record.get("command")
        parts = shlex.split(command) if isinstance(command, str) else []
        if not parts or parts.pop(0) != agent.executable:
            raise ValueError("The coordinator command is not a known provider launch")
        Coordinator.strip_external_arguments(entry.provider, parts)
        if ticket.role == "reader":
            CodeTools.strip_legacy_reader_options(parts, entry.provider)
        operations_args = cls.operations_args(ticket, entry.provider, "--write" in Coordinator.task_args(parts))
        if entry.provider == "codex":
            approval = 'mcp_servers.agentoon_ops.tools.{}.approval_mode="approve"'
            for old, current in ((("respond", "cancel_request"), ("ask", "final_answer", "answer_question", "cancel_question")),
                                 (("respond", "cancel_question"), ("final_answer", "answer_question", "cancel_question"))):
                previous = [arg for name in old for arg in ("-c", approval.format(name))]
                if previous[1] not in parts:
                    break
                index = parts.index(previous[1]) - 1
                if parts[index:index + len(previous)] == previous:
                    parts[index:index + len(previous)] = [arg for name in current for arg in ("-c", approval.format(name))]
                    break
        operations = False
        if operations_args:
            count = len(operations_args)
            for index in range(len(parts) - count + 1):
                if parts[index:index + count] == operations_args:
                    del parts[index:index + count]
                    operations = True
                    break
        fields: dict[str, str] = {}
        permissions = ({"--sandbox": {"read-only": "read-only", "workspace-write": "workspace-write"},
                        "--dangerously-bypass-approvals-and-sandbox": {"": "full-access"}} if entry.provider == "codex"
                       else {"--permission-mode": {"acceptEdits": "accept-edits", "plan": "plan", "auto": "auto",
                                                   "manual": "manual", "dontAsk": "dont-ask"},
                             "--dangerously-skip-permissions": {"": "full-access"}})
        while parts:
            flag = parts.pop(0)
            if flag in agent.base_flags:
                continue
            value = parts.pop(0) if flag not in agent.permission_switch_flags and parts else ""
            if flag in permissions and value in permissions[flag]:
                key, setting = "permission", permissions[flag][value]
            elif flag in ("--model", "-m") and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_-]*(?:\[1m\])?", value):
                key, setting = "model", value
            elif flag == "--effort" and entry.provider == "claude" and re.fullmatch("[a-z]+", value):
                key, setting = "effort", value
            elif flag == ("resume" if entry.provider == "codex" else "--resume") and value == entry.agent_session_id:
                key, setting = "thread", value
            elif flag == "-c" and entry.provider == "codex" and value == "tui.whimsy=false":
                key, setting = "effects", value
            elif flag == "-c" and entry.provider == "codex" and value == "check_for_update_on_startup=false":
                key, setting = "updates", value
            elif flag == "-c" and entry.provider == "codex" and (match := re.fullmatch(r'model_reasoning_effort="([a-z]+)"', value)):
                key, setting = "effort", match[1]
            else:
                raise ValueError("Unrecognized coordinator launch settings")
            if key in fields:
                raise ValueError("Conflicting coordinator launch settings")
            fields[key] = setting
        if "permission" not in fields:
            raise ValueError("The original permission level is not explicit")
        return cls(fields["permission"], fields.get("model"), fields.get("effort"), "effects" in fields, operations)

    @staticmethod
    def effort_args(route: Route) -> list[str]:
        return (["-c", f'model_reasoning_effort="{route.effort}"'] if route.provider == "codex"
                else ["--effort", route.effort])

    def restart(self, route: Route | None, disable_effects: bool) -> RestartSessionRequest:
        return RestartSessionRequest(permission=self.permission, model_name=route.name if route else "",
                                     additional_args=shlex.join(self.effort_args(route)) if route else "",
                                     disable_effects=disable_effects)

    def creation(self, ticket: Ticket, route: Route, title: str) -> CreateSessionRequest:
        args = self.operations_args(ticket, route.provider, self.permission == "full-access") if self.operations else []
        if route.provider == "codex":
            args.extend(["-c", "check_for_update_on_startup=false"])
        args.extend(self.effort_args(route))
        return CreateSessionRequest(project=ticket.project, worktree_id="root", cwd=str(ticket.workspace.root), title=title,
                                    model=route.provider, model_name=route.name, additional_args=shlex.join(args),
                                    permission=self.permission, disable_effects=self.effects_disabled)


class SessionRoutes:
    """Explicit task-scoped coordinator transitions with one in-flight mutation per canonical ticket."""

    def __init__(self, server: TermdeckServer, standalone_data_dir: Path | None = None,
                 standalone_transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.server: TermdeckServer = server
        self.lookup: SessionLookup = SessionLookup(server, standalone_data_dir)
        self.bridge: StandaloneBridge = StandaloneBridge(standalone_transport)
        self.relays = AsyncExitStack()
        self.mutating: set[tuple[str, str]] = set()
        self.stopping_trees: set[tuple[str, str]] = set()
        self.entry_secret: bytes = secrets.token_bytes(32)
        self.bootstrapped: dict[str, str] = {}

    def entry_key(self, ticket: Ticket, entry: HistoryEntry) -> str:
        scope = json.dumps([*ticket.key, ticket.project, entry.identity, entry.provider, entry.cwd, entry.agent_session_id,
                            entry.native_stamp, entry.legacy])
        return hmac.digest(self.entry_secret, scope.encode(), "sha256").hex()

    def history_entry(self, ticket: Ticket, entry: HistoryEntry) -> Record:
        return {"key": self.entry_key(ticket, entry), "title": entry.title, "provider": entry.provider,
                "agent_session_id": entry.agent_session_id,
                "closed_at_est": entry.closed_at_est, "pollable": entry.pollable, "legacy": entry.legacy}

    def lifecycle_token(self, ticket: Ticket, entry: HistoryEntry, record: Record, retired: bool) -> str:
        scope = json.dumps(["lifecycle", self.entry_key(ticket, entry), entry.pollable,
                            entry.closed_at_est, record.get("command"), retired])
        return hmac.digest(self.entry_secret, scope.encode(), "sha256").hex()

    def desktop_entry(self, ticket: Ticket, view: Snapshot) -> tuple[HistoryEntry | None, Record]:
        if not view.binding:
            return None, {}
        ms, row = self.lookup.native_row(ticket, view.binding.current.session_id, self.lookup.closed(), view.binding.current)
        entry = self.lookup.entry(row) if row else None
        return (replace(entry, pollable=bool(ms)) if entry else None), row or {}

    def capabilities(self, ticket: Ticket, view: Snapshot, online: StandaloneRuntime | None) -> Record | None:
        if not ticket.coordinator or not (view.binding or view.legacy_history):
            return None
        try:
            entry, row = (self.desktop_entry(ticket, view) if view.binding else
                          self.lookup.legacy.record(ticket, view.legacy_history.identity))
        except (HTTPException, OSError, ValueError, RecursionError):
            entry, row = None, {}
        # Busy is not a reason to refuse Restart with settings -- it is allowed at any time, after the
        # person confirms interrupting the work -- but it still holds back Renew.
        busy = ""
        if ticket.busy():
            busy = "The task has active work, a pending question or another action in progress"
        elif view.session and not (entry and entry.legacy):
            try:
                self.require_idle(view.session)
            except HTTPException as error:
                busy = str(error.detail)
        reason = ""
        if ticket.key in self.mutating:
            reason = "A coordinator action is in progress"
        elif view.uncertain_attempt or (entry and entry.legacy and os.path.lexists(LaunchAttempt.legacy_path(ticket))):
            reason = "An earlier lifecycle action is unresolved"
        elif not entry:
            reason = "The assigned terminal generation is missing or unverified"
        elif entry.legacy and not online:
            reason = "The standalone coordinator could not be verified"
        elif entry.legacy and (online.busy or online.dormant):
            reason = "The standalone coordinator is busy, dormant or needs attention"
        elif entry.legacy and online.record.get("command") != row.get("command"):
            reason = "The standalone settings changed; refresh this task"
        elif view.session:
            pass
        elif not entry.legacy:
            try:
                self.lookup.verify_desktop_source(entry)
            except HTTPException:
                reason = "The original conversation cannot be verified for recovery"
        settings = None
        if entry:
            try:
                settings = CoordinatorSettings.read(ticket, entry, row)
            except ValueError:
                pass
        settings_reason = "The original launch settings cannot be safely preserved"
        restart = reason or ("Retire the previous generation first" if view.retirement_pending else "") or (
            settings_reason if not settings else "")
        if view.legacy_history:
            # The standalone server's own restart still requires an idle coordinator.
            restart = restart or busy
        restart_warning = "" if restart else busy
        renew = reason or busy or (settings_reason if not view.retirement_pending and
                           (not settings or (entry.legacy and not (settings.model and settings.effort))) else "")
        return {"token": self.lifecycle_token(ticket, entry, row, view.retirement_pending) if entry else None,
                "backend": "standalone" if view.legacy_history else "desktop",
                "provider": entry.provider if entry else (view.legacy_history.provider if view.legacy_history
                                                          else view.binding.current.route.provider),
                "title": entry.title if entry else ticket.workspace.description(ticket.folder),
                "restart_reason": restart, "restart_warning": restart_warning, "renew_reason": renew,
                "closed": bool(entry and entry.closed_at_est), "fixed_settings": bool(entry and entry.closed_at_est and entry.legacy),
                "effects_disabled": settings.effects_disabled if settings else False,
                "permission": settings.permission if settings else None,
                "retirement_pending": view.retirement_pending}

    def response(self, ticket: Ticket, view: Snapshot) -> Record:
        ms = view.session
        session = None
        if ms:
            record = ms.record
            session = {key: getattr(record, key) for key in
                       ("session_id", "project", "worktree_id", "title", "title_user_set", "cwd", "agent_kind",
                        "created_at_est", "agent_session_id", "command")}
            processing = view.state == "running" and ms.running and not ms.dormant and self.server.manager._processing_state(ms)
            session.update(running=ms.running, dormant=ms.dormant, exit_code=ms.exit_code,
                           needs_attention=ms.attention_required or agent_cli(record.agent_kind).has_pending_question(ms))
            session.update(TranscriptActivity.fields(processing, ms.processing_started_at,
                                                    agent_cli(record.agent_kind).activity_detail(ms) if processing else None))
        current = view.binding.current if view.binding else None
        return {"id": ticket.id, "role": ticket.role, "coordinator": ticket.coordinator, "state": view.state,
                "session": session, "binding": current.session_id if current else None,
                "model": f"{current.route.provider}:{current.route.name}" if current else None,
                "effort": current.route.effort if current else None, "retirement_pending": view.retirement_pending,
                "current_history": self.history_entry(ticket, view.current_history) if view.current_history else None,
                "history": [self.history_entry(ticket, entry) for entry in view.history],
                "fresh": ticket.coordinator and view.state in {"unbound", "busy"},
                "launchable": ticket.coordinator and view.state == "unbound",
                "busy": view.state == "busy",
                "assigned": ticket.coordinator and view.state not in {"unbound", "busy"},
                "legacy_live": False, "legacy_processing": False, "legacy_processing_since": None, "legacy_activity": {},
                "legacy_history": self.history_entry(ticket, view.legacy_history) if view.legacy_history else None,
                "unavailable_reason": view.unavailable_reason, "renew_blocked": view.uncertain_attempt,
                "resumable": self.resumable(ticket, view),
                "chat": bool(ms) and not ticket.coordinator and view.state == "running"
                        and Resumes.session(ticket) == ms.record.session_id}

    @staticmethod
    def finished(ticket: Ticket) -> bool:
        try:
            plan, _ = ticket.workspace.task_description(ticket.folder)
        except (OSError, ValueError):
            return False
        return bool(plan and plan.status == "done")

    def resumable(self, ticket: Ticket, view: Snapshot) -> bool:
        if view.legacy_history or view.retirement_pending or view.uncertain_attempt:
            return False
        if ticket.coordinator:
            return bool(view.binding) and (view.state == "closed" or (
                view.state in {"stopped", "dormant"} and self.finished(ticket)))
        return view.state in {"closed", "stopped", "dormant"} and bool(view.history or view.session)

    async def resume(self, ticket: Ticket, change: Transition) -> Record:
        if not change.first_message.strip():
            raise HTTPException(422, "Type a message to resume this task")
        if ticket.busy():
            raise HTTPException(409, "This task has active work, a pending question or another action in progress")
        view = self.lookup.resolve(ticket)
        if not self.resumable(ticket, view):
            raise HTTPException(409, view.unavailable_reason or "This task has no saved conversation to resume")
        if ticket.coordinator:
            if (view.binding.current.session_id if view.binding else None) != change.expected_session_id:
                raise HTTPException(409, "The coordinator binding changed; refresh and try again")
            await self.restart(ticket, view, view.binding.current.route, change)
            sid = view.binding.current.session_id
        else:
            sid = await self.resume_worker(ticket, view, change.key)
        await asyncio.to_thread(ticket.workspace.mark, ticket.folder, "active")
        result = await self.server._submit_prompt(sid, SubmitPromptRequest(text=change.first_message))
        response = await self.get(ticket.project, ticket.id)
        response["opening_message_accepted"] = result.get("prompt_submitted") is True
        return response

    async def adopt(self, ticket: Ticket) -> str:
        """Move a coordinator a plain TermDeck started into this desktop: same conversation, same launch command."""
        ticket.eligible()
        view = self.lookup.coordinator(ticket)
        if not ticket.coordinator or view.state != "legacy" or view.legacy_history is None:
            raise HTTPException(409, "This task has no outside coordinator to move in")
        entry, row = self.lookup.legacy.record(ticket, view.legacy_history.identity)
        command = row.get("command")
        if not isinstance(command, str) or not command.strip():
            raise HTTPException(409, "The outside coordinator's launch command was not recorded")
        command = RecordedLaunch.without_proxy(agent_cli(entry.provider).resume_command(command, entry.agent_session_id))
        settings = RecordedLaunch(self.lookup, entry).settings()
        model, effort = (settings[1], settings[2]) if settings else (None, None)
        route = Route(provider=entry.provider, name=model or str(row.get("model_name") or entry.provider),
                      effort=effort or "medium")
        if entry.pollable:
            async with self.bridge.connect() as client:
                online = await self.bridge.checked(client, ticket, entry)
                if not online or online.busy:
                    raise HTTPException(409, "The outside coordinator is busy or needs attention; try again when it is idle")
                reply = await self.bridge.mutate(client, "DELETE", self.bridge.session_path(entry))
                if not isinstance(reply, dict) or reply.get("deleted") != entry.identity:
                    raise HTTPException(409, "The outside terminal was not confirmed closed")
        ms = self.server.manager.create_session(command, entry.cwd, entry.title, ticket.project, worktree_id="root")
        if ms.record.agent_session_id is None:
            ms.record.agent_session_id = entry.agent_session_id
            self.server.manager._persist()
        self.server._broadcast_project_state_snapshot(ticket.project, "root")
        sid = ms.record.session_id
        created = ms.record.created_at_est
        Bindings.write(ticket, Binding(root=str(ticket.workspace.root), project=ticket.project, id=ticket.id,
                                       current=Generation(session_id=sid, route=route, agent_session_id=entry.agent_session_id,
                                                          created_at_est=created, bootstrap_since=entry.native_stamp)))
        (ticket.folder / LegacyCoordinator.MARKER).unlink(missing_ok=True)
        return sid

    async def resume_worker(self, ticket: Ticket, view: Snapshot, key: str | None) -> str:
        if view.session:
            sid = view.session.record.session_id
        else:
            entry = next((item for item in view.history if key is None or self.entry_key(ticket, item) == key), None)
            if entry is None:
                raise HTTPException(409, "That conversation is no longer available for this task")
            closed = self.lookup.closed()
            if any(row["session_id"] == entry.identity for row in closed):
                self.lookup.native_row(ticket, entry.identity, closed)
                self.server.manager.reopen_closed_session(entry.identity)
                sid = entry.identity
            else:
                launch = RecordedLaunch(self.lookup, entry)
                if command := launch.command():
                    ms = self.server.manager.create_session(command, entry.cwd, entry.title, ticket.project, worktree_id="root")
                    self.server._broadcast_project_state_snapshot(ticket.project, "root")
                    sid = ms.record.session_id
                else:
                    native = await self.server._create_session(launch.request(ticket.project))
                    sid = str(native["session_id"])
        Resumes.write(ticket, sid)
        resumed, _ = self.lookup.native_row(ticket, sid, self.lookup.closed())
        if not resumed:
            raise HTTPException(409, "The saved conversation did not restart")
        return sid

    async def get(self, project: str, id: str) -> Record:
        ticket = Ticket.resolve(self.server, project, id)
        view = self.lookup.resolve(ticket)
        entry = view.legacy_history
        online = None
        if entry:
            async with self.bridge.connect() as client:
                online = await self.bridge.checked(client, ticket, entry)
            ticket = Ticket.resolve(self.server, project, id)
            view = self.lookup.resolve(ticket)
            if view.legacy_history != entry:
                online = None
        response = self.response(ticket, view)
        if online and entry and entry.pollable and online.running and not online.dormant:
            response["legacy_live"] = True
            response["legacy_processing"] = online.processing
            response["busy"] = online.busy
            status = TranscriptActivity.fields(online.processing, online.record.get("processing_since"), online.record.get("activity"))
            response["legacy_processing_since"] = status["processing_since"]
            response["legacy_activity"] = status["activity"]
        response["lifecycle"] = self.capabilities(ticket, view, online)
        if response["launchable"] and (ticket.workspace.record(ticket.folder) or (ticket.folder / CONFIG).is_file()):
            response["permission"] = ticket.workspace.task_scope(ticket.folder).permission
        elif response["lifecycle"]:
            response["permission"] = response["lifecycle"]["permission"]
        if response["launchable"] or (ticket.coordinator and view.binding):
            config = ticket.workspace.config
            response["catalog"] = {provider: [{"id": name, "efforts": config.efforts[provider]} for name in names]
                                   for provider, names in config.models.items()}
        return response

    async def history(self, project: str, id: str, key: str, before: int | None = Query(default=None, ge=0),
                      after: int | None = Query(default=None, ge=0)) -> Record:
        ticket = Ticket.resolve(self.server, project, id)
        view = self.lookup.resolve(ticket)
        entries = (*view.history, view.current_history, view.legacy_history)
        entry = next((item for item in entries if item and self.entry_key(ticket, item) == key), None)
        if not entry:
            raise HTTPException(404, "No such history entry for this task")
        if after is not None and (not entry.legacy or before is not None):
            raise HTTPException(422, "A standalone tail cursor cannot be combined with older-page navigation")
        if entry.legacy:
            page = await asyncio.to_thread(self.lookup.legacy.page, entry, before, after)
            latest = self.lookup.resolve(Ticket.resolve(self.server, project, id))
            if not any(item and self.entry_key(ticket, item) == key for item in (*latest.history, latest.legacy_history)):
                raise HTTPException(404, "Standalone transcript is no longer authorized for this task")
            return page
        return await asyncio.to_thread(self.server.transcripts.history_page, entry.provider, entry.cwd,
                                       entry.agent_session_id, before)

    async def route(self, ticket: Ticket, model: str, effort: str) -> Route:
        provider = model.partition(":")[0]
        if provider not in {"codex", "claude"}:
            raise ValueError("Choose an exact provider model and reasoning effort")
        payload = await self.server._list_agent_models(provider)
        discovered = _rows(payload, codex_cache=False)
        ws = ticket.workspace
        levels = discovered if discovered is not None else {
            name: ws.config.efforts[provider] for name in ws.config.models[provider]}
        available = {f"{provider}:{name}": [level for level in efforts if level not in {"none", "minimal", "low"}]
                     for name, efforts in levels.items()}
        local = ws.task_scope(ticket.folder) if ws.record(ticket.folder) or (ticket.folder / CONFIG).is_file() else Scope()
        scope = local.model_copy(update={"kind": "task" if ticket.planned else local.kind, "model": model, "effort": effort})
        return ws.validate_choice(ticket.folder, scope, available).route

    async def launch(self, ticket: Ticket, route: Route, previous: Binding | None, first_message: str,
                     settings: CoordinatorSettings | None = None, original: tuple[HistoryEntry, Record] | None = None,
                     *, fork: bool = False) -> None:
        folder = ticket.folder
        ws = OpeningWorkspace(ticket.workspace.root, termdeck_port=ticket.workspace.termdeck_port)
        ticket.eligible()
        if ticket.planned and previous is None:
            Board.prepare_launch(ws, folder)
        title = original[0].title if original else ws.description(folder) or folder.name
        startup = settings or CoordinatorSettings(
            "workspace-write" if route.provider == "codex" else "accept-edits", route.name, route.effort, False, True)
        request = startup.creation(ticket, route, title)
        if previous:
            bootstrap = first_message
            if fork:
                request._fork_from = previous.current.agent_session_id
        else:
            bootstrap, request.description = await self.opening(ticket, ws, first_message)
        self.require_launch_state(Ticket.resolve(self.server, ticket.project, ticket.id), previous)
        if previous and original:
            self.require_renew_original(ticket, previous, original)
        if previous and LaunchAttempt.exists(ticket):
            LaunchAttempt.path(ticket).unlink()
        existing = set(self.server.manager._sessions) | {row["session_id"] for row in self.lookup.closed()}
        if previous:
            LaunchAttempt.claim(ticket, "pending-create", previous)
        native = await self.server._create_session(request)
        sid = str(native["session_id"])
        if sid in existing:
            raise HTTPException(409, "Native launch returned a terminal that already existed")
        created = self.lookup.native(sid)
        published = False
        try:
            staged, row = self.lookup.native_row(ticket, sid, self.lookup.closed())
            if not staged or not staged.running or not row or row["agent_kind"] != route.provider:
                raise HTTPException(409, "The newly created provider did not start")
            if previous is None:
                self.require_launch_state(Ticket.resolve(self.server, ticket.project, ticket.id), previous)
                LaunchAttempt.claim(ticket, sid, previous)
            else:
                self.require_renew_original(ticket, previous, original)
                Bindings.atomic_write(LaunchAttempt.path(ticket), json.dumps(
                    {"root": ticket.key[0], "task": ticket.id, "session": sid, "previous": previous.current.session_id}))
            result = await self.server._submit_prompt(sid, SubmitPromptRequest(text=bootstrap))
            if result["prompt_submitted"] is False and result["delivery"] == "failed":
                LaunchAttempt.path(ticket).unlink()
            if (result["prompt_submitted"] is not True or result["delivery"] != "confirmed"
                    or result["queued"] or not result.get("since")):
                raise HTTPException(409, "Coordinator bootstrap was not confirmed")
            staged, row = self.lookup.native_row(ticket, sid, self.lookup.closed())
            if not staged or not staged.running or not row or row["agent_kind"] != route.provider or not row["agent_session_id"]:
                raise HTTPException(409, "New provider identity was not confirmed")
            generation = Generation(session_id=sid, route=route, agent_session_id=row["agent_session_id"],
                                    created_at_est=row["created_at_est"], bootstrap_since=str(result["since"]))
            if previous:
                staged_entry = self.lookup.entry(row)
                if staged_entry is None:
                    raise HTTPException(409, "The new provider conversation is missing")
                self.lookup.verify_desktop_source(staged_entry)
                self.require_renew_original(ticket, previous, original)
            else:
                fresh_ticket = Ticket.resolve(self.server, ticket.project, ticket.id)
                fresh_ticket.eligible()
                if self.lookup.coordinator(fresh_ticket, ignore_attempt=True).state != "unbound":
                    raise HTTPException(409, "The previous binding changed during launch")
            retired = [*previous.retired, previous.current] if previous else []
            if any(g.session_id == sid or (g.route.provider, g.agent_session_id) ==
                   (route.provider, generation.agent_session_id) for g in retired):
                raise HTTPException(409, "Renew returned a previously bound conversation")
            previous_requests = previous.previous_requests if previous else []
            if previous and not fork:
                from agentoon.request_tree import RequestTree

                tree = RequestTree(ws)
                previous_requests = [tree.identifier(ws, child) for child in tree.children.get(folder, [])]
            Bindings.write(ticket, Binding(root=str(ws.root), project=ticket.project, id=ticket.id,
                                           current=generation, retired=retired, previous_requests=previous_requests))
            published = True
            LaunchAttempt.settled(ticket, generation)
            if previous and ws.is_request(folder):
                ws.mark(folder, "active")
        finally:
            if not published:
                try:
                    if created is not None and self.lookup.native(sid) is created:
                        await self.server._delete_session(sid)
                except (HTTPException, OSError, RuntimeError) as error:
                    logging.error("Unable to close staged desktop session %s: %s", sid, error)
                    raise HTTPException(409, "Launch failed and its staged terminal could not be closed") from error

    def require_renew_original(self, ticket: Ticket, binding: Binding,
                               original: tuple[HistoryEntry, Record] | None) -> None:
        fresh = Ticket.resolve(self.server, ticket.project, ticket.id)
        fresh.eligible()
        view = self.lookup.coordinator(fresh, ignore_attempt=True)
        if view.binding != binding or view.state not in {"running", "stopped", "dormant", "closed"} or view.retirement_pending:
            raise HTTPException(409, "The original coordinator changed during renewal")
        entry, row = self.desktop_entry(fresh, view)
        if (not original or entry != original[0] or row.get("command") != original[1].get("command")):
            raise HTTPException(409, "The original coordinator identity or settings changed during renewal")
        if view.session:
            self.require_idle(view.session)

    @staticmethod
    async def opening(ticket: Ticket, ws: Workspace, first_message: str) -> tuple[str, str]:
        context = await asyncio.to_thread(ws.context, ticket.folder, include_ticket_requirements=False)
        if first_message:
            return first_message, ""
        plan, body = ws.task_description(ticket.folder)
        requirements = plan.sections(body)[1] if plan else ""
        brief = Instructions.join(context.goal, requirements)
        if len(brief) > TermdeckConfig.DRAFT_MAX_CHARS:
            raise ValueError("Task brief exceeds the native prompt limit")
        return brief, context.goal

    def require_launch_state(self, ticket: Ticket, previous: Binding | None) -> None:
        ticket.eligible()
        view = self.lookup.coordinator(ticket)
        if (view.binding != previous or view.uncertain_attempt or
                (previous is None and view.state != "unbound")):
            raise HTTPException(409, "This task does not have a verified fresh or renewable coordinator")

    async def retire(self, ticket: Ticket, binding: Binding) -> None:
        for generation in binding.retired:
            try:
                fresh = Ticket.resolve(self.server, ticket.project, ticket.id)
                fresh.eligible()
                if Bindings.read(fresh) != binding:
                    raise HTTPException(409, "The current coordinator changed before retirement")
                ms, _ = self.lookup.native_row(fresh, generation.session_id, self.lookup.closed(), generation)
                if ms:
                    self.require_idle(ms)
                    await self.server._delete_session(generation.session_id)
            except (HTTPException, OSError, RuntimeError) as error:
                logging.warning("Desktop session retirement pending: %s (%s)", generation.session_id, error)

    def require_idle(self, ms: ManagedSession) -> None:
        from termdeck.agents import agent_cli

        if (self.server.manager._processing_state(ms) or ms.prompt_going_in or ms.attention_required
                or agent_cli(ms.record.agent_kind).has_pending_question(ms)
                or (ms.prompt_submit_lock and ms.prompt_submit_lock.locked())
                or ms.command_interaction_lock.locked()):
            raise HTTPException(409, "The coordinator is busy or needs attention")

    async def restart(self, ticket: Ticket, view: Snapshot, route: Route, change: Transition) -> None:
        current = view.binding.current
        sid = current.session_id
        if self.server.transcripts.source_path(current.route.provider, str(ticket.workspace.root),
                                               current.agent_session_id) is None:
            raise HTTPException(409, "The original conversation is missing; cannot resume it")
        entry, row = self.desktop_entry(ticket, view)
        if not entry:
            raise HTTPException(409, "The bound terminal generation is missing")
        if view.session:
            if change.action != "restart":
                self.require_idle(view.session)
            # Native Claude may reconcile resume by CLI title, and an empty thread may fall back to a fresh one.
            view.session.cli_title = None
            view.session.resume_fallback_used = True
            settings = CoordinatorSettings.read(ticket, entry, row) if change.action == "restart" else None
            request = settings.restart(route if change.model else None, change.disable_effects) if settings else RestartSessionRequest()
            await self.server._restart_session(sid, request=request)
        else:
            self.lookup.verify_desktop_source(entry)
            settings = CoordinatorSettings.read(ticket, entry, row)
            agent = agent_cli(entry.provider)
            args = [*agent.model_arguments(route.name), *settings.effort_args(route)] if change.model else []
            if change.disable_effects:
                args.extend(agent.disable_effect_arguments())
            command = TerminalSessionManager.append_additional_start_arguments(str(row["command"]), shlex.join(args))
            self.server.manager.reopen_closed_session(sid, exact_resume_command=agent.resume_command(command, entry.agent_session_id))
        resumed, _ = self.lookup.native_row(ticket, sid, self.lookup.closed(), current)
        if not resumed or not resumed.running:
            raise HTTPException(409, "The bound terminal did not restart")
        if route != current.route:
            binding = view.binding.model_copy(update={"current": current.model_copy(update={"route": route})})
            Bindings.write(ticket, binding)

    async def transition(self, ticket: Ticket, change: Transition) -> Record:
        replacing = change.action in {"renew", "fork"} and not change.retry_retirement
        if replacing and not change.first_message.strip():
            raise HTTPException(422, "Enter your first message for the new session")
        if change.retry_retirement and change.first_message:
            raise HTTPException(422, "Retry retirement without a message")
        anytime = change.action == "restart"
        ticket.eligible(allow_busy=anytime)
        view = self.lookup.coordinator(ticket)
        binding = view.binding
        current = binding.current if binding else None
        if view.legacy_history and change.action != "play":
            if change.action == "fork" or change.permission:
                raise HTTPException(422, "Forking or choosing new permissions requires a desktop session")
            ticket.eligible()  # the standalone server's restart still needs an idle task
            await StandaloneLifecycle(self, ticket, change).run()
            response = await self.get(ticket.project, ticket.id)
            if replacing:
                response["opening_message_accepted"] = True
            if response["retirement_pending"]:
                response["error"] = "The new standalone coordinator is authoritative. Retry previous retirement from Terminal."
            return response
        if (current.session_id if current else None) != change.expected_session_id:
            raise HTTPException(409, "The coordinator binding changed; refresh and try again")
        if current is None and view.state != "unbound":
            raise HTTPException(409, view.unavailable_reason or "This task already has read-only coordinator history")
        if change.action != "play" and view.uncertain_attempt:
            raise HTTPException(409, "A previous renewal may have delivered its opening message; no replacement was started")
        if change.first_message and not replacing and (current or change.action != "play" or not change.first_message.strip()):
            raise HTTPException(422, "An opening message requires a new coordinator")
        if bool(change.model) != bool(change.effort) or (change.disable_effects and change.action != "restart"):
            raise HTTPException(422, "Choose both model and effort; effects are a restart setting")
        entry, row = self.desktop_entry(ticket, view) if current else (None, {})
        if change.action != "play" and (not entry or not change.lifecycle_token or not
                hmac.compare_digest(change.lifecycle_token, self.lifecycle_token(ticket, entry, row, view.retirement_pending))):
            raise HTTPException(409, "The coordinator capability changed; refresh and try again")
        if change.retry_retirement or view.retirement_pending:
            if not (change.retry_retirement and change.action == "renew" and binding and view.retirement_pending
                    and not change.model):
                raise HTTPException(409, "Previous coordinator retirement needs attention; retry retirement first")
            await self.retire(ticket, binding)
        elif change.action == "play" and view.state == "running":
            if change.model:
                raise HTTPException(422, "Use Restart with settings to change a running coordinator")
        elif change.action != "play" and not current:
            raise HTTPException(409, "There is no coordinator to restart or renew")
        elif current and (not entry or (not view.session and (view.state != "closed" or change.action == "play"))):
            raise HTTPException(409, "The bound coordinator is missing or closed; use the scoped lifecycle actions")
        else:
            route = await self.route(ticket, change.model, change.effort) if change.model else current.route if current else None
            if route is None:
                raise HTTPException(422, "Choose a provider model and effort before starting")
            ticket = Ticket.resolve(self.server, ticket.project, ticket.id)
            ticket.eligible(allow_busy=anytime)
            refreshed = self.lookup.coordinator(ticket)
            if (refreshed.binding != binding or refreshed.session is not view.session or refreshed.retirement_pending):
                raise HTTPException(409, "The coordinator changed during preparation")
            if current and change.action != "play" and self.desktop_entry(ticket, refreshed) != (entry, row):
                raise HTTPException(409, "The coordinator changed during preparation")
            if view.session and not anytime:
                self.require_idle(view.session)
            if replacing or not current:
                if current:
                    if change.action == "fork" and current.route.provider != route.provider:
                        raise HTTPException(422, "Fork must keep the assigned coordinator provider")
                    self.lookup.verify_desktop_source(entry)
                settings = CoordinatorSettings.read(ticket, entry, row) if current and current.route.provider == route.provider else None
                if change.permission:
                    allowed = {value for value, _ in agent_cli(route.provider).ui_permission_options}
                    if route.provider == "claude":
                        allowed.add("plan")
                    if change.permission not in allowed:
                        raise HTTPException(422, f"Choose one of: {', '.join(sorted(allowed))}")
                    settings = CoordinatorSettings(change.permission, route.name, route.effort, False, True)
                await self.launch(ticket, route, binding, change.first_message, settings, (entry, row) if entry else None,
                                  fork=change.action == "fork")
                if current:
                    await self.retire(ticket, Bindings.read(ticket))
            else:
                if change.action == "play" and change.model:
                    raise HTTPException(422, "Play resumes the bound coordinator without settings changes")
                if current.route.provider != route.provider:
                    raise HTTPException(422, "Use Start fresh to change the provider")
                await self.restart(ticket, refreshed, route, change)
        response = await self.get(ticket.project, ticket.id)
        if change.first_message:
            response["opening_message_accepted"] = True
        if response["retirement_pending"]:
            response["error"] = "The new coordinator is authoritative. Closing the previous terminal failed; retry retirement."
        return response

    async def post(self, project: str, change: Transition) -> Record:
        ticket = Ticket.resolve(self.server, project, change.id)
        if ticket.key in self.mutating:
            raise HTTPException(409, "A coordinator action or send is already in progress")
        self.mutating.add(ticket.key)
        try:
            if change.permission and (change.action not in {"play", "renew"} or change.retry_retirement or
                                      (change.action == "play" and change.expected_session_id is not None)):
                raise HTTPException(422, "A permission is chosen only when starting a new coordinator")
            if change.action == "resume":
                return await self.resume(ticket, change)
            if change.action == "adopt":
                await self.adopt(ticket)
                return await self.get(ticket.project, ticket.id)
            return await self.transition(ticket, change)
        except (ValidationError, ValueError) as error:
            raise HTTPException(422, str(error)) from error
        except OSError as error:
            raise HTTPException(409, f"Could not save or prepare the coordinator: {error}") from error
        finally:
            self.mutating.remove(ticket.key)

    async def require_bootstrap_reply(self, view: Snapshot) -> None:
        generation = view.binding.current
        sid = generation.session_id
        if self.bootstrapped.get(sid) == generation.bootstrap_since:
            return
        boundary = self.server._parse_since(generation.bootstrap_since)
        completed_at = view.session.last_completed_at
        finished = boundary is not None and completed_at is not None and completed_at >= boundary[0].timestamp()
        if not finished:
            replies = await asyncio.to_thread(self.server._recent_assistant_turns, generation.route.provider,
                                              view.session.record.cwd, generation.agent_session_id, 1, True, boundary)
            finished = bool(replies)
        if not finished or self.server.manager._processing_state(view.session):
            raise HTTPException(425, "Waiting for the coordinator's bootstrap turn to finish")
        if len(self.bootstrapped) >= 1024:
            self.bootstrapped.clear()
        self.bootstrapped[sid] = generation.bootstrap_since

    def legacy_target(self, project: str, prompt: LegacyPrompt) -> tuple[Ticket, HistoryEntry]:
        ticket = Ticket.resolve(self.server, project, prompt.id)
        if not ticket.coordinator:
            raise HTTPException(403, "Managed runs are read-only here")
        entry = self.lookup.coordinator(ticket).legacy_history
        if entry is None or not entry.pollable or not hmac.compare_digest(self.entry_key(ticket, entry), prompt.key):
            raise HTTPException(409, "The task no longer has this open standalone coordinator")
        return ticket, entry

    async def legacy_prompt(self, project: str, prompt: LegacyPrompt) -> Record:
        if not prompt.text.strip():
            raise HTTPException(422, "Prompt text cannot be empty")
        ticket, entry = self.legacy_target(project, prompt)
        if ticket.key in self.mutating:
            raise HTTPException(409, "A coordinator action or send is already in progress")
        self.mutating.add(ticket.key)
        try:
            async with self.bridge.connect() as client:
                online = await self.bridge.runtime(client, ticket, entry)
                ticket, entry = self.legacy_target(project, prompt)
                if online is None:
                    raise HTTPException(409, "The standalone coordinator could not be verified live; no prompt was sent")
                if prompt.queued and online.busy:
                    raise HTTPException(425, "The verified standalone coordinator is busy; no prompt was sent")
                return await self.bridge.send(client, ticket, entry, prompt.text)
        finally:
            self.mutating.remove(ticket.key)

    async def prompt(self, project: str, prompt: Prompt) -> Record:
        ticket = Ticket.resolve(self.server, project, prompt.id)
        if not ticket.coordinator:
            return await self.worker_prompt(ticket, prompt)
        if ticket.key in self.mutating:
            raise HTTPException(409, "A coordinator action or send is already in progress")
        self.mutating.add(ticket.key)
        try:
            view = self.lookup.coordinator(ticket)
            if view.state != "running" or view.session.record.session_id != prompt.session_id:
                raise HTTPException(409, "This task does not own that running coordinator")
            await self.require_bootstrap_reply(view)
            latest = self.lookup.coordinator(Ticket.resolve(self.server, project, prompt.id))
            if latest.state != "running" or latest.session is not view.session or latest.binding != view.binding:
                raise HTTPException(409, "The coordinator changed while preparing to send")
            if prompt.after_bootstrap and self.server.manager._processing_state(view.session):
                raise HTTPException(425, "The coordinator is still finishing its current turn")
            return await self.server._submit_prompt(prompt.session_id, SubmitPromptRequest(text=prompt.text))
        finally:
            self.mutating.remove(ticket.key)

    async def worker_prompt(self, ticket: Ticket, prompt: Prompt) -> Record:
        if Resumes.session(ticket) != prompt.session_id:
            raise HTTPException(403, "Managed runs are read-only here")
        if ticket.key in self.mutating:
            raise HTTPException(409, "A resume or send is already in progress")
        self.mutating.add(ticket.key)
        try:
            view = self.lookup.worker(ticket)
            if view.state != "running" or view.session.record.session_id != prompt.session_id:
                raise HTTPException(409, "This task does not own that running conversation")
            if prompt.after_bootstrap and self.server.manager._processing_state(view.session):
                raise HTTPException(425, "The agent is still finishing its current turn")
            return await self.server._submit_prompt(prompt.session_id, SubmitPromptRequest(text=prompt.text))
        finally:
            self.mutating.remove(ticket.key)


class StandaloneLifecycle:
    """Use only task-owned generations and the fixed receiver. Its GETs and mutations cannot be atomic."""

    def __init__(self, routes: SessionRoutes, ticket: Ticket, change: Transition) -> None:
        self.routes: SessionRoutes = routes
        self.ticket: Ticket = ticket
        self.change: Transition = change
        self.legacy: LegacyCoordinator = routes.lookup.legacy
        self.bridge: StandaloneBridge = routes.bridge

    def current(self) -> tuple[HistoryEntry, Record, Record, LegacyLineage | None]:
        ticket = Ticket.resolve(self.routes.server, self.ticket.project, self.ticket.id)
        ticket.eligible()
        view = self.routes.lookup.coordinator(ticket)
        if not view.legacy_history:
            raise HTTPException(409, "No verified standalone coordinator is assigned")
        marker = self.legacy.marker(ticket)
        lineage = self.legacy.lineage(ticket, marker)
        entry, row = self.legacy.record(ticket, view.legacy_history.identity)
        token = self.routes.lifecycle_token(ticket, entry, row, view.retirement_pending)
        if (view.legacy_history != entry or marker["session_id"] != entry.identity or not self.change.lifecycle_token
                or not hmac.compare_digest(token, self.change.lifecycle_token)):
            raise HTTPException(409, "The standalone capability changed; refresh this task")
        return entry, row, marker, lineage

    async def idle(self, client: httpx.AsyncClient, entry: HistoryEntry, row: Record | None = None) -> StandaloneRuntime:
        online = await self.bridge.checked(client, self.ticket, entry)
        if not online or online.busy or online.dormant or (row and online.record.get("command") != row.get("command")):
            raise HTTPException(409, "The standalone terminal is unverified, dormant, busy or needs attention")
        return online

    async def run(self) -> None:
        change = self.change
        if (change.expected_session_id is not None or (change.first_message and change.action != "renew")
                or bool(change.model) != bool(change.effort)
                or (change.disable_effects and change.action != "restart")
                or (change.retry_retirement and (change.action != "renew" or change.model))):
            raise HTTPException(422, "Use only the task capability and supported lifecycle settings")
        entry, row, marker, lineage = self.current()
        if change.disable_effects and not agent_cli(entry.provider).disable_effect_arguments():
            raise HTTPException(422, "This provider does not expose a supported effects setting")
        attempt = LaunchAttempt.legacy_path(self.ticket)
        if os.path.lexists(attempt):
            raise HTTPException(409, "An earlier standalone lifecycle action is unresolved")
        async with self.bridge.connect() as client:
            if change.retry_retirement:
                if not lineage or not lineage.retirement:
                    raise HTTPException(409, "There is no previous standalone generation to retire")
                await self.idle(client, entry, row)
                if self.current() != (entry, row, marker, lineage):
                    raise HTTPException(409, "The current standalone binding changed")
                await self.retire(client, marker, lineage)
                return
            if lineage and lineage.retirement:
                raise HTTPException(409, "Retire the previous standalone generation first")
            settings = CoordinatorSettings.read(self.ticket, entry, row)
            route = await self.selection(client, entry, settings)
            await self.idle(client, entry, row)
            if self.current() != (entry, row, marker, lineage):
                raise HTTPException(409, "The standalone coordinator changed during preparation")
            if change.action == "restart":
                if not entry.pollable and (route or change.disable_effects):
                    raise HTTPException(422, "The receiver can reopen a closed conversation only with its saved settings")
                await self.restart(client, entry, settings, route)
            else:
                await self.renew(client, entry, row, marker, lineage, settings, route)

    async def selection(self, client: httpx.AsyncClient, entry: HistoryEntry, settings: CoordinatorSettings) -> Route | None:
        change = self.change
        if not change.model and change.action == "restart":
            return None
        if change.model:
            provider, _, name = change.model.partition(":")
            if provider != entry.provider:
                raise HTTPException(422, "Lifecycle actions must keep the assigned provider")
            effort = change.effort
        else:
            name, effort = settings.model, settings.effort
        if not name or not effort:
            raise HTTPException(409, "The selected model or effort could not be verified")
        try:
            async with asyncio.timeout(self.bridge.GET_LIMIT):
                models = _rows(await self.bridge.request(client, "GET", f"/api/agents/{entry.provider}/models"), codex_cache=False)
        except (httpx.HTTPError, OSError, ValueError, RuntimeError, TimeoutError) as error:
            raise HTTPException(409, "The standalone provider catalog could not be verified") from error
        if not models or effort not in models.get(name, []):
            raise HTTPException(422, "The standalone provider does not list that model and effort")
        workspace = self.ticket.workspace
        local = workspace.task_scope(self.ticket.folder) if workspace.record(self.ticket.folder) or (self.ticket.folder / CONFIG).is_file() else Scope()
        scope = local.model_copy(update={"kind": "task", "model": f"{entry.provider}:{name}", "effort": effort})
        return workspace.validate_choice(self.ticket.folder, scope, {f"{entry.provider}:{name}": [effort]}).route

    async def restart(self, client: httpx.AsyncClient, entry: HistoryEntry,
                      settings: CoordinatorSettings, route: Route | None) -> None:
        ticket = self.ticket
        LaunchAttempt.legacy_claim(ticket, entry, "restart")
        path = self.bridge.session_path(entry) + "/restart" if entry.pollable else f"/api/closed/{entry.identity}/reopen"
        body = settings.restart(route, self.change.disable_effects).model_dump() if entry.pollable else None
        result = await self.bridge.mutate(client, "POST", path, body)
        if not self.bridge.matches(result, ticket.project, entry):
            raise HTTPException(409, "The receiver did not confirm the original provider conversation")
        resolved = self.legacy.owned(ticket, LegacyFingerprint.capture(entry))
        online = await self.idle(client, resolved)
        if (not resolved.pollable or not online.running or Bindings.read(ticket)
                or self.legacy.marker_id(ticket.folder / self.legacy.MARKER) != entry.identity
                or self.legacy.owned(ticket, LegacyFingerprint.capture(entry)) != resolved):
            raise HTTPException(409, "Same-conversation recovery could not be confirmed")
        expected = replace(settings, model=route.name if route else settings.model,
                           effort=route.effort if route else settings.effort,
                           effects_disabled=settings.effects_disabled or self.change.disable_effects)
        if CoordinatorSettings.read(ticket, resolved, online.record) != expected:
            raise HTTPException(409, "The receiver did not confirm the requested same-conversation settings")
        LaunchAttempt.legacy_path(ticket).unlink()

    async def renew(self, client: httpx.AsyncClient, entry: HistoryEntry, row: Record, marker: Record,
                    lineage: LegacyLineage | None, settings: CoordinatorSettings, route: Route) -> None:
        ticket = self.ticket
        bootstrap = self.change.first_message
        existing = self.legacy.rows("sessions.json") + self.legacy.rows("closed_sessions.json")
        LaunchAttempt.legacy_claim(ticket, entry, "renew")
        request = settings.creation(ticket, route, entry.title)
        proxy = await Coordinator.external(ticket.workspace, ticket.folder, route.provider, self.routes.relays, settings.permission)
        request.additional_args = shlex.join([*shlex.split(request.additional_args), *proxy])
        created = await self.bridge.mutate(client, "POST", "/api/sessions", request.model_dump(exclude_defaults=True))
        staged = self.staged(entry, created, existing)
        if not staged:
            raise HTTPException(409, "The staged standalone terminal was not uniquely confirmed")
        try:
            runtime = await self.bridge.checked(client, ticket, staged, initializing=not staged.agent_session_id)
            if not runtime or not runtime.running or runtime.dormant or runtime.busy:
                raise HTTPException(409, "The staged standalone terminal is not verified ready for bootstrap")
            runtime_thread = runtime.record.get("agent_session_id")
            if runtime_thread and (not isinstance(runtime_thread, str) or not UUID_RE.fullmatch(runtime_thread)
                                   or any(r.get("agent_session_id") == runtime_thread for r in existing)):
                raise HTTPException(409, "The staged standalone provider identity is not fresh")
            expected = replace(settings, model=route.name, effort=route.effort)
            configured = replace(staged, agent_session_id=str(runtime_thread or ""))
            if CoordinatorSettings.read(ticket, configured, runtime.record) != expected:
                raise HTTPException(409, "The receiver did not stage the requested settings")
            await self.idle(client, entry, row)
            if self.current() != (entry, row, marker, lineage) or not self.staged(entry, runtime.record, existing):
                raise HTTPException(409, "The original standalone binding changed during renewal")
            response = await self.bridge.mutate(client, "POST", f"/api/sessions/{staged.identity}/prompt",
                                                {"text": bootstrap, "bracketed": True})
            if (not isinstance(response, dict) or response.get("prompt_submitted") is not True
                    or response.get("delivery") != "confirmed" or response.get("queued") is not False):
                raise HTTPException(409, "The staged standalone bootstrap was not confirmed")
            fresh, fresh_row = self.legacy.record(ticket, staged.identity)
            if (fresh.native_stamp != staged.native_stamp or fresh.provider != entry.provider or not fresh.pollable
                    or any((record.get("agent_kind"), record.get("agent_session_id")) == (fresh.provider, fresh.agent_session_id)
                           for record in existing)
                    or not self.bridge.matches(response.get("session"), ticket.project, fresh)):
                raise HTTPException(409, "The replacement provider conversation is not fresh and verified")
            if CoordinatorSettings.read(ticket, fresh, fresh_row) != expected:
                raise HTTPException(409, "The replacement did not preserve the requested launch settings")
            runtime = await self.bridge.checked(client, ticket, fresh)
            if not runtime or not runtime.running or runtime.dormant:
                raise HTTPException(409, "The replacement standalone terminal is not verified running")
            await self.idle(client, entry, row)
            if self.current() != (entry, row, marker, lineage) or self.legacy.owned(ticket, LegacyFingerprint.capture(fresh)) != fresh:
                raise HTTPException(409, "Ownership changed before publishing the new coordinator")
            retired = [*(lineage.retired if lineage else ()), LegacyFingerprint.capture(entry)]
            new = LegacyLineage(root=ticket.key[0], project=ticket.project, task=ticket.id,
                                current=LegacyFingerprint.capture(fresh), retired=retired,
                                retirement=entry.identity if entry.pollable else None)
            current_marker = self.publish(marker, new)
        except (HTTPException, OSError, ValueError, RuntimeError) as error:
            await self.cleanup(client, staged)
            raise error
        LaunchAttempt.legacy_path(ticket).unlink()
        if new.retirement:
            try:
                await self.retire(client, current_marker, new)
            except (HTTPException, OSError, ValueError):
                logging.warning("Standalone coordinator published; previous generation still needs retirement")

    def staged(self, original: HistoryEntry, created: object, existing: list[Record]) -> HistoryEntry | None:
        if not isinstance(created, dict) or not (sid := WorkerReceipt.identifier(created.get("session_id"))):
            return None
        if any(row.get("session_id") == sid for row in existing):
            return None
        stamp = created.get("created_at_est")
        thread = created.get("agent_session_id")
        if not isinstance(stamp, str) or (thread is not None and (not isinstance(thread, str) or not UUID_RE.fullmatch(thread))):
            return None
        if datetime.fromisoformat(stamp).tzinfo is not None or thread == original.agent_session_id:
            return None
        staged = replace(original, identity=sid, native_stamp=stamp, agent_session_id=thread or "", pollable=True, closed_at_est=None)
        current = [row for row in self.legacy.rows("sessions.json") if row.get("session_id") == sid]
        if (len(current) != 1 or created.get("running") is not True or created.get("dormant") is not False
                or any(row.get("session_id") == sid for row in self.legacy.rows("closed_sessions.json"))
                or not self.bridge.matches(created, self.ticket.project, staged, require_thread=bool(thread))
                or not self.bridge.matches(current[0], self.ticket.project, staged, require_thread=bool(thread))):
            return None
        ReceiptOwnership(self.ticket).require_legacy_exclusive(current[0])
        return staged

    def publish(self, marker: Record, lineage: LegacyLineage) -> Record:
        evidence = {self.legacy.LINEAGE: lineage.model_dump(),
                    self.legacy.PROOF: self.legacy.sign_lineage(self.ticket, lineage, initialize=True)}
        current = {**marker, "session_id": lineage.current.session_id, **evidence}
        Bindings.atomic_write(self.legacy.lineage_path(self.ticket.key, lineage.current.session_id), json.dumps(evidence))
        if Bindings.read(self.ticket) or self.legacy.marker(self.ticket) != marker:
            raise HTTPException(409, "The standalone binding changed before publication")
        Bindings.atomic_write(self.ticket.folder / self.legacy.MARKER, json.dumps(current))
        return current

    async def cleanup(self, client: httpx.AsyncClient, staged: HistoryEntry) -> None:
        try:
            current = self.legacy.entry(self.ticket, staged.identity)
            if (current.native_stamp == staged.native_stamp and current.provider == staged.provider
                    and current.pollable and (not staged.agent_session_id or current.agent_session_id == staged.agent_session_id)):
                await self.idle(client, current)
                if (self.legacy.marker_id(self.ticket.folder / self.legacy.MARKER) != current.identity
                        and self.legacy.owned(self.ticket, LegacyFingerprint.capture(current)) == current):
                    await self.bridge.mutate(client, "DELETE", self.bridge.session_path(current))
        except (HTTPException, OSError, ValueError):
            logging.warning("Standalone staged terminal could not be safely cleaned up")

    async def retire(self, client: httpx.AsyncClient, marker: Record, lineage: LegacyLineage) -> None:
        ticket = self.ticket
        saved = next(row for row in lineage.retired if row.session_id == lineage.retirement)
        entry = self.legacy.owned(ticket, saved)
        await self.idle(client, entry)
        Ticket.resolve(self.routes.server, ticket.project, ticket.id).eligible()
        if (Bindings.read(ticket) or self.legacy.marker(ticket) != marker or self.legacy.owned(ticket, saved) != entry):
            raise HTTPException(409, "The retirement target changed")
        if entry.pollable:
            reply = await self.bridge.mutate(client, "DELETE", self.bridge.session_path(entry))
            if not isinstance(reply, dict) or reply.get("deleted") != entry.identity or reply.get("socket_removed") is not True:
                raise HTTPException(409, "The previous standalone terminal was not confirmed closed")
            closed = self.legacy.owned(ticket, saved)
            if closed.pollable or not await self.bridge.checked(client, ticket, closed):
                raise HTTPException(409, "The previous standalone conversation has not been verified closed")
        if self.legacy.marker(ticket) != marker or Bindings.read(ticket):
            raise HTTPException(409, "The current standalone binding changed during retirement")
        self.publish(marker, lineage.model_copy(update={"retirement": None}))


def resolve_session(server: TermdeckServer, project: str, task_id: str) -> str | None:
    """Resolve this task's exact running native ID without launching or adopting a terminal."""
    ticket = Ticket.resolve(server, project, task_id)
    view = SessionLookup(server).resolve(ticket)
    return view.session.record.session_id if view.state == "running" and view.session else None


def install(app: FastAPI, server: TermdeckServer, *, standalone_data_dir: Path | None = None,
            standalone_transport: httpx.AsyncBaseTransport | None = None) -> None:
    if not server.desktop_mode:
        return
    from agentoon.desktop.conversation import ConversationView
    from agentoon.desktop.requests import RequestRoutes

    routes = SessionRoutes(server, standalone_data_dir, standalone_transport)
    app.state.agentoon_conversation = ConversationView(routes)
    app.add_api_route("/api/at/conversation", app.state.agentoon_conversation.get, methods=["GET"])
    app.state.agentoon_requests = RequestRoutes(routes)
    app.add_api_route("/api/at/requests", app.state.agentoon_requests.post, methods=["POST"])
    app.state.agentoon_relays = routes.relays
    app.add_api_route("/api/at/sessions", routes.get, methods=["GET"])
    app.add_api_route("/api/at/sessions", routes.post, methods=["POST"])
    app.add_api_route("/api/at/sessions/history", routes.history, methods=["GET"])
    app.add_api_route("/api/at/sessions/prompt", routes.prompt, methods=["POST"])
    app.add_api_route("/api/at/sessions/legacy-prompt", routes.legacy_prompt, methods=["POST"])
