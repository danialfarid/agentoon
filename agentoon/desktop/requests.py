from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import Field

from agentoon.config import Choice, Kind, ModelName, Route, Schema, Scope, Text
from agentoon.desktop.conversation_log import ConversationLog
from agentoon.desktop.sessions import CoordinatorSettings, SessionRoutes, Ticket
from agentoon.labels import TaskLabel
from agentoon.model_catalog import latest_by_family
from agentoon.request_tools import Specialist
from agentoon.request_tree import RequestTree
from agentoon.task_description import TaskDescription, Title
from agentoon.workspace import GOAL, REQUESTER, REQUESTS, TEST_DIRECTORIES, Workspace
from termdeck.server import SubmitPromptRequest


class RequestMessage(Schema):
    project: Text
    source: Text
    session: Text
    action: Literal["request", "ask", "final_answer", "answer_question", "cancel"]
    to: str = ""
    text: str = ""
    title: Title | None = None
    model: ModelName | None = None
    effort: str | None = Field(default=None, pattern="^[a-z]+$")
    difficulty: Literal["routine", "hard"] = "routine"
    role: Specialist = "expert"
    domain: Text | None = None
    separate_from: str | None = Field(default=None, pattern="^r[0-9a-f]{12}$")


class RequestRoutes:
    def __init__(self, sessions: SessionRoutes) -> None:
        self.sessions = sessions
        self.delivery_locks: dict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)
        self.expert_locks: dict[tuple[Path, Path], asyncio.Lock] = defaultdict(asyncio.Lock)

    def active(self, ticket: Ticket, expected: str = "") -> str:
        if self.sessions.stopping_trees:
            ws = ticket.workspace
            if any((str(ws.root), ws.task_name(folder)) in self.sessions.stopping_trees
                   for folder in [ticket.folder, *ws.requester_chain(ticket.folder)]):
                raise HTTPException(409, "This request tree is stopping")
        if not ticket.coordinator or (ticket.key in self.sessions.mutating and not self.delivery_locks[ticket.key].locked()):
            raise HTTPException(409, "Request conversation is unavailable or changing")
        view = self.sessions.lookup.coordinator(ticket)
        if not view.binding or view.state != "running" or not view.session:
            raise HTTPException(409, "This request has no open conversation. Send new work to its domain.")
        sid = view.binding.current.session_id
        if (expected and sid != expected) or view.session.record.session_id != sid:
            raise HTTPException(409, "The request changed conversations")
        return sid

    @staticmethod
    def destination(source: Ticket, message: RequestMessage) -> tuple[Path, Kind, list[str]]:
        ws = source.workspace
        if message.role in {"ux", "browser"}:
            if message.domain not in {None, "/"}:
                raise ValueError("Omit domain for project-wide consultations")
            chain = [source.folder, *ws.requester_chain(source.folder)]
            if any(ws.task_ownership(folder)[0] == message.role for folder in chain):
                raise ValueError('This specialist is already in your request chain. Ask your requester instead.')
            return ws.root, message.role, []
        if source.role not in {"domain", "task"}:
            raise ValueError("Specialists can only request UX or browser consultations")
        origin = ws.task_owner(source.folder)
        _, packages = ws.task_ownership(source.folder)
        current = packages[0] if len(packages) == 1 else str(origin.relative_to(ws.root))
        if message.domain == ".":
            raise ValueError("Omit domain for local work or use / for the project root")
        name = current if message.domain is None else message.domain.removeprefix("/") or "."
        if message.role != "expert" and name != current:
            raise ValueError("Send work in another domain to its expert")
        if message.role == "ops":
            return ws.root, "ops", []
        kind: Kind = "task"
        if message.role in {"reader", "coder"}:
            if len(packages) > 1:
                raise ValueError("Request work from the specific domain expert first")
            kind = "reader" if message.role == "reader" else "code"
        owner = ws.package(name)
        if name.startswith("@"):
            owner = ws.root
        elif owner != ws.root and (not ws.domain_marker(owner) or any(
                part.startswith(".") or part.casefold() in TEST_DIRECTORIES or part in ws.config.exclude_dirs
                for part in owner.relative_to(ws.root).parts)):
            raise ValueError("Select a listed domain")
        return owner, kind, [] if kind == "task" and not name.startswith("@") else [name]

    @staticmethod
    def select_route(ws: Workspace, origin: Route, owner: Path, packages: list[str],
                     message: RequestMessage, kind: Kind) -> Route:
        scope = ws.package(packages[0]) if packages else owner
        pool = ws.allowed_agents(scope)
        available = ws.config.fresh_available(ws.termdeck_port)
        eligible = [model for model in available if ws.config.fresh_allowed(model, pool, available)]
        if not eligible:
            raise ValueError("No installed model is allowed for this domain")
        specialist = kind not in {"task", "domain"}
        hard = not specialist and message.difficulty == "hard"
        families = latest_by_family({key: available[key] for key in eligible})
        configured, configured_effort = ws.role_defaults(scope, message.role)
        if configured and not message.model:
            model = families.get("codex:" + configured, configured)
        elif kind in {"ux", "browser"} and message.model and message.model.startswith("claude:"):
            model = message.model
        elif any(key.startswith(("codex:", "claude:")) for key in latest_by_family(available)):
            tiers = {"codex": ["terra"] if specialist else ["astra", "sol", "terra", "luna"] if hard else ["sol", "terra", "luna"],
                     "claude": ["sonnet"] if specialist else ["fable", "opus", "sonnet"] if hard else ["opus", "sonnet"]}
            # A child stays on its requester's provider. A request may name a model of the other one.
            order = sorted(tiers, key=lambda provider: provider != origin.provider)
            choices = list(dict.fromkeys(
                model for provider in order for family in tiers[provider]
                for model in (f"{provider}:{family}", families.get(f"{provider}:{family}")) if model in eligible))
            if not choices:
                raise ValueError(f"No permitted {kind} model available for {', '.join(tiers[origin.provider])}")
            model = message.model or choices[0]
            if model not in choices:
                raise ValueError(f"Choose a permitted {kind} model from {', '.join(choices)}")
        else:
            preferred = next((model for allowed in pool or [] for model in eligible
                              if allowed in {model, model.partition(":")[2]}), None)
            model = message.model or preferred or next((model for model in eligible
                                                       if model.startswith(origin.provider + ":")), eligible[0])
        if model not in eligible:
            raise ValueError("Choose an available model permitted for this domain")
        default = "high" if specialist or hard else "medium"
        effort = message.effort or configured_effort or (default if default in available[model] else available[model][0])
        return ws.config.select_fresh(Choice(model=model, effort=effort, agents=pool), available)

    @staticmethod
    def permission(parent: str, route: Route, kind: Kind) -> str:
        if parent in {"read-only", "plan"}:
            return "read-only" if route.provider == "codex" else "plan"
        if parent == "full-access" or (route.provider == "claude" and parent in {"auto", "manual", "dont-ask"}):
            return parent
        if parent in {"workspace-write", "accept-edits"}:
            return "workspace-write" if route.provider == "codex" else "accept-edits"
        return "read-only" if route.provider == "codex" else "plan"

    async def current_tree(self, source: Ticket, message: RequestMessage) -> RequestTree:
        tree = await asyncio.to_thread(RequestTree, source.workspace, current=True)
        self.active(source, message.session)
        return tree

    async def duplicate_expert(self, source: Ticket, message: RequestMessage, domain: Path) -> str:
        ws = source.workspace
        assignment = " ".join(message.text.split())
        tree = await self.current_tree(source, message)
        matches = tree.matching_experts(source.folder, domain)
        available: dict[str, str] = {}
        duplicates: dict[str, str] = {}
        for folder in matches:
            ticket = Ticket.resolve(self.sessions.server, source.project, ws.task_name(folder))
            if ticket.key in self.sessions.mutating or self.sessions.lookup.coordinator(ticket).state == "running":
                title = " ".join(ws.description(folder).split())[:120]
                handle = tree.identifier(ws, folder)
                available[handle] = title or folder.name
                if (ws.requester(folder) != source.folder or not (ws.record(folder) or (folder / GOAL).is_file())
                        or " ".join(ws.read(folder / GOAL).split()) == assignment):
                    duplicates[handle] = available[handle]
        if message.separate_from and message.separate_from not in available:
            raise ValueError("Use a current expert ID from this domain for separate_from")
        if duplicates and not message.separate_from:
            options = "\n".join(f"{handle} · {title}" for handle, title in duplicates.items())
            return f"Possible duplicate (no request created). Use ask(to=\"{next(iter(duplicates))}\", questions=…) for related work.\n{options}"
        return ""

    @staticmethod
    def heading(source: Ticket, event: str) -> str:
        ws = source.workspace
        role = {"task": "expert", "domain": "expert", "code": "coder"}.get(source.role, source.role)
        domain = ws.request_domain(source.folder)
        path = str(domain.relative_to(ws.root))
        if domain.is_relative_to(ws.root / ".agentoon/sources"):
            path = "@" + domain.name
        handle = RequestTree.identifier(ws, source.folder)
        return f"[Agentoon {event} from {role} {path if path != '.' else '/'} · {handle}]"

    async def spawn(self, source: Ticket, message: RequestMessage) -> str:
        ws = source.workspace
        if message.to:
            raise ValueError("Use domain and role for new work or ask for a follow-up")
        owner, kind, packages = self.destination(source, message)
        if kind != "task" and message.separate_from:
            raise ValueError("Only expert requests accept separate_from")
        view = self.sessions.lookup.coordinator(source)
        entry, record = self.sessions.desktop_entry(source, view)
        if not entry or not view.binding:
            raise ValueError("Missing parent conversation")
        parent = CoordinatorSettings.read(source, entry, record)
        domain = ws.package(packages[0]) if packages else owner
        root = (ws.requester_chain(source.folder) or [source.folder])[0]
        async with self.expert_locks[root, domain] if kind == "task" else nullcontext():
            if kind == "task" and (duplicate := await self.duplicate_expert(source, message, domain)):
                return duplicate
            route = await asyncio.to_thread(self.select_route, ws, view.binding.current.route,
                                            owner, packages, message, kind)
            self.active(source, message.session)
            folder = ws.checked(owner.relative_to(ws.root) / REQUESTS / ("r-" + uuid4().hex[:16]))
            title = message.title or TaskLabel.request_title(message.text)
            scope = Scope(kind=kind, packages=packages, description=title)
            ws.create_scope(folder, scope, message.text, plan=TaskDescription(status="active"), requester=source.id)
            if not ws.store:
                ws.save(folder / REQUESTER, source.id)
            child = Ticket.resolve(self.sessions.server, source.project, ws.task_name(folder))
            permission = self.permission(parent.permission, route, kind)
            settings = CoordinatorSettings(permission, route.name, route.effort, parent.effects_disabled, True)
            heading = self.heading(source, "request")
            initial = f"{heading}\n{message.text}"
            self.sessions.mutating.add(child.key)
        try:
            await self.sessions.launch(child, route, None, initial, settings)
        finally:
            self.sessions.mutating.remove(child.key)
        handle = RequestTree.identifier(ws, folder)
        destination = message.domain or message.role
        ConversationLog(source.key).append(f"Request to {destination} · {handle}", message.text, "request")
        ConversationLog(child.key).append(heading, message.text, "request", initial)
        return handle

    async def deliver(self, source: Ticket, destination: Path, heading: str, body: str = "",
                      kind: str = "request") -> None:
        text = heading + ("\n" + body if body else "")
        target = Ticket.resolve(self.sessions.server, source.project, source.workspace.task_name(destination))
        async with self.delivery_locks[target.key]:
            if target.key in self.sessions.mutating:
                raise HTTPException(409, "Request conversation is changing")
            sid = self.active(target)
            binding = self.sessions.lookup.coordinator(target).binding
            if binding and RequestTree.identifier(source.workspace, source.folder) in binding.previous_requests:
                raise HTTPException(409, "The requester started fresh. This reply belongs to the earlier session.")
            self.sessions.mutating.add(target.key)
            try:
                delivery = await self.sessions.server._submit_prompt(sid, SubmitPromptRequest(text=text))
                if not delivery["prompt_submitted"] or delivery["delivery"] != "confirmed":
                    raise HTTPException(409, "Delivery unconfirmed. Check the conversation before retrying.")
            finally:
                self.sessions.mutating.remove(target.key)
            ConversationLog(target.key).append(heading, body or "Withdrawn", kind, text)

    async def dispatch(self, source: Ticket, message: RequestMessage) -> str:
        ws, folder = source.workspace, source.folder
        self.active(source, message.session)
        if message.action != "cancel" and not message.text.strip():
            raise ValueError("Provide a nonempty message")
        if message.action == "request":
            return await self.spawn(source, message)
        parent = ws.requester(folder)
        if message.action == "cancel":
            tree = await self.current_tree(source, message)
            recipient, pending = tree.pending_question(folder, message.to, outgoing=True)
            await self.deliver(source, recipient, self.heading(source, f"withdrawal {message.to}"), kind="withdrawn")
            ConversationLog(source.key).append(f"Question {message.to}", "Withdrawn", "withdrawn")
            pending.unlink()
            return "Cancelled"
        if message.action == "answer_question":
            tree = await self.current_tree(source, message)
            target, pending = tree.pending_question(folder, message.to, outgoing=False)
            await self.deliver(source, target, self.heading(source, f"answer {message.to}"), message.text)
            ConversationLog(source.key).append(f"Answer to {message.to}", message.text, "request")
            pending.unlink()
            return ""
        if message.action == "final_answer":
            if message.to:
                raise ValueError("Final answers go to the requester automatically")
            if parent:
                await self.deliver(source, parent, self.heading(source, "response"), message.text)
            if ws.store and ws.record(folder):
                with ws.store.change(source.id) as record:
                    record.response = message.text
            else:
                ws.save(folder / "response.md", message.text + "\n")
            ConversationLog(source.key).append("Response to requester" if parent else "Final response",
                                               message.text, "response", message.text)
            return ""
        if message.to == "requester":
            if not parent:
                raise ValueError("The requester is the user. Use user.")
            target = parent
        elif message.to.startswith("r"):
            tree = await self.current_tree(source, message)
            target = tree.contact(folder, message.to)
            if target in tree.children.get(folder, []):
                await self.deliver(source, target, self.heading(source, "ask · follow-up"), message.text)
                ConversationLog(source.key).append(f"Follow-up to {message.to}", message.text, "request")
                ws.mark(target, "active")
                return message.to
        else:
            raise ValueError('Use ask(to="requester", questions=…), to="user" or an open request ID.')
        question = "q" + uuid4().hex[:12]
        pending = RequestTree.question_path(ws, folder, target, question)
        ws.runtime(folder, True)
        ws.save(pending, message.text)
        await self.deliver(source, target, self.heading(source, f"ask {question}"), message.text, "question")
        ConversationLog(source.key).append(f"Question to {message.to} · {question}", message.text, "question")
        return question

    async def post(self, message: RequestMessage) -> PlainTextResponse:
        try:
            source = Ticket.resolve(self.sessions.server, message.project, message.source)
            return PlainTextResponse(await self.dispatch(source, message))
        except (ValueError, OSError) as error:
            raise HTTPException(422, str(error)) from error
