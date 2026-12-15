import os
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse

from aiohttp import ClientError, ClientSession

from agentoon.config import Scope
from agentoon.workspace import Workspace


class Deck:
    def __init__(self, root: Path, port: int | None = None, *, full_access: bool = False) -> None:
        self.full_access = full_access
        self.root = root.resolve()
        active_port = urlparse(os.environ.get("TERMDECK_SESSION_URL", "")).port
        self.port = port or active_port or int(os.environ.get("TERMDECK_PORT", "8530"))
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = os.environ.get("TERMDECK_SESSION_ID", "")
        self.scope: dict[str, str] = {}

    async def request(self, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            async with ClientSession() as client, client.request(
                "GET" if payload is None else "POST", self.url + "/api/" + path, json=payload,
            ) as response:
                if not response.ok:
                    raise RuntimeError(f"TermDeck {path}: {response.status} {await response.text()}")
                return await response.json()
        except (ClientError, TimeoutError) as error:
            raise RuntimeError(f"Cannot reach TermDeck at {self.url}: {error}") from error

    async def register(self) -> str:
        project = await self.request("projects", {"root": str(self.root)})
        return f"{self.url}/p/{quote(project['name'], safe='')}"

    async def connect(self) -> str:
        if not self.session.isalnum():
            raise ValueError("Start a task from the TermDeck project menu")
        record = await self.request(f"sessions/{self.session}")
        self.scope = {"project": record["project"], "worktree_id": record["worktree_id"] or "root"}
        return record["description"]

    async def start(self, workspace: Workspace, task: Path, scope: Scope) -> None:
        goal = await self.connect()
        workspace.create_scope(task, scope, goal)
        await self.request("terminal-groups?" + urlencode(self.scope), {
            "group_id": f"agentoon-{self.session}", "name": task.name,
            "session_ids": [self.session], "anchor_token": f"session:{self.session}",
        })
        print(f"{task.name} · {goal}", flush=True)
