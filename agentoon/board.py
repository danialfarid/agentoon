import asyncio
import fcntl
import hashlib
import json
import re
import shlex
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlencode

from aiohttp import web
from pydantic import Field

from agentoon.activity import Activity
from agentoon.code_tools import CodeTools
from agentoon.completion import Completion
from agentoon.config import CONFIG, Config, DESCRIPTION_LIMIT, RequestPermission, Schema, Scope, Text
from agentoon.deck import Deck
from agentoon.digestion import Digester
from agentoon.coordinator import Coordinator
from agentoon.instructions import Instructions
from agentoon.planner.board import BoardSnapshot, PlannerBoard
from agentoon.planner_tasks import PlannerTasks
from agentoon.project_map import ProjectMap
from agentoon.task_description import DESCRIPTION, TICKET, CalendarDate, Size, TaskDescription
from agentoon.work_tools import Question, WorkTools
from agentoon.workspace import GOAL, KNOWLEDGE, LEGACY_NAMES, REQUESTER, REQUESTS, TASK_NAME, Workspace


class BoardAction(Schema):
    permission: RequestPermission | None = None
    action: Literal["create", "estimate", "start", "answer"]
    name: Text
    owner: Text = "."
    parent: str = ""
    description: str = Field(default="", max_length=DESCRIPTION_LIMIT)
    goal: str = ""
    points: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    impact: int | None = Field(default=None, ge=1, le=5)
    priority: int | None = Field(default=None, ge=1, le=5)
    size: Size | None = None
    eta_date: CalendarDate | None = None
    status: Literal["active", "backlog"] = "backlog"
    model: str = ""
    effort: str = ""
    token: str = ""
    answer: str = ""


class AgentHistoryRequest(Schema):
    name: str = Field(min_length=1)
    before: int | None = Field(default=None, ge=0, le=9007199254740991)


class BoardPreferences(Schema):
    sort: Literal["priority", "ei", "active", "created", "manual"] = "priority"
    reorderMode: bool = False
    manualOrder: dict[Text, Annotated[int, Field(ge=0)]] = Field(default_factory=dict)
    activeOnly: list[Text] = Field(default_factory=list)


class Board:
    static = Path(__file__).with_name("static")

    def __init__(self, project: Workspace, termdeck_port: int | None = None) -> None:
        self.project = project
        self.deck = Deck(project.root, termdeck_port)
        self.project.termdeck_port = self.deck.port
        self.pending_actions: set[tuple[Path, str]] = set()
        self.relays = AsyncExitStack()
        self.registration_name = ""
        self.request_projects: dict[str, Path] | None = None

    async def registered_projects(self) -> dict[str, Path]:
        async with asyncio.timeout(8):
            entries = await self.deck.request("projects")
        names: dict[str, list[Path]] = {}
        for entry in entries:
            name, root = entry.get("name"), entry.get("root")
            if not isinstance(name, str) or not name or not isinstance(root, str):
                continue
            names.setdefault(name, []).append(Path(root))
        valid: dict[str, Path] = {}
        for name, roots in names.items():
            if len(roots) != 1 or not roots[0].is_absolute():
                continue
            try:
                root = roots[0].resolve(strict=True)
                config = Config.path(root)
                if config.is_symlink() or not config.is_file():
                    continue
                Workspace(root, termdeck_port=self.deck.port)
                valid[name] = root
            except (OSError, ValueError, RuntimeError):
                continue
        return valid

    async def terminals(self, projects: dict[str, Path] | None = None) -> dict[str, object]:
        if projects is None:
            projects = self.request_projects if self.request_projects is not None else await self.registered_projects()
        matches = [name for name, root in projects.items() if root == self.project.root]
        project = self.registration_name or (matches[0] if len(matches) == 1 else "")
        if not project:
            return {"online": True, "links": {}, "groups": {}, "running": []}
        query = urlencode({"project": project, "worktree_id": "root"})
        sessions, layout = await asyncio.gather(
            self.deck.request("sessions?" + query), self.deck.request("terminal-groups?" + query)
        )
        links = {item["session_id"]: self.deck.url + "/p/" + quote(project, safe="") + "?t=" + item["session_id"]
                 for item in sessions}
        groups = {re.sub(r"[^a-zA-Z0-9_-]+", "-", group["name"]).strip("-"): group["id"].removeprefix("agentoon-") for group in layout["terminal_groups"]
                  if group["id"].startswith("agentoon-") and group["id"][9:] in links}
        running = [item["session_id"] for item in sessions
                   if item.get("running") is True and item.get("dormant") is False]
        counts: dict[str, int] = {}
        for item in sessions:
            session = item["session_id"]
            counts[session] = counts.get(session, 0) + 1
        observations = {item["session_id"]: {key: item.get(key) for key in
                        ("running", "dormant", "processing", "processing_since", "needs_attention")}
                        for item in sessions if item.get("project") == project
                        and item.get("worktree_id") == "root" and counts[item["session_id"]] == 1}
        return {"online": True, "links": links, "groups": groups, "running": running,
                "_observations": observations}

    async def terminal_snapshot(self, projects: dict[str, Path]) -> dict[str, object]:
        try:
            async with asyncio.timeout(8):
                return await self.terminals(projects)
        except (RuntimeError, TimeoutError) as error:
            return {"online": False, "error": str(error), "links": {}, "groups": {}, "running": []}

    async def snapshot(self) -> BoardSnapshot:
        registry_error = ""
        try:
            projects = self.request_projects if self.request_projects is not None else await self.registered_projects()
        except (RuntimeError, TimeoutError) as error:
            registry_error = str(error) or "TermDeck project lookup timed out"
            projects = {}
        terminals, items, domains, preferences = await asyncio.gather(
            self.terminal_snapshot(projects), asyncio.to_thread(PlannerTasks(self.project).items),
            asyncio.to_thread(self.domains), asyncio.to_thread(self.preferences)
        )
        observations = terminals.pop("_observations", {})
        await asyncio.to_thread(self.enrich_activity, items, observations)
        terminals["url"] = self.deck.url
        if registry_error:
            terminals.update({"online": False, "error": registry_error})
        matches = [name for name, root in projects.items() if root == self.project.root]
        registration = self.registration_name or (matches[0] if len(matches) == 1 else "")
        return BoardSnapshot(items, {"project": registration or self.project.root.name, "registration": registration,
                                     "storage_scope": hashlib.sha256(str(self.project.root).encode()).hexdigest(),
                                     "projects": sorted(projects), "domains": domains, "deck": terminals,
                                     "board_settings": preferences.model_dump()})

    def preferences(self) -> BoardPreferences:
        path = self.project.checked(Path(".agentoon/board.json"))
        if not path.exists():
            return BoardPreferences()
        return BoardPreferences.model_validate_json(path.read_text(encoding="utf-8"))

    def merge_preferences(self, changes: dict[str, Any]) -> BoardPreferences:
        directory = self.project.checked(Path(".agentoon"))
        directory.mkdir(exist_ok=True)
        lock = self.project.checked(Path(".agentoon/board.lock"))
        with lock.open("a") as output:
            fcntl.flock(output, fcntl.LOCK_EX)
            values = self.preferences().model_dump()
            values.update(changes)
            updated = BoardPreferences.model_validate(values)
            self.project.save(self.project.checked(Path(".agentoon/board.json")), updated.model_dump_json())
            return updated

    async def board_settings(self, request: web.Request) -> web.Response:
        changes = await request.json()
        if not isinstance(changes, dict) or not changes:
            raise ValueError("Expected board settings changes")
        result = await asyncio.to_thread(self.merge_preferences, changes)
        return web.json_response(result.model_dump())

    def enrich_activity(self, items: list[Any], observations: dict[str, Any]) -> None:
        bindings: dict[str, int] = {}
        for item in items:
            session = item.extra.get("agent_terminal") or item.extra.get("coordinator")
            if isinstance(session, str):
                bindings[session] = bindings.get(session, 0) + 1
        now = time.time()
        for item in items:
            session = item.extra.get("agent_terminal") or item.extra.get("coordinator")
            state = observations.get(session, {}) if isinstance(session, str) and bindings.get(session) == 1 else {}
            live = state.get("running") is True and state.get("dormant") is False
            item.extra["is_live"] = False
            try:
                folder = self.project.task(item.id)
                processing = (live and state.get("processing") is True and state.get("needs_attention") is False
                              and item.status != "blocked")
                runtime = self.project.runtime(folder, create=processing)
                if processing:
                    question = self.project.checked((runtime / Question.filename).relative_to(self.project.root))
                    progress = self.project.checked((folder / ".progress").relative_to(self.project.root))
                    if question.exists():
                        pending = Question.load(self.project, folder)
                        processing = not (pending and pending.blocking and not pending.answer)
                    if progress.is_file() and Activity.waiting.fullmatch(self.project.read(progress).strip()):
                        processing = False
                item.extra["is_live"] = processing
                item.extra["active_seconds"] = Activity(runtime).observe(session if processing else "",
                                                                       state.get("processing_since"), now)
            except (OSError, ValueError, UnicodeError):
                item.extra["active_seconds"] = None

    def domains(self) -> list[str]:
        markers = {CONFIG, KNOWLEDGE, LEGACY_NAMES[KNOWLEDGE]}
        domains = [str(folder.relative_to(self.project.root))
                   for folder, files in self.project.folders(include_requests=False)
                   if folder != self.project.root and markers.intersection(files) and not self.project.task_base(folder)
                   and folder.resolve() == folder and self.project.domain_marker(folder)]
        for sibling in self.project.config.tools.sibling_sources:
            try:
                self.project.source_root("@" + sibling)
            except (OSError, ValueError):
                continue
            domains.append("@" + sibling)
        return sorted(domains)

    async def create_item(self, fields: dict[str, Any]) -> str:
        if "priority_level" in fields:
            if "priority" in fields:
                raise ValueError("Specify priority only once")
            fields = {**fields, "priority": fields["priority_level"]}
            del fields["priority_level"]
        values = {"impact": 3, "priority": 3, **fields, "action": "create"}
        automatic = "name" not in values
        if automatic:
            slug = re.sub(r"[^a-z0-9]+", "-", str(values.get("description", "")).lower()).strip("-")[:64].rstrip("-")
            values["name"] = slug if slug and slug not in {"tasks", "archive"} else "task"
        action = BoardAction.model_validate(values)
        if not action.goal.strip():
            action.goal = action.description
        for number in range(1, 10001):
            suffix = "" if number == 1 else f"-{number}"
            candidate = action.model_copy(update={"name": action.name[:64-len(suffix)].rstrip("-") + suffix}) if automatic else action
            try:
                return self.project.task_name(self.create(candidate))
            except FileExistsError as error:
                if not automatic or (error.filename is None and str(error) != "An archived task already has this name"):
                    raise
                if error.filename is not None and Path(error.filename).name != candidate.name:
                    raise
        raise ValueError("Could not find an available task slug")

    async def update_item(self, fields: dict[str, Any]) -> None:
        await asyncio.to_thread(PlannerTasks(self.project).update, fields)

    async def settings(self, request: web.Request) -> web.Response:
        directory = await asyncio.to_thread(self.project.directory, self.project.root)
        models = directory["available"]
        latest = directory["latest"]
        if name := request.query.get("task"):
            from agentoon.model_catalog import latest_by_family

            folder = self.project.task(name)
            scope = self.project.task_scope(folder) if self.project.record(folder) or (folder / CONFIG).is_file() else Scope()
            agents = self.project.task_settings(folder, scope)[2]
            models = {model: efforts for model, efforts in models.items()
                      if self.project.config.fresh_allowed(model, agents, directory["available"])}
            latest = latest_by_family(models)
        return web.json_response({"models": models, "latest": latest, "owners": [".", *directory["domains"]]})

    async def history(self, request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(Digester(self.project).statistics))

    async def agent_history(self, request: web.Request) -> web.Response:
        try:
            fields = await request.json()
            payload = AgentHistoryRequest.model_validate(fields)
            if fields.get("name") != payload.name:
                raise ValueError("Noncanonical task")
            folder = self.project.task(payload.name)
            if self.project.task_name(folder) != payload.name:
                raise ValueError("Noncanonical task")
            self.task_kind(self.project, folder)
            receipt = await asyncio.to_thread(PlannerTasks(self.project).agent_receipt, folder)
            if not receipt or receipt[0] != "history":
                raise ValueError("No saved agent history")
            from termdeck.transcript_service import TranscriptService

            page = await asyncio.to_thread(TranscriptService().history_page, receipt[1], str(self.project.root),
                                           receipt[2], before=payload.before)
            return web.json_response({key: page[key] for key in ("turns", "before", "has_more")})
        except (ValueError, OSError, RuntimeError, KeyError, ImportError):
            return web.json_response({"error": "Agent history is unavailable"}, status=400)

    async def chat(self, request: web.Request) -> web.Response:
        from agentoon.chat import TaskChatService

        data = await request.json()
        if not isinstance(data, dict) or not isinstance(data.get("name"), str):
            raise ValueError("Expected a task name")
        service = TaskChatService(self)
        if request.path == "/chat/read":
            return web.json_response(await service.read(data["name"]))
        if request.path == "/chat/send":
            for key in ("text", "model", "effort", "binding"):
                if not isinstance(data.get(key, ""), str):
                    raise ValueError("Invalid chat field")
            return web.json_response(await service.send(data["name"], data.get("text", ""),
                                                        data.get("model", ""), data.get("effort", ""), data.get("binding", "")))
        token = data.get("token")
        if not isinstance(token, str):
            raise ValueError("Invalid chat receipt")
        if request.path == "/chat/clear":
            service.clear_unconfirmed(data["name"], token)
            return web.json_response({"ok": True})
        return web.json_response(await service.poll(data["name"], token))

    @staticmethod
    def task_kind(project: Workspace, folder: Path) -> tuple[str, bool]:
        project.checked(folder.relative_to(project.root))
        if row := project.record(folder):
            return row.scope.kind or "task", False
        if not folder.is_dir():
            raise ValueError("Unknown task")
        for name in (GOAL, TICKET, CONFIG):
            project.checked((folder / name).relative_to(project.root))
        if not (folder / TICKET).exists():
            project.checked((folder / DESCRIPTION).relative_to(project.root))
        goal = folder / GOAL
        plan, body = project.task_description(folder)
        desc_only = not goal.is_file()
        if desc_only:
            if not plan or not plan.title or not plan.sections(body)[0].strip():
                raise ValueError("Expected a titled task with a nonempty brief")
            local = project.task_scope(folder) if (folder / CONFIG).is_file() else Scope()
            kind = local.kind or "task"
        else:
            if not project.read(goal):
                raise ValueError("Empty task assignment")
            kind = project.task_ownership(folder)[0]
        return kind, desc_only

    @staticmethod
    def prepare_launch(project: Workspace, folder: Path) -> None:
        kind, desc_only = Board.task_kind(project, folder)
        if not desc_only:
            return
        if kind != "task":
            raise ValueError("Only coordinator plans can be launched without an assignment")
        config = folder / CONFIG
        if config.is_file():
            if project.task_scope(folder).kind is None:
                project.save(config, 'kind = "task"\n' + project.read(config) + "\n")
        else:
            with config.open("x", encoding="utf-8") as output:
                output.write('kind = "task"\n')
        goal = project.context(folder).goal
        with (folder / GOAL).open("x", encoding="utf-8") as output:
            output.write(goal.strip() + "\n")

    def create(self, action: BoardAction) -> Path:
        if not TASK_NAME.fullmatch(action.name) or action.name.lower() in {"archive", "tasks"}:
            raise ValueError("Choose a single task slug")
        if not action.description or not action.description.isprintable() or not action.goal:
            raise ValueError("Enter a one-line title and requirements")
        if action.owner != "." and action.owner not in self.domains():
            raise ValueError("Select a registered domain")
        if action.parent:
            parent = self.project.task(action.parent)
            if self.task_kind(self.project, parent)[0] not in {"domain", "task"}:
                raise ValueError("Choose a task or domain parent")
            owner = self.project.task_owner(parent) if action.owner == "." else (
                self.project.root if action.owner.startswith("@") else self.project.package(action.owner))
            folder = self.project.checked(owner.relative_to(self.project.root) / REQUESTS / action.name)
        else:
            owner = self.project.root if action.owner.startswith("@") else self.project.package(action.owner)
            if not self.project.domain_marker(owner):
                raise ValueError("Select a registered domain")
            folder = self.project.checked(owner.relative_to(self.project.root) / REQUESTS / action.name)
        fields = {key: getattr(action, key) for key in ("points", "impact", "priority", "size", "eta_date")
                  if key in action.model_fields_set}
        plan = TaskDescription.model_validate({"status": action.status, **fields})
        packages = [action.owner] if action.owner != "." and (action.parent or action.owner.startswith("@")) else None
        self.project.create_scope(folder, Scope(kind="task", packages=packages, description=action.description,
                                                permission=action.permission),
                                  action.goal, plan=plan, manual_board_task=True, requester=action.parent or None)
        if action.parent and not self.project.store:
            self.project.save(folder / REQUESTER, action.parent)
        return folder

    async def start(self, folder: Path, action: BoardAction) -> dict[str, str]:
        kind, desc_only = self.task_kind(self.project, folder)
        if kind != "task" or (folder / ".run.json").exists():
            raise ValueError("Only interactive coordinator tasks can be launched here")
        if (ProjectMap.running(folder) or ProjectMap.archiving(self.project.top_task(folder))
                or (folder / Question.filename).exists()):
            raise ValueError("This task has active work or a pending question")
        local = self.project.task_scope(folder) if self.project.record(folder) or (folder / CONFIG).is_file() else Scope()
        scope = local.model_copy(update={"kind": "task" if desc_only else local.kind,
                                         "model": action.model, "effort": action.effort})
        assignment = await asyncio.to_thread(self.project.validate_choice, folder, scope)
        route = assignment.route
        name = self.project.task_name(folder)
        terminals = await self.terminals()
        link = folder / ".coordinator.json"
        if link.exists() and json.loads(self.project.read(link))["session_id"] in terminals["links"]:
            raise ValueError("Open the existing coordinator")
        project = self.registration_name or (await self.deck.request("projects", {"root": str(self.project.root)}))["name"]
        title = self.project.description(folder) or folder.name
        tools = CodeTools(self.project.root, self.project.config.tools, False, False, operations_only=True)
        tools.add_role_integrations("task")
        tools.add_operations(self.project.root, name, False)
        tools.servers["agentoon_ops"]["args"].append("--interactive")
        if desc_only:
            self.prepare_launch(self.project, folder)
        goal = self.project.context(folder, include_ticket_requirements=False).goal
        plan, body = self.project.task_description(folder)
        request = Instructions.join(goal, plan.sections(body)[1] if plan else "")
        permission = "workspace-write" if route.provider == "codex" else "accept-edits"
        proxy = await Coordinator.external(self.project, folder, route.provider, self.relays, permission)
        session = await self.deck.request("sessions", {
            "project": project, "worktree_id": "root", "cwd": str(self.project.root), "title": title,
            "description": goal, "model": route.provider, "model_name": route.name + " " + route.effort,
            "additional_args": shlex.join([*tools.arguments(route.provider), *proxy]),
            "permission": permission,
        })
        sid = session["session_id"]
        self.project.save(link, json.dumps({"session_id": sid}))
        self.project.mark(folder, "active")
        await self.deck.request("terminal-groups?" + urlencode({"project": project, "worktree_id": "root"}), {
            "group_id": "agentoon-" + sid, "name": folder.name, "session_ids": [sid], "anchor_token": "session:" + sid,
        })
        await self.send(sid, request)
        return {"session": sid}

    async def send(self, session: str, text: str) -> None:
        if not session.isalnum():
            raise ValueError("Invalid TermDeck session")
        response = await self.deck.request(f"sessions/{session}/prompt", {"text": text})
        if response.get("prompt_submitted") is False or response.get("delivery") in {"failed", "unconfirmed"}:
            raise RuntimeError("Check delivery in the terminal before retrying")

    async def answer(self, task: Path, action: BoardAction) -> None:
        with Completion.question_guard(self.project, task):
            question = self.legacy_question(task, action)
            if ProjectMap(self.project).pending_session(task):
                question.answer = action.answer
                question.save(task)
                return
            link = task / ".coordinator.json"
            if not link.is_file():
                raise ValueError("Waiting for the worker to connect")
            sid = json.loads(self.project.read(link))["session_id"]
        if sid not in (await self.terminals())["links"]:
            raise ValueError("Coordinator is offline")
        with Completion.question_guard(self.project, task):
            question = self.legacy_question(task, action)
            question.sending = True
            question.save(task)
        await self.send(sid, f"User answer to {question.question}\n{action.answer}")
        with Completion.question_guard(self.project, task):
            current = Question.load(self.project, task)
            if current and current.number is None and current.token == question.token:
                (task / Question.filename).unlink()

    def legacy_question(self, task: Path, action: BoardAction) -> Question:
        question = Question.load(self.project, task)
        if question and question.number is not None:
            raise ValueError("Answer numbered questions in the Agentoon desktop Questions inbox.")
        if not action.answer or not question or question.token != action.token or question.answer or question.sending:
            raise ValueError("Question changed or already answered. Refresh the board.")
        return question

    async def act(self, request: web.Request) -> web.Response:
        action = BoardAction.model_validate(await request.json())
        if action.action == "create":
            return web.json_response({"name": self.project.task_name(self.create(action))})
        folder = self.project.task(action.name)
        self.task_kind(self.project, folder)
        key = (folder, action.action)
        if key in self.pending_actions:
            raise ValueError("This request is already in progress")
        self.pending_actions.add(key)
        try:
            if action.action == "start":
                return web.json_response(await self.start(folder, action))
            if action.action == "estimate":
                WorkTools(self.project, folder).estimate(action.points, action.impact, size=action.size,
                                                         eta_date=action.eta_date, fill_only=False,
                                                         specified=action.model_fields_set)
            else:
                await self.answer(folder, action)
            return web.json_response({"ok": True})
        finally:
            self.pending_actions.remove(key)

    async def asset(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(self.static / request.path.strip("/"))

    async def pick_project(self, request: web.Request) -> web.Response:
        if await request.json() != {}:
            raise ValueError("Project picker expects an empty JSON object")
        key = (Path("/"), "pick-project")
        if key in self.pending_actions:
            raise ValueError("Project picker is already open")
        self.pending_actions.add(key)
        try:
            result = await self.deck.request("projects/pick-folder", {})
            if not isinstance(result, dict):
                raise ValueError("TermDeck returned an invalid picker response")
            if result.get("cancelled") is True:
                return web.json_response({"cancelled": True})
            project = result.get("project")
            if result.get("cancelled") is not False or not isinstance(project, dict):
                raise ValueError("TermDeck did not return a registered project")
            name, root = project.get("name"), project.get("root")
            if not isinstance(name, str) or not isinstance(root, str) or not Path(root).is_absolute():
                raise ValueError("TermDeck returned an invalid project")
            projects = await self.registered_projects()
            if name not in projects or Path(root).resolve(strict=True) != projects[name]:
                raise ValueError("Selected project is not a configured Agentoon project")
            return web.json_response({"cancelled": False, "name": name})
        finally:
            self.pending_actions.remove(key)

    @web.middleware
    async def guard(self, request: web.Request, handler: Any) -> web.StreamResponse:
        port = request.transport.get_extra_info("sockname")[1]
        if request.host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            raise web.HTTPForbidden()
        if request.method in {"POST", "PATCH"} and (request.headers.get("Origin") != "http://" + request.host
                                         or request.content_type != "application/json"):
            raise web.HTTPForbidden()
        try:
            methods = {"/api/items": {"GET", "HEAD", "POST", "PATCH"}, "/act": {"POST"},
                       "/settings": {"GET", "HEAD"}, "/history": {"GET", "HEAD"}, "/agent-history": {"POST"}, "/pick-project": {"POST"}, "/board-settings": {"PATCH"},
                       "/chat/read": {"POST"}, "/chat/send": {"POST"}, "/chat/poll": {"POST"}, "/chat/clear": {"POST"}}
            if request.method in methods.get(request.path, set()) and "project" in request.query:
                choices = request.query.getall("project")
                if len(choices) != 1 or not choices[0]:
                    raise ValueError("Invalid project selection")
                projects = await self.registered_projects()
                if choices[0] not in projects:
                    raise ValueError("Project selection is unavailable or unregistered")
                selected = Board(Workspace(projects[choices[0]], termdeck_port=self.deck.port), self.deck.port)
                selected.registration_name = choices[0]
                selected.request_projects = projects
                selected.pending_actions = self.pending_actions
                selected.relays = self.relays
                request["board_source"] = selected
                if request.path != "/api/items":
                    handler = {"/act": selected.act, "/settings": selected.settings,
                               "/history": selected.history, "/agent-history": selected.agent_history,
                               "/pick-project": selected.pick_project, "/board-settings": selected.board_settings,
                               "/chat/read": selected.chat, "/chat/send": selected.chat, "/chat/poll": selected.chat,
                               "/chat/clear": selected.chat}[request.path]
            response = await handler(request)
        except (OSError, ValueError, RuntimeError, TimeoutError) as error:
            return web.json_response({"error": str(error)}, status=400)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            f"frame-src {self.deck.url}; frame-ancestors 'none'; base-uri 'none'")
        return response

    async def close_relays(self, app: web.Application) -> None:
        await self.relays.aclose()

    def serve(self, port: int) -> None:
        app = web.Application(middlewares=[self.guard], client_max_size=128 * 1024)
        app.on_cleanup.append(self.close_relays)
        for path in ("/board.css", "/board.js", "/chat.css", "/chat.js"):
            app.router.add_get(path, self.asset)
        app.router.add_get("/settings", self.settings)
        app.router.add_get("/history", self.history)
        app.router.add_post("/agent-history", self.agent_history)
        for path in ("/chat/read", "/chat/send", "/chat/poll", "/chat/clear"):
            app.router.add_post(path, self.chat)
        app.router.add_post("/pick-project", self.pick_project)
        app.router.add_patch("/board-settings", self.board_settings)
        app.router.add_post("/act", self.act)
        PlannerBoard(self, self.static / "index.html").serve(app, port)
