import fcntl
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Literal
from zoneinfo import ZoneInfo

from pydantic import ConfigDict, Field

from agentoon.activity import Activity
from agentoon.config import DESCRIPTION_LIMIT, Schema, Text
from agentoon.planner.board import BoardItem
from agentoon.progress import Progress
from agentoon.project_map import ProjectMap
from agentoon.task_description import COMPLETION_NOTE_LIMIT, DESCRIPTION, TICKET, CalendarDate, Size, TaskDescription
from agentoon.work_tools import Question
from agentoon.workspace import GOAL, KNOWLEDGE, Workspace


class CardChange(Schema):
    id: Text
    title: Text | None = Field(default=None, max_length=DESCRIPTION_LIMIT)
    priority_level: int | None = Field(default=None, ge=1, le=5)
    effort: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    impact: int | None = Field(default=None, ge=1, le=5)
    eta_date: CalendarDate | None = None
    size: Size | None = None
    status: Literal["in_progress", "blocked", "backlog"] | None = None
    blocked_reason: Text | None = Field(default=None, max_length=COMPLETION_NOTE_LIMIT)


class DescriptionChange(Schema):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=False)
    id: Text
    field: Literal["summary", "notes"]
    previous: str
    markdown: str


class BoardProjectMap(ProjectMap):
    def __init__(self, tasks: "PlannerTasks") -> None:
        super().__init__(tasks.project)
        self.tasks_source = tasks

    def pending_session(self, folder: Path) -> str | None:
        return self.tasks_source.agent_receipts(folder)[1]


class PlannerTasks:
    statuses: ClassVar[dict[str, str]] = {"active": "in_progress", "blocked": "blocked", "backlog": "backlog",
                "done": "done", "pending": "blocked", "unknown": "backlog"}
    fields: ClassVar[dict[str, str]] = {"effort": "points", "priority_level": "priority", "impact": "impact", "eta_date": "eta_date", "size": "size"}

    def __init__(self, project: Workspace) -> None:
        self.project = project
        self.receipt_cache: dict[Path, tuple[tuple[str, str, str] | None, str | None]] | None = None

    def agent_receipt(self, folder: Path) -> tuple[str, str, str] | None:
        return self.agent_receipts(folder)[0]

    def agent_receipts(self, folder: Path) -> tuple[tuple[str, str, str] | None, str | None]:
        if self.receipt_cache is not None and folder in self.receipt_cache:
            return self.receipt_cache[folder]
        self.project.checked(folder.relative_to(self.project.root))
        folders = [folder]
        turns = folder / ".turns"
        if turns.is_dir() and not turns.is_symlink():
            folders.extend(path for path in turns.iterdir() if path.is_dir() and not path.is_symlink())
        saved: list[tuple[int, str, tuple[str, str, str]]] = []
        pending: list[tuple[int, str, str]] = []
        names = (".termdeck.json", ".plan.json.agent.json", ".follow-up.json.agent.json", ".final.agent.json")
        for state in folders:
            for name in names:
                if name == ".termdeck.json" and state != folder and (
                    (state / "result.json").exists() or (state / "result.json").is_symlink()
                ):
                    continue
                path = state / name
                try:
                    self.project.checked(path.relative_to(self.project.root))
                    if path.is_symlink() or not path.is_file():
                        continue
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        continue
                    session = data.get("session_id" if name == ".termdeck.json" else "agent_session_id")
                    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", session):
                        continue
                    key = (path.stat().st_mtime_ns, str(path.relative_to(folder)))
                    if name == ".termdeck.json":
                        pending.append((*key, session))
                    else:
                        route = data.get("route")
                        provider = route.get("provider") if isinstance(route, dict) else None
                        if not isinstance(provider, str) or provider not in {"codex", "claude"}:
                            continue
                        saved.append((*key, ("history", provider, session)))
                except (OSError, ValueError, UnicodeError):
                    continue
        result = (max(saved, default=(0, "", None))[2], max(pending, default=(0, "", None))[2])
        if self.receipt_cache is not None:
            self.receipt_cache[folder] = result
        return result

    def items(self) -> list[BoardItem]:
        cards: list[BoardItem] = []
        self.receipt_cache = {}
        try:
            for root in BoardProjectMap(self).tasks(None):
                self.add_tree(cards, root, None, root["working_agents"])
        finally:
            self.receipt_cache = None
        return cards

    @staticmethod
    def timestamp(seconds: float) -> str:
        return datetime.fromtimestamp(seconds, ZoneInfo("America/New_York")).isoformat(timespec="seconds")

    def add_tree(self, cards: list[BoardItem], row: dict[str, Any], parent: str | None,
                 agents: list[dict[str, Any]]) -> None:
        name = row["name"]
        folder = self.project.task(name)
        if record := self.project.record(folder):
            created, updated, legacy_goal = record.created, record.modified, record.goal
        else:
            ticket = self.project.ticket_file(folder)
            source = folder / GOAL if (folder / GOAL).is_file() else ticket if ticket.is_file() else folder / DESCRIPTION
            goal = source.stat()
            legacy_goal = self.project.read(folder / GOAL) if (folder / GOAL).is_file() else ""
            canonical = ticket if ticket.is_file() else folder / DESCRIPTION
            updated = max(path.stat().st_mtime for path in (folder / GOAL, canonical,
                          folder / Progress.filename, self.project.memory_path(folder, KNOWLEDGE), folder / "result.json")
                          if path.is_file() and not path.is_symlink())
            created = getattr(goal, "st_birthtime", goal.st_mtime)
        plan, body = self.project.task_description(folder)
        summary, notes = plan.sections(body, legacy_goal) if plan else (legacy_goal, "")
        extra = {key: value for key, value in row.items() if key not in {"subtasks", "working_agents"}}
        extra["updates"] = Activity(self.project.runtime(folder)).updates()
        extra["active_seconds"] = None
        extra["is_live"] = False
        extra["working_agents"] = [a for a in agents if a["name"] == name or a["name"].startswith(name + "/")]
        extra["packages"] = self.project.task_ownership(folder)[1]
        owner = extra["packages"][0] if extra["packages"] else row["owner"]
        try:
            extra["owner_root"] = str(self.project.source_root(owner or "."))
        except (OSError, ValueError):
            extra["owner_root"] = str(self.project.root)
        saved, pending = self.agent_receipts(folder)
        extra["has_history"] = bool(saved)
        extra["pending_follow_up"] = row["status"] == "blocked" and (
            (folder / ".follow-up").is_file() or ProjectMap.pending_follow_up(folder))
        if pending:
            extra["agent_terminal"] = pending
        extra["interactive"] = (row["kind"] == "task" or self.project.is_request(folder)) and not (folder / ".run.json").exists()
        extra["has_plan"] = plan is not None
        cards.append(BoardItem(
            id=name, parent_id=parent, title=row["description"] or folder.name,
            status=self.statuses[row["status"]], priority_level=row.get("priority"),
            impact=row.get("impact"), effort=row.get("points"), summary=summary, notes=notes,
            eta_date=plan.eta_date if plan else None,
            size=plan.size if plan else None,
            tags=",".join(filter(None, [row["kind"], row["owner"] if row["owner"] != "." else ""])),
            depends_on=",".join(row.get("dependencies", [])), extra=extra,
            created_est=self.timestamp(created),
            last_updated_est=self.timestamp(updated)))
        for child in row["subtasks"]:
            self.add_tree(cards, child, name, agents)

    def update(self, fields: dict[str, Any]) -> None:
        if "markdown" in fields:
            self.update_description(DescriptionChange.model_validate(fields))
            return
        change = CardChange.model_validate(fields)
        keys = change.model_fields_set - {"id"}
        if "blocked_reason" in keys and (keys != {"status", "blocked_reason"} or change.status != "blocked"):
            raise ValueError("A blocked reason is set only when marking the task blocked")
        if not keys or (len(keys - {"blocked_reason"}) > 1 and keys - self.fields.keys()):
            raise ValueError("Update estimates, title or status separately")
        folder = self.project.task(change.id)
        if not self.project.record(folder) and not (folder / GOAL).is_file() and not (folder / DESCRIPTION).is_file() and not self.project.ticket_file(folder).is_file():
            raise ValueError("Unknown task")
        with self.project.checked(self.project.runtime(folder, True).relative_to(self.project.root) / ".state.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if "title" in keys:
                self.rename(folder, change.title)
                return
            plan, body = self.project.task_description(folder)
            if "status" in keys:
                if (not change.status or (plan and plan.status == "done") or (folder / "result.json").exists()
                        or self.project.task_ownership(folder)[0] != "task" or (folder / ".run.json").exists()
                        or ProjectMap.locked(folder) or (self.project.runtime(folder) / Question.filename).exists()):
                    raise ValueError("Only idle, open coordinator plans can change status here")
                target = "active" if change.status == "in_progress" else change.status
                reason = change.blocked_reason.strip() if target == "blocked" and change.blocked_reason else None
                if plan:
                    self.project.save_task_description(folder, TaskDescription.model_validate(
                        {**plan.model_dump(), "status": target, "blocked_reason": reason}), body)
                else:
                    self.project.save_task_description(folder, TaskDescription(status=target, blocked_reason=reason), "")
                return
            if not plan:
                plan = TaskDescription(status="auto")
            values = plan.model_dump()
            for key in keys:
                values[self.fields[key]] = getattr(change, key)
            updated = TaskDescription.model_validate(values)
            if updated != plan:
                self.project.save_task_description(folder, updated, body)

    def update_description(self, change: DescriptionChange) -> None:
        folder = self.project.task(change.id)
        if (self.project.task_ownership(folder)[0] != "task" or (folder / ".run.json").exists()
                or (folder / "result.json").exists()
                or not (self.project.record(folder) or (folder / GOAL).is_file() or (folder / DESCRIPTION).is_file() or self.project.ticket_file(folder).is_file())):
            raise ValueError("Only open coordinator tasks have editable descriptions")
        with self.project.checked(self.project.runtime(folder, True).relative_to(self.project.root) / ".state.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            plan, body = self.project.task_description(folder)
            if plan and plan.status == "done":
                raise ValueError("This task has finished")
            legacy_goal = self.project.read(folder / GOAL) if (folder / GOAL).is_file() else ""
            summary, notes = plan.sections(body, legacy_goal) if plan else (legacy_goal, "")
            current = summary if change.field == "summary" else notes
            if current != change.previous:
                raise ValueError("Description changed elsewhere. Copy your draft and reload before editing.")
            if change.field == "summary" and not change.markdown.strip():
                raise ValueError("The task goal cannot be empty")
            if change.markdown == current:
                return
            if change.field == "summary":
                summary = change.markdown
            else:
                notes = change.markdown
            if not plan:
                plan = TaskDescription(status="auto")
            if not plan.title:
                plan = TaskDescription.model_validate({**plan.model_dump(), "title": self.project.description(folder) or folder.name})
            updated = TaskDescription.model_validate({**plan.model_dump(), "description": summary, "requirements": notes})
            self.project.save_task_description(folder, updated, "")

    def rename(self, folder: Path, title: str | None) -> None:
        if not title or not title.isprintable():
            raise ValueError("Enter a one-line task title")
        if self.project.task_ownership(folder)[0] != "task" or (folder / ".run.json").exists() or (folder / "result.json").exists():
            raise ValueError("Only open coordinator tasks can be renamed")
        plan, body = self.project.task_description(folder)
        if plan and plan.status == "done":
            raise ValueError("This task has finished")
        legacy_goal = self.project.read(folder / GOAL) if (folder / GOAL).is_file() else ""
        if not plan:
            plan = TaskDescription(status="auto")
        summary, notes = plan.sections(body, legacy_goal)
        updated = TaskDescription.model_validate({**plan.model_dump(), "title": title})
        updated = TaskDescription.model_validate({**updated.model_dump(), "description": summary, "requirements": notes})
        self.project.save_task_description(folder, updated, "")
