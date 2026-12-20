from __future__ import annotations

import asyncio
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import stat
import time
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import cached_property
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal

import httpx
import psutil
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ConfigDict, Field, ValidationError

from agentoon.board import Board, BoardAction
from agentoon.config import CONFIG, RequestPermission, Schema, Text
from agentoon.planner.board import BoardItem
from agentoon.planner_tasks import PlannerTasks
from agentoon.project_map import ProjectMap
from agentoon.request_tree import RequestTree
from agentoon.task_description import COMPLETION_NOTE_LIMIT, DESCRIPTION, TICKET, CalendarDate, Size, TaskDescription, Title
from agentoon.workspace import GOAL, REQUEST_TICKET, SESSION, Workspace

if TYPE_CHECKING:
    from agentoon.desktop.sessions import (Binding, Generation, HistoryEntry, ReceiptOwnership, Record, SessionLookup,
                                           SessionRoutes, StandaloneBridge, StandaloneRuntime, Thread, Ticket, WorkerReceipt)
    from termdeck.server import TermdeckServer
    from termdeck.session_manager import ManagedSession


class TicketCreate(Schema):
    permission: RequestPermission | None = None
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=False)
    description: Title
    goal: Text
    parent: Text | None = None
    owner: Text = "."
    priority: int = Field(default=3, ge=1, le=5)
    priority_level: int | None = Field(default=None, ge=1, le=5)
    impact: int = Field(default=3, ge=1, le=5)
    size: Size = "M"
    points: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    eta_date: CalendarDate | None = None
    status: Literal["active", "backlog"] = "backlog"

    def fields(self) -> dict[str, Any]:
        if not self.description.isprintable() or not self.goal.strip():
            raise ValueError("Expected a one-line title and nonempty goal")
        fields = self.model_dump(exclude={"priority_level"}, exclude_none=True)
        if self.priority_level is not None:
            if "priority" in self.model_fields_set:
                raise ValueError("Specify priority only once")
            fields["priority"] = self.priority_level
        return fields


class TicketOrder(Schema):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=False)
    order: Annotated[list[Text], Field(max_length=10000)]


class MarkdownTicketBoard(Board):
    """Keep significant Markdown whitespace when BoardAction normalizes text fields."""

    def __init__(self, workspace: Workspace, markdown: str) -> None:
        super().__init__(workspace, workspace.termdeck_port)
        self.markdown: str = markdown

    def create(self, action: BoardAction) -> Path:
        return super().create(action.model_copy(update={"goal": self.markdown}))


class DesktopWorkspace(Workspace):
    """Cache task locations only for the lifetime of one board snapshot."""

    def __init__(self, root: Path, *, termdeck_port: int) -> None:
        super().__init__(root, termdeck_port=termdeck_port)
        self.bases: dict[Path, Path | None] = {}
        self.tasks: dict[str, Path] = {}

    def task_base(self, folder: Path) -> Path | None:
        if folder not in self.bases:
            self.bases[folder] = super().task_base(folder)
        return self.bases[folder]

    def task(self, name: str) -> Path:
        if name not in self.tasks:
            self.tasks[name] = super().task(name)
        return self.tasks[name]

    def read(self, path: Path) -> str:
        if path.name == ".coordinator.json":
            return '{"session_id": null}'
        return super().read(path)


class DesktopTasks(PlannerTasks):
    """Use the same local receipt snapshot for Planner state and display identity."""

    def __init__(self, workspace: Workspace, project: str, sessions: ModuleType) -> None:
        super().__init__(DesktopWorkspace(workspace.root, termdeck_port=workspace.termdeck_port))
        self.slug: str = project
        self.sessions: ModuleType = sessions
        self.tickets: dict[str, Ticket] = {}
        self.receipts: dict[Path, list[WorkerReceipt]] = {}

    def ticket(self, folder: Path) -> Ticket:
        ws = self.project
        name = ws.task_name(folder)
        if ws.task(name) != folder:
            raise ValueError("Noncanonical task")
        kind, planned = Board.task_kind(ws, folder)
        role, packages = ws.task_ownership(folder)
        if not planned and role != kind:
            raise ValueError("Ambiguous task role")
        coordinator = kind == "task" or ws.is_request(folder)
        cwds = (ws.root,)
        if not coordinator:
            owner = ws.source_root(packages[0]) if packages else ws.task_owner(folder)
            cwds = tuple(dict.fromkeys((owner, ws.root)))
        return self.sessions.Ticket(ws, self.slug, name, folder, kind, coordinator, planned, cwds)

    def agent_receipts(self, folder: Path) -> tuple[tuple[str, str, str] | None, str | None]:
        if self.receipt_cache is not None and folder in self.receipt_cache:
            return self.receipt_cache[folder]
        try:
            ticket = self.ticket(folder)
            receipts = list(self.sessions.ReceiptOwnership(ticket).receipts(folder))
        except (OSError, ValueError):
            return super().agent_receipts(folder)
        self.tickets[ticket.id] = ticket
        self.receipts[folder] = receipts
        latest: dict[bool, WorkerReceipt] = {}
        for receipt in receipts:
            prior = latest.get(receipt.pending)
            if not prior or (receipt.modified_ns, str(receipt.path)) > (prior.modified_ns, str(prior.path)):
                latest[receipt.pending] = receipt
        saved = latest[False].thread if False in latest else None
        pending = latest[True].native_id if True in latest else None
        result = (("history", *saved) if saved else None, pending)
        if self.receipt_cache is not None:
            self.receipt_cache[folder] = result
        return result


class TicketIdentities:
    """Snapshot-local display evidence, never a routing or authorization decision."""

    def __init__(self, tasks: DesktopTasks, server: TermdeckServer) -> None:
        self.tasks: DesktopTasks = tasks
        self.sessions: ModuleType = tasks.sessions
        self.server: TermdeckServer = server
        self.claims: dict[str | Thread, set[Path]] = defaultdict(set)
        self.records: dict[str | Thread, list[Record]] = defaultdict(list)
        self.standalone: dict[str, Record] = {}
        self.invalid_ids: set[str] = set()
        self.markers: dict[str, str | None] = {}
        self.bindings: dict[Path, Binding | None] = {}
        self.saved_threads: dict[Path, tuple[Thread, str | None]] = {}
        self.conversation_providers: dict[str, set[str]] = defaultdict(set)

    def claim(self, source: Path, *keys: str | Thread | None) -> None:
        for key in keys:
            if key:
                self.claims[key].add(source)
                if isinstance(key, tuple):
                    self.conversation_providers[key[1]].add(key[0])

    def collect_history(self, ticket: Ticket, source: Path) -> None:
        for name, field in ((SESSION, "session_id"), (".chat-history.json", "session")):
            path = ticket.folder / name
            try:
                if not path.is_file():
                    continue
                data = self.sessions.LegacyCoordinator.read_json(path)
            except (OSError, ValueError, RecursionError):
                continue
            if not isinstance(data, dict):
                continue
            route = data.get("route")
            provider = route.get("provider") if isinstance(route, dict) else data.get("provider")
            thread = self.sessions.WorkerReceipt.conversation(provider, data.get(field))
            self.claim(source, thread)
            if not ticket.coordinator and name == SESSION and thread and isinstance(route, dict):
                package = data.get("package")
                if "package" not in data or (isinstance(package, str) and package):
                    self.saved_threads[ticket.folder] = (thread, package)

    def collect_claims(self) -> None:
        from termdeck.config import TermdeckConfig

        bindings = self.sessions.Bindings
        directory = TermdeckConfig.DATA_DIR / bindings.DIRECTORY
        for path in directory.glob("*.json"):
            try:
                binding = bindings.load(path)
            except HTTPException as error:
                if error.status_code != 409:
                    raise
                binding = None
            self.bindings[path] = binding
            if binding:
                for generation in (binding.current, *binding.retired):
                    self.claim(path, generation.session_id, (generation.route.provider, generation.agent_session_id))
        legacy = self.sessions.LegacyCoordinator
        for ticket in self.tasks.tickets.values():
            marker = ticket.folder / legacy.MARKER
            if marker.exists() or marker.is_symlink():
                sid = legacy.marker_id(marker)
                self.markers[ticket.id] = sid
                self.claim(marker, sid)
            for receipt in self.tasks.receipts[ticket.folder]:
                self.claim(ticket.folder, receipt.native_id, receipt.thread, receipt.fingerprint_thread)
            source = ticket.folder
            if ticket.coordinator:
                path = bindings.path(ticket)
                if path in self.bindings:
                    source = path
                elif ticket.id in self.markers:
                    source = marker
            self.collect_history(ticket, source)

    def index(self, row: Record) -> None:
        if sid := self.sessions.WorkerReceipt.identifier(row.get("session_id")):
            self.records[sid].append(row)
        if thread := self.thread(row):
            self.records[thread].append(row)
            self.conversation_providers[thread[1]].add(thread[0])
        elif identity := self.sessions.WorkerReceipt.identifier(row.get("agent_session_id")):
            self.conversation_providers[identity].add("")

    def thread(self, row: Record) -> Thread | None:
        return self.sessions.WorkerReceipt.conversation(row.get("agent_kind"), row.get("agent_session_id"))

    def desktop_records(self) -> None:
        from termdeck.session_manager import TerminalSessionManager

        manager = self.server.manager
        for sid, session in manager._sessions.copy().items():
            row = session.record.to_dict()
            self.index(row)
            if row["session_id"] != sid:
                self.invalid_ids.update((sid, row["session_id"]))
        store = getattr(manager, "_closed_store", None)
        if store is None and isinstance(manager, TerminalSessionManager):
            return
        path = getattr(store, "_closed_file", None)
        if isinstance(path, Path) and (path.resolve() != path or (path.exists() and path.stat().st_nlink != 1)):
            raise ValueError("Linked closed session store")
        rows = manager.list_closed_sessions(None)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid closed session store")
        for row in rows:
            self.index(row)

    def standalone_records(self) -> None:
        candidate = next((self.tasks.tickets[name] for name, sid in self.markers.items()
                          if sid and self.tasks.tickets[name].coordinator
                          and self.sessions.Bindings.path(self.tasks.tickets[name]) not in self.bindings), None)
        if not candidate:
            return
        legacy = self.sessions.LegacyCoordinator(self.server)
        try:
            legacy.verify_root(candidate)
            standalone = legacy.rows("sessions.json") + legacy.rows("closed_sessions.json")
        except (OSError, ValueError, RecursionError):
            return
        for row in standalone:
            row.setdefault("worktree_id", "root")
            self.index(row)
            if sid := self.sessions.WorkerReceipt.identifier(row.get("session_id")):
                self.standalone[sid] = row

    def native(self, ticket: Ticket, source: Path, sid: str | None, thread: Thread | None,
               generation: Generation | None = None) -> Record | None:
        row: Record | None = None
        for key in (sid, thread):
            if key and self.records[key]:
                row = self.records[key][0]
                break
        actual = self.thread(row) if row else None
        for key in (sid, thread, actual, row["session_id"] if row else None):
            if not key:
                continue
            if key in self.invalid_ids or (self.claims[key] and self.claims[key] != {source}):
                raise ValueError("Conflicting ownership")
            matches = self.records[key]
            if row and (len(matches) != 1 or matches[0] is not row):
                raise ValueError("Ambiguous native identity")
        if row:
            native_id = row["session_id"]
            if (not self.sessions.SessionLookup.valid_id(native_id)
                    or any(row.get(key) for key in self.sessions.LegacyCoordinator.WORKTREE_FIELDS)
                    or (source != ticket.folder and
                        (native_id in self.standalone) != (source.name == self.sessions.LegacyCoordinator.MARKER))):
                raise ValueError("Unverified session source")
            self.sessions.SessionLookup.validate(ticket, row, sid or native_id, generation)
        return row

    def saved_worker(self, ticket: Ticket, item: BoardItem) -> Thread | None:
        saved = self.saved_threads.get(ticket.folder)
        if not saved:
            return None
        thread, package = saved
        packages = item.extra.get("packages")
        owner = packages[0] if packages else item.extra.get("owner")
        if package is not None and package != owner:
            raise ValueError("Wrong saved worker package")
        if self.conversation_providers[thread[1]] != {thread[0]}:
            raise ValueError("Conflicting saved conversation providers")
        if self.claims[thread] != {ticket.folder}:
            raise ValueError("Conflicting saved worker ownership")
        for row in self.records[thread]:
            sid = self.sessions.WorkerReceipt.identifier(row.get("session_id"))
            if not sid or self.saved_generation(ticket, thread, sid) is not row:
                raise ValueError("Invalid saved worker generation")
            if any(row.get(key) for key in self.sessions.LegacyCoordinator.WORKTREE_FIELDS):
                raise ValueError("Unverified saved worker source")
            self.sessions.SessionLookup.validate(ticket, row, sid)
        return thread

    def saved_generation(self, ticket: Ticket, thread: Thread, sid: str | None) -> Record | None:
        if not sid:
            return None
        if sid in self.invalid_ids or (self.claims[sid] and self.claims[sid] != {ticket.folder}):
            raise ValueError("Conflicting worker generation ownership")
        matches = self.records[sid]
        if not matches:
            return None
        if len(matches) != 1 or self.thread(matches[0]) != thread:
            raise ValueError("Ambiguous or mismatched worker generation")
        return matches[0]

    def check_saved_evidence(self, ticket: Ticket, saved: Thread, receipt: WorkerReceipt, row: Record | None) -> None:
        if ("route" in receipt.data and receipt.provider != saved[0]
                or "agent_session_id" in receipt.data and receipt.data["agent_session_id"] != saved[1]
                or row and (row["agent_kind"] != saved[0] or self.thread(row) not in (None, saved))):
            raise ValueError("Conflicting saved worker identity")
        key = self.sessions.QuestionTerminal.receipt_key
        if key in receipt.data:
            fingerprint = self.sessions.QuestionTerminal.model_validate(receipt.data[key])
            if fingerprint.project != ticket.project or receipt.fingerprint_thread != saved:
                raise ValueError("Wrong saved worker fingerprint")
            if row and fingerprint != self.sessions.QuestionTerminal.from_native(row, Path(str(row["cwd"]))):
                raise ValueError("Mismatched worker generation")

    def worker(self, ticket: Ticket, item: BoardItem) -> str | None:
        saved = self.saved_worker(ticket, item)
        providers: set[str] = {saved[0]} if saved else set()
        verified = bool(saved)
        for receipt in self.tasks.receipts[ticket.folder]:
            if receipt.path.stat().st_nlink != 1 or receipt.path.resolve() != receipt.path:
                raise ValueError("Linked receipt")
            if "session_id" in receipt.data and not receipt.native_id:
                raise ValueError("Invalid native ID")
            if saved:
                row = self.saved_generation(ticket, saved, receipt.native_id)
                self.check_saved_evidence(ticket, saved, receipt, row)
                continue
            row = self.native(ticket, ticket.folder, receipt.native_id, receipt.thread or receipt.fingerprint_thread)
            receipt.verify(ticket, row)
            if receipt.pending:
                if row and "agent_session_id" in receipt.data and receipt.data["agent_session_id"] != row["agent_session_id"]:
                    raise ValueError("Mismatched worker conversation")
                if receipt.native_id == item.extra.get("agent_terminal") and row:
                    providers.add(row["agent_kind"])
                    if not ticket.coordinator and receipt.native_id not in self.standalone:
                        verified = True
            elif receipt.thread:
                providers.add(receipt.thread[0])
                verified = True
        return providers.pop() if verified and len(providers) == 1 else None

    def provider(self, ticket: Ticket, item: BoardItem, current: Generation | None) -> str | None:
        if not ticket.coordinator:
            return self.worker(ticket, item)
        path = self.sessions.Bindings.path(ticket)
        if path in self.bindings:
            if not current:
                return None
            provider = current.route.provider
            self.native(ticket, path, current.session_id, (provider, current.agent_session_id), current)
            return provider
        if ticket.id not in self.markers:
            return self.worker(ticket, item)
        sid = self.markers[ticket.id]
        if not sid or sid not in self.standalone:
            return None
        row = self.native(ticket, ticket.folder / self.sessions.LegacyCoordinator.MARKER, sid, None)
        if row and isinstance(row["agent_session_id"], str) and self.sessions.UUID_RE.fullmatch(row["agent_session_id"]):
            terminal = self.sessions.QuestionTerminal.from_native(row, ticket.workspace.root)
            return terminal.provider
        return None

    def apply(self, items: list[BoardItem]) -> set[str]:
        self.collect_claims()
        evidence = bool(self.claims)
        if evidence:
            try:
                self.desktop_records()
                self.standalone_records()
            except (OSError, ValueError, RecursionError):
                evidence = False
        coordinators: set[str] = set()
        for item in items:
            item.extra.pop("coordinator", None)
            item.extra.pop("agent_kind", None)
            item.extra["interactive"] = item.extra["kind"] == "task" or any(Workspace.request_storage(path) for path in Path(item.id).parents)
            if item.extra["interactive"]:
                coordinators.add(item.id)
            ticket = self.tasks.tickets.get(item.id)
            if not ticket:
                continue
            current = None
            if ticket.coordinator:
                binding = self.bindings.get(self.sessions.Bindings.path(ticket))
                if binding and binding.project == ticket.project and (binding.root, binding.id) == ticket.key:
                    current = binding.current
                    item.extra["coordinator"] = current.session_id
                    item.extra["agent_model"] = current.route.name
                    item.extra["agent_effort"] = current.route.effort
            if not evidence:
                continue
            try:
                kind = self.provider(ticket, item, current)
            except HTTPException as error:
                if error.status_code != 409:
                    raise
                continue
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if kind in {"codex", "claude"}:
                item.extra["agent_kind"] = kind
        return coordinators

    def owners(self) -> dict[str, str]:
        """Search display only: each native session ID or provider:conversation claimed by exactly one request."""
        root, project = str(self.tasks.project.root), self.tasks.slug
        requests: dict[Path, str] = {}
        for ticket in self.tasks.tickets.values():
            requests[ticket.folder] = requests[ticket.folder / self.sessions.LegacyCoordinator.MARKER] = ticket.id
        for path, binding in self.bindings.items():
            if binding and (binding.root, binding.project) == (root, project):
                requests[path] = binding.id
        owners: dict[str, str] = {}
        for key, sources in self.claims.items():
            ids = {requests.get(source) for source in sources}
            if len(ids) == 1 and (owner := ids.pop()):
                owners[key if isinstance(key, str) else ":".join(key)] = owner
        return owners


class DoneTicket(Schema):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=False)
    id: Annotated[str, Field(min_length=1, max_length=1024)]


class ConfirmDone(DoneTicket):
    confirmation: Annotated[str, Field(pattern=r"^[0-9]{1,16}\.[0-9a-f]{64}$")]
    completion_note: Annotated[str, Field(max_length=COMPLETION_NOTE_LIMIT)] = ""


@dataclass(frozen=True)
class OwnedAgent:
    ticket: Ticket
    sid: str
    title: str
    role: str
    fingerprint: tuple[object, ...]
    running: bool
    entry: HistoryEntry | None = None
    session: ManagedSession | None = None
    process: tuple[int, int] | None = None

    @property
    def key(self) -> tuple[bool, str]:
        return self.entry is not None, self.sid

    def label(self) -> dict[str, str]:
        return {"title": self.title, "role": self.role,
                "task": self.ticket.id, "host": "standalone" if self.entry else "desktop"}


@dataclass(frozen=True)
class DoneScope:
    ticket: Ticket
    title: str
    identity: tuple[object, ...]
    owners: frozenset[tuple[str, str]]
    agents: tuple[OwnedAgent, ...]

    def fingerprint(self) -> list[object]:
        agents = [(agent.key, agent.title, agent.role, agent.fingerprint, agent.running, agent.process)
                  for agent in self.agents]
        return [self.identity, self.title, sorted(self.owners), agents]


class LifecycleSessions:
    """Resolve ownership before considering terminal state; bare IDs never authorize stopping."""

    uncertain: ClassVar[str] = "An owned agent or launch could not be verified. Inspect the original ticket and terminal, then preview again."
    busy: ClassVar[str] = "A related launch, send or state update is in progress. Wait, then preview again."

    def __init__(self, routes: LifecycleRoutes, lookup: SessionLookup) -> None:
        self.routes: LifecycleRoutes = routes
        self.lookup: SessionLookup = lookup
        self.sessions: ModuleType = routes.sessions
        self.closed: list[Record] | None = None
        self.claims: list[tuple[Path, bool, tuple[WorkerReceipt, ...]]] | None = None

    @cached_property
    def generations(self) -> tuple[Generation, ...]:
        return tuple(self.sessions.Bindings.generations())

    def check_other_claims(self, ownership: ReceiptOwnership, sid: str, thread: Thread) -> None:
        marker = self.lookup.legacy.MARKER
        if self.claims is None:
            claims = []
            for folder, files in ownership.all_tickets():
                receipts = ()
                if (folder / ".turns").is_dir() or set(self.sessions.WorkerReceipt.NAMES).intersection(files):
                    receipts = tuple(ownership.receipts(folder))
                if marker in files or receipts:
                    claims.append((folder, marker in files, receipts))
            self.claims = claims
        for folder, legacy, receipts in self.claims:
            if folder == ownership.ticket.folder:
                continue
            if legacy and self.lookup.legacy.claims(folder / marker, sid, thread):
                raise HTTPException(409, self.uncertain)
            if any(r.native_id == sid or thread in (r.thread, r.fingerprint_thread) for r in receipts):
                raise HTTPException(409, self.uncertain)

    def native_row(self, ticket: Ticket, sid: str, generation: Generation | None = None) -> tuple[ManagedSession | None, Record | None]:
        if self.closed is None:
            self.closed = self.lookup.closed()
        return self.lookup.native_row(ticket, sid, self.closed, generation)

    def standalone(self, ticket: Ticket, binding: Binding | None) -> OwnedAgent | None:
        legacy = self.lookup.legacy
        if os.path.lexists(self.sessions.LaunchAttempt.legacy_path(ticket)):
            raise HTTPException(409, self.uncertain)
        if not os.path.lexists(ticket.folder / legacy.MARKER):
            return None
        if binding is not None or not ticket.coordinator:
            raise HTTPException(409, self.uncertain)
        marker = legacy.marker(ticket)
        lineage = legacy.lineage(ticket, marker)
        if lineage and lineage.retirement:
            raise HTTPException(409, self.uncertain)
        entry, record = legacy.record(ticket, marker["session_id"])
        if lineage and lineage.current != self.sessions.LegacyFingerprint.capture(entry):
            raise HTTPException(409, self.uncertain)
        fingerprint = (ticket.id, "standalone", entry.provider, entry.agent_session_id, entry.native_stamp,
                       entry.cwd, record.get("command"), json.dumps(marker, sort_keys=True))
        title = ticket.workspace.description(ticket.folder) or ticket.folder.name
        return OwnedAgent(ticket, entry.identity, title, "coordinator", fingerprint, False, entry=entry)

    def coordinator(self, ticket: Ticket) -> OwnedAgent | None:
        binding = self.sessions.Bindings.read(ticket)
        if self.sessions.LaunchAttempt.blocks(ticket, binding):
            raise HTTPException(409, self.uncertain)
        if standalone := self.standalone(ticket, binding):
            return standalone
        if not binding:
            if ticket.coordinator and any(self.lookup.legacy.history_claims(ticket.folder)):
                raise HTTPException(409, self.uncertain)
            return None
        if not ticket.coordinator:
            raise HTTPException(409, self.uncertain)
        view = self.lookup.coordinator(ticket)
        if view.binding != binding or view.uncertain_attempt or view.retirement_pending:
            raise HTTPException(409, self.uncertain)
        generation = binding.current
        sid = generation.session_id
        thread = generation.route.provider, generation.agent_session_id
        owners = sum(other.session_id == sid or (other.route.provider, other.agent_session_id) == thread
                     for other in self.generations)
        session, native = self.native_row(ticket, sid, generation)
        if owners != 1 or not native or session is not view.session:
            raise HTTPException(409, self.uncertain)
        ownership = self.sessions.ReceiptOwnership(ticket)
        self.check_other_claims(ownership, sid, thread)
        return self.local(ticket, native, session, binding.model_dump_json(), role="coordinator")

    def worker_receipts(self, ticket: Ticket) -> list[WorkerReceipt]:
        ownership = self.sessions.ReceiptOwnership(ticket)
        turns = ticket.folder / ".turns"
        if turns.is_symlink() or (turns.is_dir() and any(path.is_symlink() for path in turns.iterdir())):
            raise HTTPException(409, self.uncertain)
        receipts = list(ownership.receipts(ticket.folder))
        known = {receipt.path for receipt in receipts}
        for directory in ownership.directories(ticket.folder):
            for name in self.sessions.WorkerReceipt.NAMES:
                path = directory / name
                if not os.path.lexists(path):
                    continue
                if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
                    raise HTTPException(409, self.uncertain)
                if name == self.sessions.WorkerReceipt.PENDING and directory != ticket.folder:
                    result = directory / "result.json"
                    if result.is_file() and not result.is_symlink():
                        continue
                if path not in known:
                    raise HTTPException(409, self.uncertain)
        return receipts

    def workers(self, ticket: Ticket, receipts: list[WorkerReceipt]) -> list[OwnedAgent]:
        agents: dict[str, OwnedAgent] = {}
        if not receipts:
            return []
        if self.closed is None:
            self.closed = self.lookup.closed()
        live = self.routes.server.manager._sessions.copy()
        rows = [*self.closed, *(session.record.to_dict() for session in live.values())]
        ownership = self.sessions.ReceiptOwnership(ticket)
        for receipt in sorted(receipts, key=lambda item: (not item.fingerprint_thread, item.pending, item.path)):
            thread = receipt.fingerprint_thread or receipt.thread
            sid = receipt.native_id
            matches = [row for row in rows if row["session_id"] == sid
                       or (thread and (row["agent_kind"], row["agent_session_id"]) == thread)]
            if len(matches) > 1 or (not matches and receipt.pending):
                raise HTTPException(409, self.uncertain)
            if not matches:
                receipt.verify(ticket, None)
                continue
            row = matches[0]
            actual = row["session_id"]
            if sid and sid != actual:
                raise HTTPException(409, self.uncertain)
            session, native = self.native_row(ticket, actual)
            receipt.verify(ticket, native)
            if thread and (row["agent_kind"], row["agent_session_id"]) != thread:
                raise HTTPException(409, self.uncertain)
            if native is None or (session is not None and not receipt.fingerprint_thread
                                  and (session.running or receipt.pending)):
                if actual in agents and not receipt.pending:
                    continue
                raise HTTPException(409, self.uncertain)
            ownership.require_exclusive((receipt,), (native,))
            self.check_other_claims(ownership, actual, (row["agent_kind"], row["agent_session_id"]))
            agent = self.local(ticket, native, session, json.dumps(receipt.data, sort_keys=True))
            prior = agents.get(actual)
            if prior is None or receipt.fingerprint_thread:
                agents[actual] = agent
        return list(agents.values())

    @classmethod
    def local(cls, ticket: Ticket, native: Record, session: ManagedSession | None, proof: str,
              *, role: str | None = None) -> OwnedAgent:
        if session and (session.prompt_going_in or session.command_interaction_lock.locked()
                        or (session.prompt_submit_lock and session.prompt_submit_lock.locked())):
            raise HTTPException(409, cls.busy)
        fingerprint = (ticket.id, "desktop", *cls.native_identity(native), proof)
        running = bool(session and session.running)
        process = (id(session), id(session.proc)) if running and session is not None else None
        title = ticket.workspace.description(ticket.folder) or ticket.folder.name
        return OwnedAgent(ticket, native["session_id"], title, role or ticket.role, fingerprint, running,
                          session=session, process=process)

    @staticmethod
    def native_identity(row: Record) -> tuple[object, ...]:
        return tuple(row[key] for key in ("project", "worktree_id", "cwd", "agent_kind", "agent_session_id",
                                          "created_at_est", "session_id", "command"))


class TicketRoutes:
    question_fields: ClassVar[frozenset[str]] = frozenset({
        "question", "options", "recommendation", "number", "blocking", "sending", "dispatched",
    })
    body_limit: ClassVar[int] = 128 * 1024
    stale_description: ClassVar[str] = "Description changed elsewhere. Copy your draft and reload before editing."

    def __init__(self, server: "TermdeckServer") -> None:
        self.server: "TermdeckServer" = server
        self.reads: dict[str, tuple[asyncio.Task[JSONResponse], asyncio.Event]] = {}
        self.lifecycle: LifecycleRoutes
        self.usage_rows: dict[str, tuple[Path, float, list[BoardItem]]] = {}

    def recent_rows(self, project: str, root: Path) -> list[BoardItem] | None:
        entry = self.usage_rows.get(project)
        if entry and entry[0] == root and time.monotonic() - entry[1] < 6:
            return entry[2]
        return None

    def workspace(self, project: str) -> Workspace:
        from agentoon.desktop import core

        try:
            return core.workspace(self.server, project)
        except HTTPException as error:
            if error.status_code == 404:
                raise HTTPException(404, "The selected project is not registered or is unavailable") from None
            if error.status_code == 409:
                raise HTTPException(409, "Check the selected project configuration (run agentoon init if missing)") from None
            raise

    @staticmethod
    def project_slug(request: Request) -> str:
        choices = request.query_params.getlist("project")
        if len(choices) != 1 or not choices[0]:
            raise HTTPException(400, "Select a registered project")
        return choices[0]

    @classmethod
    async def fields(cls, request: Request) -> dict[str, Any]:
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "Expected application/json")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > cls.body_limit:
                raise HTTPException(413, "Ticket request is too large")
            data.extend(chunk)
        try:
            fields = json.loads(data)
        except (ValueError, RecursionError):
            raise HTTPException(400, "Expected a JSON object") from None
        if not isinstance(fields, dict):
            raise HTTPException(400, "Expected a JSON object")
        return fields

    @staticmethod
    def task(workspace: Workspace, name: object) -> Path:
        if not isinstance(name, str):
            raise HTTPException(422, "Select a task by its full ID")
        try:
            folder = workspace.task(name)
            if workspace.task_name(folder) != name:
                raise ValueError("Noncanonical ID")
            sources = [workspace.checked(folder.relative_to(workspace.root) / item)
                       for item in (workspace.ticket_file(folder).name, DESCRIPTION, GOAL, CONFIG)]
        except ValueError:
            raise HTTPException(422, "Invalid task ID") from None
        if not workspace.record(folder) and not any(path.is_file() for path in sources[:3]):
            raise HTTPException(404, "Task not found")
        return folder

    @staticmethod
    def order(board: Board) -> list[str]:
        saved = board.preferences().manualOrder
        return sorted(saved, key=saved.__getitem__)

    def read(self, project: str) -> tuple[Board, list[BoardItem], list[str], list[str], set[str]]:
        workspace = self.workspace(project)
        board = Board(workspace, workspace.termdeck_port)
        if getattr(self.server, "desktop_mode", False):
            items, coordinators = self.bind_coordinators(workspace, project)
            items = self.manual_done(workspace, items)
        else:
            items, coordinators = PlannerTasks(workspace).items(), set()
        return board, items, board.domains(), self.order(board), coordinators

    @staticmethod
    def manual_done(workspace: Workspace, items: list[BoardItem]) -> list[BoardItem]:
        for index, item in enumerate(items):
            if "completion_note" in item.extra and item.status != "done":
                try:
                    plan, _ = workspace.task_description(workspace.task(item.id))
                except FileNotFoundError:
                    continue
                if plan and plan.status == "done" and plan.completion_note is not None:
                    items[index] = replace(item, status="done", extra={**item.extra, "status": "done"})
        return items

    def bind_coordinators(self, workspace: Workspace, project: str) -> tuple[list[BoardItem], set[str]]:
        plugin = "agentoon.desktop.sessions"
        try:
            sessions = import_module(plugin)
        except ModuleNotFoundError as error:
            if error.name != plugin:
                raise
            return PlannerTasks(workspace).items(), set()
        tasks = DesktopTasks(workspace, project, sessions)
        items = tasks.items()
        return items, TicketIdentities(tasks, self.server).apply(items)

    def session_owners(self, project: str) -> dict[str, str]:
        workspace = self.workspace(project)
        if not getattr(self.server, "desktop_mode", False):
            return {}
        tasks = DesktopTasks(workspace, project, import_module("agentoon.desktop.sessions"))
        tasks.items()
        identities = TicketIdentities(tasks, self.server)
        identities.collect_claims()
        return identities.owners()

    async def sessions(self, request: Request) -> JSONResponse:
        """Which request owns each session, so the request search can put transcript hits on request rows."""
        project = self.project_slug(request)
        try:
            owners = await asyncio.to_thread(self.session_owners, project)
        except (FileNotFoundError, PermissionError, ValueError):
            raise HTTPException(409, "Could not read the sessions of this project's requests") from None
        return JSONResponse({"owners": owners}, headers={"Cache-Control": "no-store"})

    @staticmethod
    def activity_items(items: list[BoardItem], coordinators: set[str]) -> list[BoardItem]:
        return [
            replace(item, extra={key: value for key, value in item.extra.items() if key != "agent_terminal"})
            if item.id in coordinators and "agent_terminal" in item.extra else item
            for item in items
        ]

    def observations(self, project: str, items: list[BoardItem]) -> dict[str, dict[str, Any]]:
        from termdeck.agents import AGENT_CLIS

        manager = self.server.manager
        states: dict[str, dict[str, Any]] = {}
        bindings = {item.extra.get("agent_terminal") or item.extra.get("coordinator") for item in items}
        for session_id in bindings:
            if not isinstance(session_id, str):
                continue
            session = manager._sessions.get(session_id)
            if (session is None or session.record.session_id != session_id
                    or session.record.project != project or session.record.worktree_id != "root"
                    or session.record.agent_kind not in AGENT_CLIS):
                continue
            states[session_id] = {
                "running": session.running, "dormant": session.dormant,
                "processing": manager._processing_state(session),
                "processing_since": session.processing_started_at,
                "needs_attention": (session.attention_required
                                    or AGENT_CLIS[session.record.agent_kind].has_pending_question(session)),
            }
        return states

    @classmethod
    def response(cls, board: Board, items: list[BoardItem], domains: list[str], order: list[str],
                 observations: dict[str, dict[str, Any]], activity_items: list[BoardItem]) -> JSONResponse:
        board.enrich_activity(activity_items, observations)
        descendants: dict[str, tuple[int, int]] = {}
        rows: list[dict[str, Any]] = []
        for item, activity in zip(reversed(items), reversed(activity_items), strict=True):
            row = asdict(item)
            extra = row["extra"]
            extra.update(is_live=activity.extra["is_live"], active_seconds=activity.extra["active_seconds"])
            if "question" in extra:
                extra["question"] = {key: value for key, value in extra["question"].items()
                                     if key in cls.question_fields}
            done, total = descendants.get(item.id, (0, 0))
            completed = int(item.status == "done")
            extra["done_count"], extra["total_count"] = (done, total) if total else (completed, 1)
            done, total = done + completed, total + 1
            if item.parent_id is not None:
                parent_done, parent_total = descendants.get(item.parent_id, (0, 0))
                descendants[item.parent_id] = parent_done + done, parent_total + total
            rows.append(row)
        return JSONResponse({"items": rows[::-1], "domains": domains, "preferences": {"order": order}},
                            headers={"Cache-Control": "no-store"})

    async def snapshot(self, project: str) -> JSONResponse:
        try:
            board, items, domains, order, coordinators = await asyncio.to_thread(self.read, project)
        except (FileNotFoundError, PermissionError, ValueError):
            raise HTTPException(409, "Could not read tickets or preferences for this project") from None
        self.usage_rows[project] = board.project.root, time.monotonic(), [
            BoardItem(id=item.id, parent_id=item.parent_id, title="", status=item.status,
                      extra={key: item.extra[key] for key in ("kind", "owner", "owner_root") if key in item.extra})
            for item in items
        ]
        activity_items = self.activity_items(items, coordinators)
        observations = self.observations(project, activity_items)
        return await asyncio.to_thread(self.response, board, items, domains, order, observations, activity_items)

    def release_read(self, project: str, read: asyncio.Task[JSONResponse]) -> None:
        entry = self.reads.get(project)
        if entry is not None and entry[0] is read:
            del self.reads[project]
        if not read.cancelled():
            read.exception()

    async def get(self, request: Request) -> JSONResponse:
        project = self.project_slug(request)
        while True:
            entry = self.reads.get(project)
            if entry is None:
                read = asyncio.create_task(self.snapshot(project))
                entry = self.reads[project] = (read, asyncio.Event())
                read.add_done_callback(lambda completed: self.release_read(project, completed))
            read, invalidated = entry
            response = await asyncio.shield(read)
            if not invalidated.is_set():
                return response

    def invalidate(self, project: str) -> None:
        self.usage_rows.pop(project, None)
        if entry := self.reads.pop(project, None):
            entry[1].set()

    def create(self, project: str, body: dict[str, Any]) -> str:
        workspace = self.workspace(project)
        ticket = TicketCreate.model_validate(body)
        fields = ticket.fields()
        if "parent" in fields:
            folder = self.task(workspace, fields["parent"])
            if (folder / ".run.json").exists():
                raise HTTPException(403, "Choose a planning ticket as the parent")
        return asyncio.run(MarkdownTicketBoard(workspace, ticket.goal).create_item(fields))

    def update(self, project: str, body: dict[str, Any]) -> None:
        workspace = self.workspace(project)
        self.task(workspace, body.get("id"))
        PlannerTasks(workspace).update(body)

    def reorder(self, project: str, body: dict[str, Any]) -> list[str]:
        workspace = self.workspace(project)
        order = TicketOrder.model_validate(body).order
        if len(order) != len(set(order)):
            raise ValueError("Duplicate task ID")
        for name in order:
            self.task(workspace, name)
        updated = Board(workspace, workspace.termdeck_port).merge_preferences(
            {"manualOrder": {name: rank for rank, name in enumerate(order)}}
        )
        return sorted(updated.manualOrder, key=updated.manualOrder.__getitem__)

    async def post(self, request: Request) -> JSONResponse:
        project, body = self.project_slug(request), await self.fields(request)
        try:
            name = await asyncio.to_thread(self.create, project, body)
        except FileExistsError:
            raise HTTPException(409, "The ticket could not be created; refresh and try again") from None
        except (ValidationError, ValueError):
            raise HTTPException(422, "Check the title, goal, parent, domain and estimates") from None
        except (FileNotFoundError, PermissionError):
            raise HTTPException(409, "Ticket location is no longer available") from None
        self.invalidate(project)
        return JSONResponse({"id": name}, status_code=201)

    async def patch(self, request: Request) -> dict[str, bool]:
        project, body = self.project_slug(request), await self.fields(request)
        try:
            if getattr(self.server, "desktop_mode", False) and body.get("status") == "backlog":
                self.lifecycle.access(request)
                change = DoneTicket.model_validate({key: value for key, value in body.items() if key != "status"})
                await asyncio.to_thread(self.lifecycle.backlog, project, change.id)
            else:
                await asyncio.to_thread(self.update, project, body)
        except ValidationError:
            raise HTTPException(422, "Invalid ticket change") from None
        except ValueError as error:
            if str(error) == self.stale_description:
                raise HTTPException(409, self.stale_description) from None
            raise HTTPException(422, "This change is not permitted for the ticket in its current state") from None
        except BlockingIOError:
            raise HTTPException(409, LifecycleSessions.busy) from None
        except (FileNotFoundError, PermissionError):
            raise HTTPException(409, "Ticket is no longer writable") from None
        self.invalidate(project)
        return {"ok": True}

    async def preferences(self, request: Request) -> dict[str, list[str]]:
        project, body = self.project_slug(request), await self.fields(request)
        try:
            order = await asyncio.to_thread(self.reorder, project, body)
        except (ValidationError, ValueError):
            raise HTTPException(422, "Expected an order of unique full task IDs") from None
        except (FileNotFoundError, PermissionError):
            raise HTTPException(409, "Preferences are no longer writable") from None
        self.invalidate(project)
        return {"order": order}


class TicketDonePlan:
    """Gather only the selected ticket and its managed descendants; planning children are boundaries."""

    def __init__(self, routes: LifecycleRoutes, workspace: Workspace, project: str) -> None:
        self.routes: LifecycleRoutes = routes
        self.workspace: Workspace = workspace
        self.project: str = project
        self.evidence: LifecycleSessions = LifecycleSessions(routes, routes.lookup())

    def ticket(self, folder: Path, role: str, packages: list[str]) -> Ticket:
        ws = self.workspace
        name = ws.task_name(folder)
        if self.routes.tickets.task(ws, name) != folder:
            raise HTTPException(409, LifecycleSessions.uncertain)
        source = ws.source_root(packages[0]) if packages and role != "task" else ws.root
        return self.routes.sessions.Ticket(ws, self.project, name, folder, role, role == "task" or ws.is_request(folder),
                                           ws.record(folder) is None and not (folder / GOAL).is_file(), tuple(dict.fromkeys((source, ws.root))))

    def discover(self, name: str, reserved: frozenset[tuple[str, str]]) -> DoneScope:
        ws = self.workspace
        selected = self.routes.planning(ws, name)
        saved, _ = ws.task_description(selected)
        if saved and saved.status == "done":
            raise HTTPException(409, self.routes.already_done)
        target = self.ticket(selected, *ws.task_ownership(selected))
        agents: dict[tuple[bool, str], OwnedAgent] = {}
        owners: set[tuple[str, str]] = set()
        folders: list[tuple[object, ...]] = []
        runner_pids: set[int] = set()
        verified_runner_pids: set[int] = set()
        walk = [(selected, [], [])] if ws.record(selected) else os.walk(selected, onerror=self.unreadable)
        for directory, children, files in walk:
            folder = Path(directory)
            children[:] = sorted(child for child in children if not child.startswith("."))
            if any((folder / child).is_symlink() for child in children):
                raise HTTPException(409, LifecycleSessions.uncertain)
            if folder != selected and not {GOAL, TICKET, DESCRIPTION}.intersection(files):
                if {".run.json", *self.routes.sessions.WorkerReceipt.NAMES}.intersection(files) or ProjectMap.running(folder):
                    raise HTTPException(409, LifecycleSessions.uncertain)
                continue
            role, packages = ws.task_ownership(folder)
            if folder != selected and role == "task":
                children.clear()
                continue
            ticket = self.ticket(folder, role, packages)
            receipts = self.evidence.worker_receipts(ticket)
            if folder != selected and role == "domain" and not receipts:
                if ProjectMap.running(folder):
                    raise HTTPException(409, LifecycleSessions.uncertain)
                children.clear()
                continue
            if os.path.lexists(folder / ".run.json"):
                raise HTTPException(409, LifecycleSessions.uncertain)
            owners.add(ticket.key)
            if ticket.key not in reserved and self.routes.in_flight(ticket.key):
                raise HTTPException(409, LifecycleSessions.busy)
            if any(self.routes.sessions.Ticket.lock_held(ws.runtime(folder) / lock)
                   for lock in (".state.lock", ".chat.lock", ".question.lock")):
                raise HTTPException(409, LifecycleSessions.busy)
            owned = self.evidence.workers(ticket, receipts)
            if coordinator := self.evidence.coordinator(ticket):
                owned.append(coordinator)
            pids = self.runner_pids(folder)
            runner_pids.update(pids)
            if owned:
                verified_runner_pids.update(pids)
            for agent in owned:
                if agent.key in agents:
                    raise HTTPException(409, LifecycleSessions.uncertain)
                agents[agent.key] = agent
            folders.append((*self.identity(ws.root if ws.record(folder) else folder), role))
        if runner_pids - verified_runner_pids:
            raise HTTPException(409, LifecycleSessions.uncertain)
        root = self.identity(ws.root)
        identity = (self.project, str(ws.root), root, self.target_identity(selected, ws), tuple(folders))
        return DoneScope(target, ws.description(selected) or selected.name, identity, frozenset(owners),
                         tuple(agents[key] for key in sorted(agents)))

    @staticmethod
    def unreadable(error: OSError) -> None:
        raise error

    @staticmethod
    def runner_pids(folder: Path) -> set[int]:
        return {int(pid) for marker in folder.glob(".agentoon-run-*-*")
                if (pid := marker.name.split("-", 3)[2]).isdecimal() and psutil.pid_exists(int(pid))}

    @staticmethod
    def identity(path: Path) -> tuple[object, ...]:
        state = path.stat()
        return state.st_dev, state.st_ino, getattr(state, "st_birthtime", 0)

    @classmethod
    def target_identity(cls, folder: Path, workspace: Workspace | None = None) -> tuple[object, ...]:
        if workspace and workspace.store and (record := workspace.record(folder)):
            rows = workspace.store.read(workspace.stored(folder))
            return (record.id, next(row.model_dump_json() for row in rows if row.id == record.id))
        for name in (REQUEST_TICKET, TICKET, DESCRIPTION, GOAL):
            source = folder / name
            if source.is_file():
                fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise ValueError("Unexpected ticket file type")
                    revision = hashlib.file_digest(stream, "sha256").hexdigest()
                return (*cls.identity(folder), revision)
        raise FileNotFoundError(folder)


@dataclass
class Discovery:
    name: str
    reserved: frozenset[tuple[str, str]]
    result: DoneScope | HTTPException | None = None


class LifecycleRoutes:
    validity_seconds: ClassVar[int] = 90
    execution_seconds: ClassVar[int] = 11
    changed: ClassVar[str] = "The ticket or stop targets changed. Preview the current scope and confirm again."
    partial: ClassVar[str] = "Done was not saved. Some owned agents may already be stopped; inspect their terminals, then preview again."
    already_done: ClassVar[str] = "This ticket is already Done. Refresh the task list."

    def __init__(self, tickets: TicketRoutes, app: FastAPI) -> None:
        self.tickets: TicketRoutes = tickets
        self.app: FastAPI = app
        self.server: TermdeckServer = tickets.server
        self.secret: bytes = secrets.token_bytes(32)
        self.active: set[tuple[str, str]] = set()
        self.stopping: set[tuple[str, str]] = set()
        self.sessions: ModuleType | None = None
        self.reads: dict[str, tuple[list[Discovery], asyncio.Task[None]]] = {}
        self.trees: dict[str, asyncio.Task[RequestTree]] = {}

    def access(self, request: Request) -> None:
        if not getattr(self.server, "desktop_mode", False) or self.server.manager is None:
            raise HTTPException(403, "Ticket lifecycle changes require Agentoon desktop.")
        policy = getattr(self.server, "access_control", None)
        if getattr(request.state, "termdeck_read_only", False) or (policy and policy.read_only):
            raise HTTPException(403, "This desktop is read-only.")
        if policy and (not policy.browser_request_allowed(request.scope)
                       or (policy.authentication_enabled and not policy.scope_is_authenticated(request.scope))):
            raise HTTPException(403, "Ticket lifecycle changes require desktop write access.")

    def session_routes(self) -> SessionRoutes | None:
        for route in self.app.routes:
            owner = getattr(getattr(route, "endpoint", None), "__self__", None)
            if isinstance(owner, self.sessions.SessionRoutes):
                return owner
        return None

    def lookup(self) -> SessionLookup:
        if self.sessions is None:
            name = "agentoon.desktop.sessions"
            try:
                self.sessions = import_module(name)
            except ModuleNotFoundError as error:
                if error.name != name:
                    raise
                raise HTTPException(409, LifecycleSessions.uncertain) from None
        routes = self.session_routes()
        return routes.lookup if routes else self.sessions.SessionLookup(self.server)

    def bridge(self) -> StandaloneBridge:
        routes = self.session_routes()
        return routes.bridge if routes else self.sessions.StandaloneBridge()

    def in_flight(self, key: tuple[str, str]) -> bool:
        routes = self.session_routes()
        return key in self.stopping or bool(routes and key in routes.mutating)

    def planning(self, ws: Workspace, name: str) -> Path:
        folder = self.tickets.task(ws, name)
        if os.path.lexists(folder / ".run.json"):
            raise HTTPException(422, "Choose a ticket, not a historical direct run.")
        Board.task_kind(ws, folder)
        return folder

    def discover(self, slug: str, name: str, reserved: frozenset[tuple[str, str]]) -> DoneScope:
        ws = self.tickets.workspace(slug)
        return TicketDonePlan(self, ws, slug).discover(name, reserved)

    async def standalone_runtime(self, agent: OwnedAgent, client: httpx.AsyncClient) -> StandaloneRuntime:
        view = await self.bridge().checked(client, agent.ticket, agent.entry)
        if not view or view.record.get("command") != agent.fingerprint[6]:
            raise HTTPException(409, LifecycleSessions.uncertain)
        return view

    def discover_batch(self, slug: str, reads: list[Discovery]) -> None:
        if len(reads) == 1:
            read = reads[0]
            read.result = self.discover(slug, read.name, read.reserved)
            return
        planner = TicketDonePlan(self, self.tickets.workspace(slug), slug)
        for read in reads:
            try:
                read.result = planner.discover(read.name, read.reserved)
            except HTTPException as error:
                read.result = error

    async def read_plans(self, slug: str) -> None:
        await asyncio.sleep(0.01)
        reads, _ = self.reads.pop(slug)
        await asyncio.to_thread(self.discover_batch, slug, reads)

    async def read_tree(self, slug: str) -> RequestTree:
        await asyncio.sleep(0.01)
        self.trees.pop(slug)
        workspace = await asyncio.to_thread(self.tickets.workspace, slug)
        return await asyncio.to_thread(RequestTree, workspace)

    async def plan(self, slug: str, name: str, reserved: frozenset[tuple[str, str]] = frozenset()) -> DoneScope:
        self.lookup()
        if slug not in self.reads:
            self.reads[slug] = [], asyncio.create_task(self.read_plans(slug))
        reads, task = self.reads[slug]
        read = Discovery(name, reserved)
        reads.append(read)
        await asyncio.shield(task)
        scope = read.result
        if isinstance(scope, HTTPException):
            raise scope
        if scope is None:
            raise RuntimeError("Missing request plan")
        if not any(agent.entry for agent in scope.agents):
            return scope
        async with self.bridge().connect() as client:
            agents = []
            for agent in scope.agents:
                runtime = await self.standalone_runtime(agent, client) if agent.entry else None
                agents.append(replace(agent, running=runtime.running) if runtime else agent)
        return replace(scope, agents=tuple(agents))

    def token(self, scope: DoneScope, expiry: int) -> str:
        data = json.dumps([expiry, scope.fingerprint()], separators=(",", ":")).encode()
        return f"{expiry}.{hmac.digest(self.secret, data, 'sha256').hex()}"

    @staticmethod
    def same_plan(scope: DoneScope, fresh: DoneScope, stopped: set[tuple[bool, str]]) -> bool:
        expected = scope.identity, scope.title, scope.owners
        if expected != (fresh.identity, fresh.title, fresh.owners) or len(scope.agents) != len(fresh.agents):
            return False
        return all(
            before.key == now.key and before.fingerprint == now.fingerprint and before.title == now.title
            and before.session is now.session and now.running == (before.running and before.key not in stopped)
            and (not now.running or before.process == now.process)
            for before, now in zip(scope.agents, fresh.agents, strict=True)
        )

    def local_exact(self, agent: OwnedAgent, *, running: bool) -> bool:
        session = self.server.manager._sessions.get(agent.sid)
        return (session is agent.session and session is not None and session.running is running
                and (not running or (id(session), id(session.proc)) == agent.process)
                and LifecycleSessions.native_identity(session.record.to_dict()) == agent.fingerprint[2:-1]
                and not session.prompt_going_in and not session.command_interaction_lock.locked()
                and not (session.prompt_submit_lock and session.prompt_submit_lock.locked()))

    async def stop(self, agent: OwnedAgent, scope: DoneScope, request: Request) -> None:
        if agent.entry:
            current = await asyncio.to_thread(self.discover, scope.ticket.project, scope.ticket.id, scope.owners)
            agent_now = next((candidate for candidate in current.agents if candidate.key == agent.key), None)
            if (not agent_now or agent_now.fingerprint != agent.fingerprint or agent_now.title != agent.title
                    or current.identity != scope.identity or current.owners != scope.owners):
                raise HTTPException(409, self.changed)
            bridge = self.bridge()
            async with bridge.connect() as client:
                view = await self.standalone_runtime(agent, client)
                self.access(request)
                registered_root = self.server.manager.registry.root_for(scope.ticket.project)
                if not view.running or registered_root != str(scope.ticket.workspace.root):
                    raise HTTPException(409, self.changed)
                reply = await bridge.mutate(client, "POST", bridge.session_path(agent.entry) + "/stop")
                if (not bridge.matches(reply, agent.ticket.project, agent.entry) or reply.get("running") is not False
                        or (await self.standalone_runtime(agent, client)).running):
                    raise HTTPException(409, self.partial)
            return
        self.access(request)
        if not self.local_exact(agent, running=True):
            raise HTTPException(409, self.changed)
        if not await self.server.manager.stop_session(agent.sid) or not self.local_exact(agent, running=False):
            raise HTTPException(409, self.partial)

    @staticmethod
    @contextmanager
    def state_lock(workspace: Workspace, folder: Path) -> Iterator[None]:
        lock = workspace.checked(workspace.runtime(folder, True).relative_to(workspace.root) / ".state.lock")
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise HTTPException(409, LifecycleSessions.busy)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def save(self, scope: DoneScope, note: str) -> None:
        ticket = scope.ticket
        policy = getattr(self.server, "access_control", None)
        if policy and policy.read_only:
            raise HTTPException(403, "This desktop is read-only.")
        ws = self.tickets.workspace(ticket.project)
        if ws.root != ticket.workspace.root or TicketDonePlan.identity(ws.root) != scope.identity[2]:
            raise HTTPException(409, self.changed)
        task = self.planning(ws, ticket.id)
        with self.state_lock(ws, task):
            if TicketDonePlan.target_identity(task, ws) != scope.identity[3] or any(
                agent.session is not None and not self.local_exact(agent, running=False) for agent in scope.agents
            ):
                raise HTTPException(409, self.changed)
            plan, body = ws.task_description(task)
            if plan and plan.status == "done" and plan.completion_note is not None:
                return
            fields = (plan or TaskDescription(status="auto")).model_dump()
            ws.save_task_description(task, TaskDescription.model_validate({**fields, "status": "done",
                                                                           "completion_note": note}), body)

    def backlog(self, slug: str, name: str) -> None:
        workspace = self.tickets.workspace(slug)
        task = self.planning(workspace, name)
        identity = TicketDonePlan.target_identity(task, workspace)
        with self.state_lock(workspace, task):
            if (slug, name) in self.active:
                raise HTTPException(409, LifecycleSessions.busy)
            if (self.tickets.workspace(slug).root != workspace.root or self.planning(workspace, name) != task
                    or TicketDonePlan.target_identity(task, workspace) != identity):
                raise HTTPException(409, self.changed)
            plan, _ = workspace.task_description(task)
            if ((plan and plan.status == "done") or os.path.lexists(task / "result.json")
                    or ProjectMap.running(task) or ProjectMap.locked(workspace.top_task(task))
                    or os.path.lexists(task / ".question.json")):
                raise HTTPException(409, "Only open planning tickets without conflicting work can move to backlog.")
            workspace.mark(task, "backlog", locked=True)

    async def preview(self, request: Request) -> JSONResponse:
        self.access(request)
        slug = self.tickets.project_slug(request)
        body = await self.tickets.fields(request)
        try:
            change = DoneTicket.model_validate(body)
            async with asyncio.timeout(self.execution_seconds):
                plan = await self.plan(slug, change.id)
                if slug not in self.trees:
                    self.trees[slug] = asyncio.create_task(self.read_tree(slug))
                tree = await asyncio.shield(self.trees[slug])
                children = await asyncio.to_thread(self.open_children, tree, change.id)
            labels = [agent.label() for agent in plan.agents if agent.running]
        except ValidationError:
            raise HTTPException(422, "Supply only the full task ID.") from None
        except (HTTPException, OSError, ValueError, KeyError, httpx.HTTPError) as error:
            raise self.safe_error(error) from None
        return JSONResponse({"id": change.id, "title": plan.title, "targets": labels, "children": children,
                             "confirmation": self.token(plan, int(time.monotonic()) + self.validity_seconds)},
                            headers={"Cache-Control": "no-store"})

    def open_children(self, tree: RequestTree, name: str) -> list[dict[str, str]]:
        ws = tree.project
        folder = self.planning(ws, name)
        descendants = tree.descendants(folder, open_only=True)[1:]
        return [{"id": ws.task_name(child), "title": ws.description(child) or child.name}
                for child in reversed(descendants)]

    async def stop_all(self, request: Request) -> dict[str, int]:
        self.access(request)
        slug = self.tickets.project_slug(request)
        try:
            change = DoneTicket.model_validate(await self.tickets.fields(request))
        except ValidationError:
            raise HTTPException(422, "Supply the full request ID.") from None
        ws = self.tickets.workspace(slug)
        parent = self.planning(ws, change.id)
        lookup = self.lookup()
        routes = self.session_routes()
        key = str(ws.root), change.id
        if not routes or key in routes.stopping_trees:
            raise HTTPException(409, LifecycleSessions.busy)
        routes.stopping_trees.add(key)
        reserved: set[tuple[str, str]] = set()
        try:
            tree = await asyncio.to_thread(RequestTree, ws)
            folders = tree.descendants(parent)
            keys = {(str(ws.root), ws.task_name(folder)) for folder in folders}
            async with asyncio.timeout(45):
                while keys.intersection(routes.mutating):
                    await asyncio.sleep(.1)
            reserved = keys
            routes.mutating.update(reserved)
            evidence = LifecycleSessions(self, lookup)
            stopped = failed = 0
            for folder in folders:
                self.access(request)
                try:
                    ticket = self.sessions.Ticket.resolve(self.server, slug, ws.task_name(folder))
                    if ticket.key not in reserved or parent not in [folder, *ws.requester_chain(folder)]:
                        raise HTTPException(409, self.changed)
                    binding = self.sessions.Bindings.read(ticket)
                    if not binding:
                        if self.sessions.LaunchAttempt.blocks(ticket, None):
                            failed += 1
                        continue
                    session = self.server.manager._sessions.get(binding.current.session_id)
                    if not session or not session.running:
                        continue
                    agent = await asyncio.to_thread(evidence.coordinator, ticket)
                    if not agent or agent.session is not session or not self.local_exact(agent, running=True):
                        raise HTTPException(409, self.changed)
                    if not await self.server.manager.stop_session(agent.sid) or not self.local_exact(agent, running=False):
                        raise HTTPException(409, self.partial)
                    stopped += 1
                except (HTTPException, OSError, ValueError, KeyError, RuntimeError):
                    failed += 1
            return {"stopped": stopped, "failed": failed}
        except (OSError, ValueError, TimeoutError) as error:
            raise self.safe_error(error) from None
        finally:
            routes.mutating.difference_update(reserved)
            routes.stopping_trees.discard(key)
            self.tickets.invalidate(slug)

    async def done(self, request: Request) -> dict[str, bool]:
        self.access(request)
        slug = self.tickets.project_slug(request)
        body = await self.tickets.fields(request)
        try:
            change = ConfirmDone.model_validate(body)
            note = change.completion_note.strip()
            if any(ord(char) < 32 and char not in "\n\r\t" or 0xD800 <= ord(char) <= 0xDFFF for char in note):
                raise ValueError("Invalid note")
        except ValueError:
            raise HTTPException(422, "Supply the preview confirmation and a valid completion note.") from None
        key = (slug, change.id)
        if key in self.active:
            raise HTTPException(409, LifecycleSessions.busy)
        self.active.add(key)
        held: set[tuple[str, str]] | None = None
        reserved: frozenset[tuple[str, str]] = frozenset()
        may_have_stopped = False
        try:
            async with asyncio.timeout(self.execution_seconds):
                scope = await self.plan(slug, change.id)
                expiry = int(change.confirmation.partition(".")[0])
                if expiry <= time.monotonic() or not hmac.compare_digest(change.confirmation, self.token(scope, expiry)):
                    raise HTTPException(409, self.changed)
                routes = self.session_routes()
                if self.stopping.intersection(scope.owners) or (routes and routes.mutating.intersection(scope.owners)):
                    raise HTTPException(409, LifecycleSessions.busy)
                reserved = scope.owners
                self.stopping.update(reserved)
                if routes:
                    held = routes.mutating
                    held.update(reserved)
                stopped: set[tuple[bool, str]] = set()
                for agent in scope.agents:
                    if not agent.running:
                        continue
                    fresh = await self.plan(slug, change.id, reserved)
                    if not self.same_plan(scope, fresh, stopped):
                        raise HTTPException(409, self.changed)
                    may_have_stopped = True
                    await self.stop(agent, scope, request)
                    stopped.add(agent.key)
                final = await self.plan(slug, change.id, reserved)
                if not self.same_plan(scope, final, stopped):
                    raise HTTPException(409, self.changed)
                self.access(request)
            await asyncio.to_thread(self.save, final, note)
        except (HTTPException, OSError, ValueError, KeyError, RuntimeError, httpx.HTTPError) as error:
            if may_have_stopped:
                raise HTTPException(409, self.partial) from None
            raise self.safe_error(error) from None
        finally:
            if held is not None:
                held.difference_update(reserved)
            self.stopping.difference_update(reserved)
            self.active.remove(key)
        self.tickets.invalidate(slug)
        return {"ok": True}

    @classmethod
    def safe_error(cls, error: Exception) -> HTTPException:
        if isinstance(error, HTTPException) and (
            error.detail in (cls.changed, cls.partial, cls.already_done, LifecycleSessions.uncertain, LifecycleSessions.busy,
                             "Invalid task ID", "Task not found", "This desktop is read-only.",
                             "Choose a ticket, not a historical direct run.",
                             "The selected project is not registered or is unavailable")
        ):
            return error
        if isinstance(error, BlockingIOError):
            return HTTPException(409, LifecycleSessions.busy)
        if isinstance(error, TimeoutError):
            return HTTPException(409, "Could not verify the stop targets in time. Inspect them, then preview again.")
        return HTTPException(409, LifecycleSessions.uncertain)


def install(app: FastAPI, server: "TermdeckServer") -> None:
    routes = TicketRoutes(server)
    app.state.agentoon_tickets = routes
    app.add_api_route("/api/at/tickets", routes.get, methods=["GET"])
    app.add_api_route("/api/at/tickets", routes.post, methods=["POST"])
    app.add_api_route("/api/at/tickets", routes.patch, methods=["PATCH"])
    app.add_api_route("/api/at/tickets/sessions", routes.sessions, methods=["GET"])
    app.add_api_route("/api/at/preferences", routes.preferences, methods=["PATCH"])
    lifecycle = LifecycleRoutes(routes, app)
    routes.lifecycle = lifecycle
    app.add_api_route("/api/at/tickets/done-preview", lifecycle.preview, methods=["POST"])
    app.add_api_route("/api/at/tickets/done", lifecycle.done, methods=["POST"])
    app.add_api_route("/api/at/tickets/stop-all", lifecycle.stop_all, methods=["POST"])
