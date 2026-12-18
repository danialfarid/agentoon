from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import Field

from agentoon.config import Choice, Kind, ModelName, Route, Schema, Scope, Text
from agentoon.desktop.conversation_log import ConversationLog
from agentoon.desktop.sessions import CoordinatorSettings, SessionRoutes, Ticket
from agentoon.request_tree import RequestTree
from agentoon.task_description import TaskDescription
from agentoon.workspace import REQUESTER, REQUESTS, TEST_DIRECTORIES, Workspace
from termdeck.server import SubmitPromptRequest


class RequestMessage(Schema):
    project: Text
    source: Text
    session: Text
    action: Literal["request", "respond", "cancel"]
    to: str = ""
    text: str = ""
    model: ModelName | None = None
    effort: str | None = Field(default=None, pattern="^[a-z]+$")


class RequestRoutes:
    def __init__(self, sessions: SessionRoutes) -> None:
        self.sessions = sessions
        self.delivery_locks: dict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)

    def active(self, ticket: Ticket, expected: str = "") -> str:
        if not ticket.coordinator or (ticket.key in self.sessions.mutating and not self.delivery_locks[ticket.key].locked()):
            raise HTTPException(409, "Request conversation is unavailable or changing")
        view = self.sessions.lookup.coordinator(ticket)
        if not view.binding or view.state != "running" or not view.session:
            raise HTTPException(409, f"Open the request conversation for {ticket.id}")
        sid = view.binding.current.session_id
        if (expected and sid != expected) or view.session.record.session_id != sid:
            raise HTTPException(409, "The request changed conversations")
        return sid

    @staticmethod
    def destination(source: Ticket, to: str) -> tuple[Path, Kind, list[str]]:
        ws = source.workspace
        if source.role not in {"domain", "task"}:
            raise ValueError("Specialists can only ask their requester or the user")
        origin = ws.task_owner(source.folder)
        _, packages = ws.task_ownership(source.folder)
        current = packages[0] if len(packages) == 1 else str(origin.relative_to(ws.root))
        if to in {"reader", "coder", "ops"}:
            kind: Kind = {"reader": "reader", "coder": "code", "ops": "ops"}[to]
            if len(packages) > 1 and kind != "ops":
                raise ValueError("Request work from the specific domain first")
            name = current
        else:
            kind = "task"
            name = current if to == "." else "." if to == "/" else to
        owner = ws.package(name)
        if name.startswith("@"):
            owner = ws.root
        elif owner != ws.root and (not ws.domain_marker(owner) or any(
                part.startswith(".") or part.casefold() in TEST_DIRECTORIES or part in ws.config.exclude_dirs
                for part in owner.relative_to(ws.root).parts)):
            raise ValueError("Select a listed domain")
        return owner, kind, [] if kind == "ops" or (kind == "task" and not name.startswith("@")) else [name]

    @staticmethod
    def select_route(ws: Workspace, origin: Route, owner: Path, packages: list[str],
                     message: RequestMessage, kind: Kind) -> Route:
        scope = ws.package(packages[0]) if packages else owner
        pool = ws.allowed_agents(scope)
        available = ws.config.fresh_available(ws.termdeck_port)
        eligible = [model for model in available if ws.config.fresh_allowed(model, pool, available)]
        if not eligible:
            raise ValueError("No installed model is allowed for this domain")
        inherited = f"{origin.provider}:{origin.name}"
        preferred = next((model for allowed in pool or [] for model in eligible
                          if allowed in {model, model.partition(":")[2]}), None)
        model = message.model or preferred or (inherited if inherited in eligible and kind != "reader" else eligible[0])
        if model not in eligible:
            raise ValueError("Choose an available model permitted for this domain")
        effort = message.effort or (origin.effort if origin.effort in available[model] else available[model][0])
        return ws.config.select_fresh(Choice(model=model, effort=effort, agents=pool), available)

    @staticmethod
    def permission(parent: str, route: Route, kind: Kind) -> str:
        if kind == "reader" or parent in {"read-only", "plan"}:
            return "read-only" if route.provider == "codex" else "plan"
        if parent == "full-access":
            return parent
        if parent in {"workspace-write", "accept-edits"}:
            return "workspace-write" if route.provider == "codex" else "accept-edits"
        return "read-only" if route.provider == "codex" else "plan"

    async def spawn(self, source: Ticket, message: RequestMessage) -> str:
        ws = source.workspace
        owner, kind, packages = self.destination(source, message.to)
        view = self.sessions.lookup.coordinator(source)
        entry, record = self.sessions.desktop_entry(source, view)
        if not entry or not view.binding:
            raise ValueError("Missing parent conversation")
        parent = CoordinatorSettings.read(source, entry, record)
        route = await asyncio.to_thread(self.select_route, ws, view.binding.current.route,
                                        owner, packages, message, kind)
        self.active(source, message.session)
        folder = ws.checked(owner.relative_to(ws.root) / REQUESTS / ("r-" + uuid4().hex[:16]))
        title = " ".join(message.text.split())[:120]
        scope = Scope(kind=kind, packages=packages, description=title)
        ws.create_scope(folder, scope, message.text, plan=TaskDescription(status="active"))
        ws.save(folder / REQUESTER, source.id)
        child = Ticket.resolve(self.sessions.server, source.project, ws.task_name(folder))
        permission = self.permission(parent.permission, route, kind)
        settings = CoordinatorSettings(permission, route.name, route.effort, parent.effects_disabled, True)
        self.sessions.mutating.add(child.key)
        try:
            await self.sessions.launch(child, route, None, message.text, settings)
        finally:
            self.sessions.mutating.remove(child.key)
        handle = RequestTree.identifier(ws, folder)
        ConversationLog(source.key).append(f"Request to {message.to} · {handle}", message.text, "request")
        ConversationLog(child.key).append(f"Request from {RequestTree.identifier(ws, source.folder)}",
                                          message.text, "request", message.text)
        return handle

    async def deliver(self, source: Ticket, destination: Path, heading: str, body: str = "",
                      kind: str = "request", instruction: str = "") -> None:
        text = heading + instruction + ("\n" + body if body else "")
        target = Ticket.resolve(self.sessions.server, source.project, source.workspace.task_name(destination))
        async with self.delivery_locks[target.key]:
            if target.key in self.sessions.mutating:
                raise HTTPException(409, "Request conversation is changing")
            sid = self.active(target)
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
        handle = RequestTree.identifier(ws, folder)
        parent = ws.requester(folder)
        if message.action == "cancel":
            pending = self.question_path(ws, folder, message.to)
            if not parent or not pending.is_file():
                raise ValueError("No pending clarification with that ID")
            await self.deliver(source, parent, f"{handle} withdrew {message.to}.", kind="withdrawn")
            ConversationLog(source.key).append(f"Question {message.to}", "Withdrawn", "withdrawn")
            pending.unlink()
            return "Cancelled"
        if message.action == "respond":
            if message.to:
                tree = RequestTree(ws)
                matches = [child for child in tree.children.get(folder, [])
                           if self.question_path(ws, child, message.to).is_file()]
                if len(matches) != 1:
                    raise ValueError("Unknown or withdrawn clarification")
                target = matches[0]
                await self.deliver(source, target, f"Answer to {message.to} from {handle}", message.text)
                ConversationLog(source.key).append(f"Answer to {message.to}", message.text, "request")
                self.question_path(ws, target, message.to).unlink()
                return "Delivered"
            if parent:
                await self.deliver(source, parent, f"Response from {handle}", message.text)
            ws.save(folder / "response.md", message.text + "\n")
            ws.mark(folder, "done")
            ConversationLog(source.key).append("Response to requester" if parent else "Final response",
                                               message.text, "response", message.text)
            return "Delivered" if parent else "Saved. Present the result to the user in chat."
        if message.to == "requester":
            if not parent:
                raise ValueError("The requester is the user. Use user.")
            question = "q" + uuid4().hex[:12]
            ws.save(self.question_path(ws, folder, question), message.text)
            await self.deliver(source, parent, f"Question {question} from {handle}", message.text,
                               "question", f'. Reply with respond(to="{question}", text=…).')
            ConversationLog(source.key).append(f"Question to requester · {question}", message.text, "question")
            return question
        if len(message.to) == 13 and message.to.startswith("r") and message.to[1:].isalnum():
            target = RequestTree(ws).child(folder, message.to)
            await self.deliver(source, target, f"Follow-up from {handle}", message.text)
            ConversationLog(source.key).append(f"Follow-up to {message.to}", message.text, "request")
            ws.mark(target, "active")
            return message.to
        if not message.to:
            raise ValueError("Specify a domain, role or request ID")
        return await self.spawn(source, message)

    @staticmethod
    def question_path(ws: Workspace, folder: Path, question: str) -> Path:
        if len(question) != 13 or not question.startswith("q") or not question[1:].isalnum():
            raise ValueError("Supply the q ID of a clarification")
        return ws.checked(folder.relative_to(ws.root) / ("." + question))

    async def post(self, message: RequestMessage) -> PlainTextResponse:
        try:
            source = Ticket.resolve(self.sessions.server, message.project, message.source)
            return PlainTextResponse(await self.dispatch(source, message))
        except (ValueError, OSError) as error:
            raise HTTPException(422, str(error)) from error
