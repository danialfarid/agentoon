from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from fastapi import HTTPException

from agentoon.desktop.conversation_log import ConversationLog
from agentoon.desktop.requests import RequestRoutes
from agentoon.desktop.sessions import Bindings, Ticket
from agentoon.request_tree import RequestTree
from agentoon.work_tools import Question
from agentoon.workspace import Workspace


class StallWatch:
    """Reminds a request that went idle while it owes its requester a final answer, then tells the requester."""

    EVERY = 30.0
    REMIND_AFTER = 180.0
    REPORT_AFTER = 600.0
    ASKED = ("[Agentoon request from", "[Agentoon ask · follow-up from")
    REMINDER = ("Your turn ended and your requester has no `final_answer` for its last request. Text outside that tool "
                "does not reach it. If the work is finished, call `final_answer` now with the full result. "
                "If you are blocked, use `ask`. If a command of yours is still running, reply `Waiting`.")

    def __init__(self, requests: RequestRoutes) -> None:
        self.requests = requests
        self.due: dict[str, float] = {}
        # (project root, request, time of the unanswered request) -> (idle since, 0 new / 1 reminded / 2 reported)
        self.idle: dict[tuple[str, str, str], tuple[float, int]] = {}
        self.logger = logging.getLogger(__name__)

    @classmethod
    def owed(cls, key: tuple[str, str]) -> tuple[str, str]:
        asked = said = ""
        for message in ConversationLog(key).entries():
            if message.kind == "response":
                asked = ""
            elif message.speaker.startswith(cls.ASKED):
                asked = message.at
            elif message.kind == "assistant":
                said = message.text
        return asked, said

    def waiting(self, ws: Workspace, folder: Path, session: object, owing: set[Path], tree: RequestTree) -> bool:
        try:
            self.requests.sessions.require_idle(session)
        except HTTPException:
            return True
        runtime = ws.runtime(folder)
        asked = runtime.is_dir() and any(path.name.startswith(".q") for path in runtime.iterdir())
        return asked or Question.load(ws, folder) is not None or any(
            child in owing for child in tree.children.get(folder, []))

    async def check(self, ws: Workspace, slug: str) -> None:
        now = time.monotonic()
        if now < self.due.get(slug, 0):
            return
        self.due[slug] = now + self.EVERY
        root = str(ws.root)
        manager = self.requests.sessions.server.manager
        tree = await asyncio.to_thread(RequestTree, ws, current=True)
        owing: dict[Path, tuple[str, str, object]] = {}
        for folder in tree.requests.values():
            plan, _ = ws.task_description(folder)
            if not ws.requester(folder) or (plan and plan.status == "done") or ws.task_ownership(folder)[0] == "ops":
                continue
            key = root, ws.task_name(folder)
            binding = Bindings.load(Bindings.path_for_key(key))
            session = manager._sessions.get(binding.current.session_id) if binding else None
            if session and session.running and not session.dormant and (owed := self.owed(key))[0]:
                owing[folder] = *owed, session
        seen = set()
        for folder, (asked, said, session) in owing.items():
            name = ws.task_name(folder)
            key = root, name, asked
            seen.add(key)
            since, stage = self.idle.get(key, (now, 0))
            if stage == 2 or self.waiting(ws, folder, session, set(owing), tree):
                self.idle[key] = now, stage
                continue
            self.idle[key] = since, stage
            if now - since < (self.REPORT_AFTER if stage else self.REMIND_AFTER):
                continue
            self.idle[key] = now, stage
            try:
                ticket = Ticket.resolve(self.requests.sessions.server, slug, name)
                if stage == 0:
                    await self.requests.deliver(ticket, folder, "[Agentoon reminder]", self.REMINDER)
                else:
                    handle = RequestTree.identifier(ws, folder)
                    last = f"\nIts last message, unconfirmed:\n{said[:2000]}" if said else ""
                    await self.requests.deliver(
                        ticket, ws.requester(folder), RequestRoutes.heading(ticket, "notice"),
                        "No final answer. This request ended its turn without `final_answer` and stayed idle after "
                        f'one reminder.{last}\nFollow up with ask(to="{handle}", questions=…) or send a new request.')
                self.idle[key] = time.monotonic(), stage + 1
            except (HTTPException, ValueError, OSError) as error:
                self.logger.info("Stalled request %s not reached: %s", name, getattr(error, "detail", error))
        self.idle = {key: value for key, value in self.idle.items() if key[0] != root or key in seen}
