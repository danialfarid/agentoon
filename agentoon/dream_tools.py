from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Literal, TYPE_CHECKING

from pydantic import Field

from agentoon.code_tools import CodeTools
from agentoon.config import DESCRIPTION_LIMIT, Provider, Schema
from agentoon.instructions import Instructions
from agentoon.storage import ProjectStore
from agentoon.tool_guide import ToolGuide

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer


class DomainEdit(Schema):
    reason: str = ""
    knowledge: str | None = None
    description: str | None = Field(default=None, min_length=1, max_length=DESCRIPTION_LIMIT, pattern=r"^[^\r\n]+$")


class Review(Schema):
    domain: str
    to: Literal["user", "expert", "suggestion", "oversize"]
    text: str = Field(min_length=1)
    answer: str = ""


class DreamPlan(Schema):
    remaining: dict[str, str] = Field(default_factory=dict)
    loaded: list[str] = Field(default_factory=list)
    domains: dict[str, DomainEdit] = Field(default_factory=dict)
    references: dict[str, dict[str, str]] = Field(default_factory=dict)
    reviews: list[Review] = Field(default_factory=list)
    finished: bool = False


class DreamScope(Schema):
    requests: dict[str, int] = Field(default_factory=dict)
    domains: dict[str, list[str]]
    focus: list[str]
    linked: dict[str, str]
    lookup_chars: int

    @staticmethod
    def filename(name: str) -> str:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*\.md", name):
            raise ValueError("Supply a simple Markdown file name")
        return name

    def validate(self, plan: DreamPlan) -> None:
        if set(plan.loaded) - self.linked.keys() or sum(len(self.linked[k]) for k in plan.loaded) > self.lookup_chars:
            raise ValueError("Invalid linked domain or lookup budget exceeded")
        if (set(plan.domains) | set(plan.references)) & (self.linked.keys() - set(plan.loaded)):
            raise ValueError("Call get_knowledge for this linked domain before making changes")
        if (set(plan.domains) | set(plan.references) | {r.domain for r in plan.reviews}) - self.domains.keys():
            raise ValueError("Unknown domain")
        for key, text in plan.remaining.items():
            if key not in self.requests or len(text) >= self.requests[key]:
                raise ValueError("Choose a supplied request and return a shorter summary")
        for domain, edit in plan.domains.items():
            if domain not in self.focus and not edit.reason:
                raise ValueError("Explain the shared lesson, correction or scope change outside the focus domains")
            if edit.knowledge is not None:
                if re.search(r"(?m)^\s*(?:- )?Description:", edit.knowledge):
                    raise ValueError("Use the description parameter")
                links = re.findall(r"\]\(refs/([^)]+)\)", edit.knowledge)
                if set(links) - set(self.domains[domain]) - plan.references.get(domain, {}).keys():
                    raise ValueError("Save references before linking them")
        for domain, refs in plan.references.items():
            for name, text in refs.items():
                if self.filename(name) in self.domains[domain] or not text.strip():
                    raise ValueError("Use a new file name and nonempty evidence")
                if plan.finished and f"](refs/{name})" not in (plan.domains.get(domain, DomainEdit()).knowledge or ""):
                    raise ValueError(f"Link refs/{name} from {domain} knowledge")


class DreamTools:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.scope = DreamScope.model_validate_json((directory / "scope.json").read_text())

    def load(self) -> DreamPlan:
        path = self.directory / "plan.json"
        return DreamPlan.model_validate_json(path.read_text()) if path.exists() else DreamPlan()

    def stage(self, plan: DreamPlan) -> str:
        from mcp.server.mcpserver.exceptions import ToolError

        try:
            self.scope.validate(plan)
        except ValueError as error:
            raise ToolError(str(error)) from error
        ProjectStore.write(self.directory / "plan.json", plan.model_dump_json())
        return "ok"

    def current(self) -> DreamPlan:
        plan = self.load()
        if plan.finished:
            raise ValueError("Dream already finished")
        return plan

    def get_knowledge(self, domain: str) -> str:
        with ProjectStore.lock(self.directory):
            plan = self.current()
            if domain not in self.scope.linked or domain in plan.loaded:
                from mcp.server.mcpserver.exceptions import ToolError

                raise ToolError("Choose a linked domain whose body is not already in context")
            plan.loaded.append(domain)
            self.stage(plan)
            return self.scope.linked[domain] or "(empty)"

    def set_knowledge(self, domain: str, knowledge: str | None = None, description: str | None = None,
                      reason: str = "") -> str:
        with ProjectStore.lock(self.directory):
            plan = self.current()
            previous = plan.domains.get(domain, DomainEdit())
            plan.domains[domain] = DomainEdit(knowledge=previous.knowledge if knowledge is None else knowledge,
                                             description=description or previous.description, reason=reason or previous.reason)
            return self.stage(plan)

    def set_memory(self, id: str, remaining: str) -> str:
        with ProjectStore.lock(self.directory):
            plan = self.current()
            plan.remaining[id] = remaining.strip()
            return self.stage(plan)

    def save_reference(self, domain: str, name: str, text: str) -> str:
        with ProjectStore.lock(self.directory):
            plan = self.current()
            plan.references.setdefault(domain, {})[name] = text.strip()
            return self.stage(plan)

    def ask(self, domain: str, to: Literal["expert", "user"], question: str) -> str:
        return self.review(Review(domain=domain, to=to, text=question))

    def suggest(self, domain: str, change: str) -> str:
        return self.review(Review(domain=domain, to="suggestion", text=change))

    def review(self, item: Review) -> str:
        with ProjectStore.lock(self.directory):
            plan = self.current()
            plan.reviews.append(item)
            return self.stage(plan)

    def finish_dream(self) -> str:
        with ProjectStore.lock(self.directory):
            plan = self.current()
            plan.finished = True
            return self.stage(plan)

    def register(self, server: MCPServer | ToolGuide) -> None:
        for method, description in (
            (self.get_knowledge, "Fetch a linked domain's complete knowledge from the snapshot to check a specific shared rule or conflict."),
            (self.set_knowledge, "Stage the complete body or description. Omitted fields stay unchanged. Give a reason outside focus."),
            (self.set_memory, "Optionally shorten one changed request to its continuation notes. Empty clears fully settled notes. Omit to preserve."),
            (self.save_reference, "Stage a new evidence file. Use a simple name like retries.md before linking refs/retries.md."),
            (self.ask, "Queue a rare unresolved discrepancy for later clarification. Never wait for the answer."),
            (self.suggest, "Flag material structural drift for user review. No project files are moved."),
            (self.finish_dream, "Seal the knowledge edits after reviewing all supplied notes, even when no edits are needed."),
        ):
            server.tool(structured_output=False, description=description)(method)

    def serve(self) -> None:
        from mcp.server.mcpserver import MCPServer

        server = MCPServer(name="agentoon-dream")
        self.register(server)
        server.run(transport="stdio")


class DreamConnection(CodeTools):
    def __init__(self, directory: Path, scope: DreamScope) -> None:
        self.mcp_only = True
        self.browser_role = self.design_role = False
        self.edit_root = self.read_root = None
        self.servers = {"agentoon_ops": {"command": sys.executable,
                        "args": ["-I", "-B", "-m", "agentoon.dream_tools", str(directory)]}}
        ProjectStore.write(directory / "scope.json", scope.model_dump_json())
        self.tools = DreamTools(directory)
        self.guide = ToolGuide()
        self.tools.register(self.guide)

    def instructions(self, root: Path, provider: Provider) -> str:
        return Instructions.join(Instructions.read("dream", root=root),
                                 Instructions.read("mcp-codex", root=root) if provider == "codex" else "",
                                 "\n".join(self.guide.lines) if provider == "codex" else "")

    def arguments(self, provider: Provider) -> list[str]:
        options = super().arguments(provider)
        if provider == "codex":
            options.extend(["--ignore-user-config", "--disable", "shell_tool", "-c", 'approval_policy="never"',
                            "-c", 'web_search="disabled"'])
            for line in self.guide.lines:
                name = line.partition("(")[0].split("__")[-1]
                options.extend(["-c", f'mcp_servers.agentoon_ops.tools.{name}.approval_mode="approve"'])
        return options


if __name__ == "__main__":
    DreamTools(Path(sys.argv[1])).serve()
