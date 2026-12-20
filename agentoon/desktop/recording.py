from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from pathlib import Path

from fastapi import FastAPI, HTTPException

from agentoon.config import SETTINGS
from agentoon.desktop import core
from agentoon.desktop.sessions import Bindings as Sessions
from agentoon.desktop.usage import Bindings, TaskUsage, UsageLedger
from agentoon.desktop.watchdog import StallWatch
from agentoon.workspace import Workspace
from termdeck.config import TermdeckConfig


class ProjectRecorder:
    def __init__(self, app: FastAPI) -> None:
        self.usage: TaskUsage = app.state.agentoon_usage
        self.view = app.state.agentoon_conversation
        self.stalls = StallWatch(app.state.agentoon_requests)
        self.states: dict[tuple[str, str], tuple[object, ...]] = {}
        self.logger = logging.getLogger(__name__)

    def collect(self, ws: Workspace, slug: str) -> list[str]:
        if not ws.store:
            return []
        native = self.usage.native
        native.checkpoints = TermdeckConfig.DATA_DIR / "agentoon-usage-cache"
        changes = defaultdict(dict)
        conversations = []
        terminals = None
        for name, directory in ws.store.paths.items():
            key = str(ws.root), name
            path = Sessions.path_for_key(key)
            if not path.is_file():
                continue
            try:
                binding = Sessions.load(path)
                if not binding:
                    continue
                active = self.usage.server.manager._sessions.get(binding.current.session_id)
                state = (path.stat().st_mtime_ns, active.last_activity_at if active else None,
                         active.last_completed_at if active else None)
                if self.states.get(key) == state:
                    continue
                if terminals is None:
                    terminals = self.usage.terminals(slug)
                local = Bindings(ws)
                folder = ws.task(name)
                local.collect(folder, self.usage.usage_row(ws, folder), slug, terminals)
                entries = {}
                complete = True
                for thread, directories in local.sources.items():
                    measured = native.measure(thread, directories)
                    if "invalid_or_partial_record" in measured.issues:
                        complete = False
                    elif measured.samples:
                        entries[f"{thread.provider}:{thread.id}"] = UsageLedger.summary(thread, measured)
                if entries:
                    changes[directory][name] = entries
                if complete:
                    self.states[key] = state
                conversations.append(name)
            except (HTTPException, OSError, ValueError):
                self.logger.exception("Could not record usage for %s", name)
        for directory, updates in changes.items():
            UsageLedger.update(directory, updates)
        return conversations

    async def run(self) -> None:
        server = self.usage.server
        while True:
            if not server.access_control.read_only:
                for project in server.manager.registry.list_projects():
                    slug = project["name"]
                    if not (Path(project["root"]) / SETTINGS).is_file():
                        continue
                    try:
                        ws = await asyncio.to_thread(core.workspace, server, slug)
                        names = await asyncio.to_thread(self.collect, ws, slug)
                        for name in names:
                            try:
                                await self.view.get(slug, name)
                            except (HTTPException, ValueError, OSError):
                                self.logger.exception("Could not capture conversation for %s", name)
                        await self.stalls.check(ws, slug)
                    except (HTTPException, ValueError, OSError):
                        self.logger.exception("Could not record project %s", slug)
            await asyncio.sleep(10)
