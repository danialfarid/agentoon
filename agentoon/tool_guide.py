from __future__ import annotations

import inspect
import json
from functools import partial
from pathlib import Path
from typing import Callable, Literal, get_args, get_origin, get_type_hints

from agentoon.instructions import Instructions
from agentoon.request_tools import RequestTools
from agentoon.work_tools import WorkTools
from agentoon.workspace import Workspace


class ToolGuide:
    def __init__(self) -> None:
        self.lines: list[str] = []

    @staticmethod
    def argument_type(annotation: object) -> str:
        if get_origin(annotation) is Literal:
            return "|".join(json.dumps(value) for value in get_args(annotation))
        if get_origin(annotation) is list:
            return f"Array<{ToolGuide.argument_type(get_args(annotation)[0])}>"
        if options := get_args(annotation):
            return "|".join(ToolGuide.argument_type(value) for value in options if value is not type(None))
        return {str: "string", int: "number", float: "number", bool: "boolean"}[annotation]

    def record(self, name: str | None, description: str, function: Callable[..., object]) -> None:
        types = get_type_hints(function)
        fields: list[str] = []
        for key, parameter in inspect.signature(function).parameters.items():
            optional = "?" if parameter.default is not inspect.Parameter.empty else ""
            fields.append(f"{key}{optional}: {self.argument_type(types[key])}")
        self.lines.append(f"tools.mcp__agentoon_ops__{name or function.__name__}({{{', '.join(fields)}}}) — {description}")

    def tool(self, *, description: str, name: str | None = None,
             structured_output: bool = False) -> Callable[[Callable[..., object]], None]:
        return partial(self.record, name, description)

    @classmethod
    def codex(cls, project: Workspace, task: Path, writable: bool) -> str:
        work = WorkTools(project, task)
        guide = cls()
        RequestTools(work).register(guide)
        if work.kind == "reader":
            from agentoon.reader import Reader

            Reader(project, project.task_name(task)).register_search(guide)
        elif work.kind in {"code", "ops"}:
            from agentoon.ops import Operations

            Operations(project, project.task_name(task), writable).register_specialists(guide, interactive=True)
        return Instructions.join(Instructions.read("mcp-codex", root=project.root), "\n".join(guide.lines))
