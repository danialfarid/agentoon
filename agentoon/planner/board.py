from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from aiohttp import web

from agentoon.planner.services.derive import attach_derived
from agentoon.task_description import CalendarDate, Size


@dataclass(frozen=True)
class BoardItem:
    id: str
    title: str
    status: Literal["in_progress", "blocked", "backlog", "done", "design", "icebox"]
    parent_id: str | None = None
    effort: float | None = None
    impact: int | None = None
    priority_level: int | None = None
    eta_date: CalendarDate | None = None
    size: Size | None = None
    depends_on: str = ""
    summary: str = ""
    notes: str = ""
    tags: str = ""
    created_est: str = ""
    last_updated_est: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BoardSnapshot:
    items: list[BoardItem]
    context: dict[str, Any] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        rows = [asdict(card) for card in self.items]
        if len({card.id for card in self.items}) != len(rows):
            raise ValueError("Duplicate Planner item ID")
        attach_derived(rows, [])
        return {"items": rows, "context": self.context}


class BoardSource(Protocol):
    async def snapshot(self) -> BoardSnapshot: ...

    async def create_item(self, fields: dict[str, Any]) -> str: ...

    async def update_item(self, fields: dict[str, Any]) -> None: ...


class PlannerBoard:
    static = Path(__file__).with_name("static")
    slot = '<template id="planner-extension"></template>'

    def __init__(self, source: BoardSource, extension: Path) -> None:
        self.source = source
        self.extension = extension

    async def index(self, request: web.Request) -> web.Response:
        page = (self.static / "index.html").read_text(encoding="utf-8")
        if page.count(self.slot) != 1:
            raise RuntimeError("Missing Planner extension slot")
        html = page.replace(self.slot, self.extension.read_text(encoding="utf-8"))
        return web.Response(text=html, content_type="text/html")

    async def items(self, request: web.Request) -> web.Response:
        return web.json_response((await request.get("board_source", self.source).snapshot()).payload())

    @staticmethod
    async def fields(request: web.Request) -> dict[str, Any]:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text='{"error":"Expected a JSON object"}', content_type="application/json")
        return payload

    async def create(self, request: web.Request) -> web.Response:
        name = await request.get("board_source", self.source).create_item(await self.fields(request))
        return web.json_response({"id": name}, status=201)

    async def update(self, request: web.Request) -> web.Response:
        await request.get("board_source", self.source).update_item(await self.fields(request))
        return web.json_response({"ok": True})

    def mount(self, app: web.Application) -> None:
        app.router.add_get("/", self.index)
        app.router.add_static("/static/", self.static)
        app.router.add_get("/api/items", self.items)
        app.router.add_post("/api/items", self.create)
        app.router.add_patch("/api/items", self.update)

    def serve(self, app: web.Application, port: int) -> None:
        self.mount(app)
        web.run_app(app, host="127.0.0.1", port=port)
