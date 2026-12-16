import fcntl
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal
from uuid import uuid4

from pydantic import Field

from agentoon.completion import Completion
from agentoon.config import DESCRIPTION_LIMIT, Schema, Scope, Text
from agentoon.labels import TaskLabel
from agentoon.progress import Progress
from agentoon.task_description import DESCRIPTION, CalendarDate, Size, TaskDescription
from agentoon.workspace import GOAL, TASK_NAME, Workspace

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer


class Question(Schema):
    filename: ClassVar[str] = ".question.json"
    token: str
    question: Text = Field(max_length=1500)
    options: list[Text] = Field(max_length=8)
    recommendation: str
    blocking: bool
    answer: str = ""
    sending: bool = False

    @classmethod
    def load(cls, project: Workspace, folder: Path) -> "Question | None":
        path = folder / cls.filename
        return cls.model_validate_json(project.read(path)) if path.is_file() else None

    def save(self, folder: Path) -> None:
        Workspace.save(folder / self.filename, self.model_dump_json())


class WorkTools:
    def __init__(self, project: Workspace, folder: Path) -> None:
        self.project = project
        self.folder = folder
        self.kind, self.packages = project.task_ownership(folder)
        self.progress = Progress(folder)
        self.completion: Completion | None = None

    def finish_work(self, answer: str, memory: str = "", memory_updates: list[dict[str, object]] | None = None,
                    package_memory: dict[str, str] | None = None) -> str:
        if not self.completion:
            raise ValueError("Missing worker request")
        return self.completion.submit(self.project, self.folder, {
            "answer": answer, "memory": memory, "memory_updates": memory_updates or [],
            "package_memory": package_memory or {}})

    def submit_plan(self, children: list[dict[str, object]], memory: str = "",
                    memory_updates: list[dict[str, object]] | None = None,
                    package_memory: dict[str, str] | None = None) -> str:
        if not self.completion:
            raise ValueError("Missing worker request")
        return self.completion.submit(self.project, self.folder, {
            "children": children, "memory": memory, "memory_updates": memory_updates or [],
            "package_memory": package_memory or {}})

    def ask_user(self, question: str, options: list[str] | None = None, recommendation: str = "",
                 blocking: bool = True) -> str:
        request = Question(token=uuid4().hex, question=question, options=options or [],
                           recommendation=recommendation, blocking=blocking)
        if self.completion:
            _, round_number = self.completion.active(self.project, self.folder)
            self.completion.publish(self.project, self.folder, round_number, {"question": request.model_dump_json()})
        else:
            target = self.project.checked(self.folder.relative_to(self.project.root) / Question.filename)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.folder) as stage:
                stage.write(request.model_dump_json())
                stage.flush()
                try:
                    os.link(stage.name, target)
                except FileExistsError as error:
                    raise ValueError("An unanswered question already exists") from error
        return "End this turn and await the user's answer." if blocking else "Continue independent work."

    def update_work(self, status: str = "", memory: list[str] | None = None,
                    scope: Literal["task", "domain"] = "task", points: float | None = None,
                    impact: int | None = None, size: Size | None = None, eta_date: CalendarDate | None = None) -> str:
        if scope == "domain" and self.kind != "domain":
            raise ValueError("Domain notes require an owning domain worker")
        if not (self.folder / GOAL).is_file():
            raise ValueError("Expected a task")
        if points is not None or impact is not None or size is not None or eta_date is not None:
            self.estimate(points, impact, size=size, eta_date=eta_date, fill_only=True)
        if memory:
            owner = self.project.package(self.packages[0]) if scope == "domain" else self.folder
            self.project.append_memory(owner, "\n".join("- " + note.strip().removeprefix("- ")
                                                         for note in memory if note.strip()))
        if status:
            self.progress.report_milestone(status)
        return "ok"

    def estimate(self, points: float | None, impact: int | None, *, fill_only: bool,
                 size: Size | None = None, eta_date: CalendarDate | None = None,
                 specified: set[str] | None = None) -> None:
        with self.project.checked(self.folder.relative_to(self.project.root) / ".state.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current, body = self.project.task_description(self.folder)
            if not current:
                current = TaskDescription(status="auto")
            fields = current.model_dump()
            for key, value in (("points", points), ("impact", impact), ("size", size), ("eta_date", eta_date)):
                if specified is not None and key not in specified:
                    continue
                if fill_only and key == "size" and fields["points"] is not None:
                    continue
                if fill_only and key == "points" and fields["size"] is not None:
                    continue
                if not fill_only or (fields[key] is None and value is not None):
                    fields[key] = value
            updated = TaskDescription.model_validate(fields)
            if updated != current:
                self.project.save_task_description(self.folder, updated, body)

    def create_subtask(self, name: str, description: str, goal: str, points: float | None = None,
                       impact: int | None = None, size: Size | None = None, eta_date: CalendarDate | None = None) -> str:
        if self.kind not in {"task", "domain"} or not TASK_NAME.fullmatch(name):
            raise ValueError("Use a task or domain parent and a single subtask name")
        TaskLabel.validate_child(name, description)
        if len(description) > DESCRIPTION_LIMIT:
            raise ValueError("Shorten the subtask description")
        folder = self.project.checked(self.folder.relative_to(self.project.root) / name)
        estimates = {key: value for key, value in {"points": points, "impact": impact, "size": size, "eta_date": eta_date}.items() if value is not None}
        metadata = TaskDescription.model_validate({"status": "backlog", **estimates})
        self.project.create_scope(folder, Scope(kind="task", description=description, packages=[]),
                                  goal, plan=metadata)
        return self.project.task_name(folder)

    def register(self, server: "MCPServer", interactive: bool, completion: str | None = None) -> None:
        if completion is not None:
            if not interactive:
                raise ValueError("Completion needs an interactive worker")
            self.completion = Completion.model_validate_json(completion)
            self.completion.path(self.project, self.folder)
            server.tool(description="Submit the final answer and optional notes once.")(self.finish_work)
            depth = len(self.folder.relative_to(self.project.top_task(self.folder)).parts)
            if self.kind in {"task", "domain"} and not self.completion.final and depth < self.project.config.max_depth:
                server.tool(description="Submit a validated delegation plan instead of an answer.")(self.submit_plan)
        server.tool(description="Append notes, report a short milestone or fill missing size and impact (1–5).")(
            self.update_work)
        if self.kind in {"task", "domain"}:
            server.tool(description="Create a planned subtask with size and impact (1–5). No launch.")(
                self.create_subtask)
        if interactive:
            server.tool(description="Request a decision in the task board. One outstanding question per agent.")(
                self.ask_user)
