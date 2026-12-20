from __future__ import annotations

import asyncio
import json
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from operator import attrgetter
from threading import Lock
from typing import cast

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from agentoon.desktop.conversation_log import ConversationLog, Message
from agentoon.desktop.sessions import HistoryEntry, Record, SessionLookup, SessionRoutes, Snapshot, Ticket
from agentoon.instructions import Instructions
from termdeck.transcript_turns import TurnBuilder


@dataclass
class ConversationTranscript:
    cursor: int = 0
    epoch: str = ""
    messages: list[Message] = field(default_factory=list)

    @staticmethod
    def timestamp(value: object) -> str:
        if isinstance(value, (float, int)):
            stamp = datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
        elif isinstance(value, str) and value:
            stamp = datetime.fromisoformat(value)
        else:
            return ""
        return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")

    @staticmethod
    def earlier_question(turn: Record) -> Message | None:
        name = turn.get("title")
        if name not in ("mcp__agentoon_ops__ask_user", "mcp__agentoon_ops__request"):
            return None
        try:
            arguments = json.loads(str(turn["text"]))
        except json.JSONDecodeError:
            return None
        if not isinstance(arguments, dict):
            return None
        if name == "mcp__agentoon_ops__request" and arguments.get("to") != "user":
            return None
        question = arguments.get("question") or arguments.get("requirements")
        if not isinstance(question, str) or not question.strip():
            return None
        options = arguments.get("options")
        lines = [question]
        if isinstance(options, list):
            lines.extend(f"• {option}" for option in options if isinstance(option, str))
        return Message(at=ConversationTranscript.timestamp(turn.get("timestamp")), speaker="Question",
                       kind="question", text="\n".join(lines))

    def extend(self, entry: HistoryEntry, turns: list[Record], renewal: str) -> None:
        for turn in turns:
            if turn.get("kind") == "tool" and (question := self.earlier_question(turn)):
                self.messages.append(question)
                continue
            role = turn["role"]
            if role not in {"assistant", "user"} or turn.get("kind", "message") != "message":
                continue
            text = str(turn["text"]).strip()
            if not text or (role == "user" and text == renewal):
                continue
            at = self.timestamp(turn.get("timestamp"))
            speaker = "You" if role == "user" else entry.provider.title()
            if role == "user" and (answer := re.fullmatch(r"User answer to Agentoon question #(\d+):\n(.+)", text, re.S)):
                speaker = f"You · Answer #{answer[1]}"
            if (role == "assistant" and self.messages and self.messages[-1].kind == "assistant"
                    and self.messages[-1].text == text and self.messages[-1].at == at):
                continue
            self.messages.append(Message(at=at, speaker=speaker, kind=role, text=text))


class ConversationView:
    def __init__(self, sessions: SessionRoutes) -> None:
        self.sessions = sessions
        self.cache: OrderedDict[str, ConversationTranscript] = OrderedDict()
        self.lock = Lock()

    @staticmethod
    def sources(view: Snapshot) -> list[HistoryEntry]:
        history = [*reversed(view.history), view.legacy_history, view.current_history]
        if view.session:
            history.append(SessionLookup.entry(view.session.record.to_dict()))
        return list({(entry.provider, entry.agent_session_id): entry for entry in history if entry}.values())

    def read_transcript(self, ticket: Ticket, entry: HistoryEntry) -> list[Message]:
        key = self.sessions.entry_key(ticket, entry)
        with self.lock:
            cached = self.cache.pop(key, ConversationTranscript())
            renewal = Instructions.read("renew")
            while True:
                page = self.sessions.lookup.legacy.page(entry, None, cached.cursor)
                if page.get("reset") or (cached.epoch and cached.epoch != page["source_epoch"]):
                    if cached.cursor == 0:
                        raise ValueError("Transcript changed during conversation refresh")
                    cached = ConversationTranscript()
                    continue
                cached.epoch = str(page["source_epoch"])
                cached.extend(entry, cast(list[Record], page["turns"]), renewal)
                cached.cursor = int(page["end_cursor"])
                if not page.get("more_appended"):
                    break
            self.cache[key] = cached
            if len(self.cache) > 32:
                self.cache.popitem(last=False)
            return cached.messages.copy()

    def read(self, ticket: Ticket, view: Snapshot) -> JSONResponse:
        log = ConversationLog(ticket.key)
        try:
            events = log.entries()
        except (ValueError, OSError) as error:
            raise HTTPException(409, "Unable to read this conversation log") from error
        recorded = {event.model_dump_json() for event in events}
        additions: list[Message] = []
        echoes = Counter((event.kind == "response", event.echo) for event in events if event.echo)
        questions = Counter(event.text.partition("\nRecommended: ")[0] for event in events
                            if event.speaker.startswith("Question #"))
        missing = view.state == "unavailable"
        sources = self.sources(view)
        if view.binding and len(sources) < 1 + len(view.binding.retired):
            missing = True
        token = TurnBuilder.full_messages.set(True)
        try:
            for entry in sources:
                try:
                    messages = self.read_transcript(ticket, entry)
                except (HTTPException, OSError, ValueError, OverflowError):
                    missing = True
                    continue
                for message in messages:
                    if message.kind == "question" and questions[message.text]:
                        questions[message.text] -= 1
                        continue
                    match = (message.kind == "assistant", Message.fingerprint(message.text))
                    if echoes[match]:
                        echoes[match] -= 1
                    elif message.model_dump_json() not in recorded:
                        additions.append(message)
                        events.append(message)
        finally:
            TurnBuilder.full_messages.reset(token)
        if additions and not getattr(getattr(self.sessions.server, "access_control", None), "read_only", False):
            log.capture(additions)
        events.sort(key=attrgetter("at"))
        entries = [event.model_dump(exclude={"echo"}) for event in events]
        return JSONResponse({"project": ticket.project, "task": ticket.id, "entries": entries, "partial": missing},
                            headers={"Cache-Control": "no-store"})

    async def get(self, project: str, task: str) -> JSONResponse:
        ticket = Ticket.resolve(self.sessions.server, project, task)
        view = self.sessions.lookup.resolve(ticket)
        return await asyncio.to_thread(self.read, ticket, view)
