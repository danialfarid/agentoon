from __future__ import annotations

import os
from typing import TYPE_CHECKING, Literal

import httpx

from agentoon.request_tree import RequestTree
from agentoon.symbols import SymbolKind, SymbolSearch
from agentoon.work_tools import QuestionStore, WorkTools

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer
    from agentoon.tool_guide import ToolGuide


Consultant = Literal["ux", "browser"]
Specialist = Literal["expert", "reader", "coder", "ops", "ux", "browser"]


class RequestTools:
    def __init__(self, work: WorkTools) -> None:
        self.work = work

    def send(self, action: str, text: str = "", **fields: str | None) -> str:
        session = os.environ["TERMDECK_SESSION_ID"]
        project = self.work.project
        store = QuestionStore(project, self.work.folder)
        store.await_coordinator(session)
        if store.coordinator_identity()[0] != session:
            raise ValueError("This conversation no longer owns the request")
        port = int(os.environ["AGENTOON_DESKTOP_PORT"])
        body = {"project": os.environ["TERMDECK_PROJECT"], "source": project.task_name(self.work.folder),
                "session": session, "action": action, "text": text, **fields}
        result = httpx.post(f"http://127.0.0.1:{port}/api/at/requests", json=body,
                            trust_env=False, timeout=180, follow_redirects=False)
        if not result.is_success:
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError(f"Agentoon request failed ({result.status_code}): {result.text[:1000]}")
        return result.text

    def request(self, message: str, domain: str | None = None, role: Specialist = "expert",
                difficulty: Literal["routine", "hard"] = "routine", model: str | None = None,
                effort: str | None = None, separate_from: str | None = None, title: str | None = None) -> str:
        return self.send("request", message, domain=domain, role=role, difficulty=difficulty, model=model,
                         effort=effort, separate_from=separate_from, title=title)

    def ask(self, to: str, questions: str | list[str], options: list[str] | None = None) -> str:
        items = [questions] if isinstance(questions, str) else questions
        if not items or any(not item.strip() for item in items):
            raise ValueError("Supply one or more nonempty questions")
        if len(items) > 1 and options:
            raise ValueError("Options apply to a single question")
        text = items[0] if len(items) == 1 else "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1))
        if to == "user" or (to == "requester" and self.work.project.requester(self.work.folder) is None):
            return self.work.ask_user(text, options, blocking=False)
        if options:
            text += "\n" + "\n".join(f"- {option}" for option in options)
        return self.send("ask", text, to=to)

    def consult(self, message: str, role: Consultant, model: str | None = None, effort: str | None = None,
                title: str | None = None) -> str:
        return self.request(message, role=role, model=model, effort=effort, title=title)

    def final_answer(self, text: str) -> str:
        return self.send("final_answer", text)

    def answer_question(self, question_id: str, text: str) -> str:
        return self.send("answer_question", text, to=question_id)

    def cancel_question(self, id: str) -> str:
        number = id.removeprefix("#")
        if number.isdecimal():
            return self.work.cancel_question(int(number))
        return self.send("cancel", to=id)

    def discover_symbols(self, symbols: list[str], include: list[SymbolKind] | None = None, offset: int = 0) -> str:
        from agentoon.reader import SourceFiles

        project = self.work.project
        if not symbols or include == []:
            raise ValueError("Supply Python symbol names and at least one search category")
        files = SourceFiles(project, project.root, scoped=False)
        return SymbolSearch(files).run(symbols, offset, include=include or ["definitions", "calls", "imports"], discovery=True)

    def list_domains(self, path: str = ".", depth: int | None = None, search: str = "") -> str:
        project = self.work.project
        root = project.delegation_root(self.work.folder)
        start = root if path in {".", "", "/"} else project.package(path.removeprefix("/"))
        if not start.is_relative_to(root):
            raise ValueError("Search within your branch or ask your requester")
        return project.outline(start, depth, search, tasks=False)

    def list_requests(self, id: str = "", depth: int | None = None, search: str = "", domain: str = "") -> str:
        project = self.work.project
        tree = RequestTree(project, current=True)
        if not domain:
            return tree.outline(self.work.folder, id, depth, search, open_only=True)
        if id or depth is not None:
            raise ValueError("Use domain alone or with search. Omit id and depth.")
        owner = project.package(domain.removeprefix("/") or ".")
        rows = []
        for folder in tree.open_experts(self.work.folder, owner):
            title = " ".join(project.description(folder).split())[:120]
            row = f"{tree.identifier(project, folder)} · {title}"
            if search.casefold() in row.casefold():
                rows.append(row)
        return "\n".join(rows) or "No other open expert in this domain."

    def answer_dream(self, id: str, text: str) -> str:
        from agentoon.dream_review import DreamReview

        project = self.work.project
        domain = str(project.request_domain(self.work.folder).relative_to(project.root))
        DreamReview(project).answer(id, text, expert=domain)
        return "ok"

    def read_reference(self, domain: str, name: str) -> str:
        from agentoon.dream_tools import DreamScope
        from agentoon.storage import ProjectStore
        from agentoon.workspace import KNOWLEDGE

        project = self.work.project
        folder = project.package(domain)
        if not project.request_domain(self.work.folder).is_relative_to(folder):
            raise ValueError("Choose this domain or a parent")
        knowledge = project.memory_path(folder, KNOWLEDGE)
        filename = DreamScope.filename(name)
        if f"](refs/{filename})" not in project.read(knowledge):
            raise ValueError("Choose a linked knowledge reference")
        return ProjectStore.checked(knowledge.parent / "refs" / filename).read_text()

    def register(self, server: MCPServer | ToolGuide) -> None:
        expert = self.work.kind in {"domain", "task"}
        title = "Use a short action and subject for title. Put instructions and permissions in message. "
        if expert:
            server.tool(structured_output=False, description=(
                title + "Start independent work with a domain expert, local reader or coder, or project-wide ops, ux or browser specialist. "
                "Use a listed project-relative domain path or omit it for local work. Set difficulty=hard for complex expert decisions. "
                "If a duplicate is returned, ask its r… ID directly, even across branches. Reserve separate_from for unrelated work. "
                "An r… ID means pending. Replies resume you automatically. "
                "While waiting, continue independent work or end your turn with the single word `Waiting`."))(self.request)
            server.tool(structured_output=False, description="Save concise takeaways, one per line.")(self.work.remember)
            server.tool(structured_output=False, description="Answer a pending knowledge clarification for your domain.")(self.answer_dream)
            server.tool(structured_output=False, description="Read a linked evidence file by domain and filename when the conclusion is insufficient.")(self.read_reference)
            server.tool(structured_output=False, description=(
                "Locate Python names across the project before assigning searches to multiple domains. "
                "Returns owning domain, file and matching definitions, calls or imports only. Page by returned offset."))(self.discover_symbols)
            server.tool(structured_output=False, description="Search available domains and descriptions under a project-relative path, optionally by depth.")(self.list_domains)
            server.tool(structured_output=False, description=(
                "Find open descendants by ID, depth or text. Use domain alone to find expert IDs and titles "
                "across branches of this request tree."))(self.list_requests)
        else:
            server.tool(name="request", structured_output=False, description=(
                title + "Use ux for design and planning or browser for online research and live UI checks with Playwright or browser tools. "
                "An r… ID means pending. Replies resume you automatically."))(self.consult)
        contacts = "Ask user, requester or a direct child by r… ID. "
        if expert:
            contacts += "You can also ask any open expert in this request tree by r… ID across branches. "
        server.tool(name="ask", structured_output=False, description=(
            contacts + "Send one question or a list for one combined reply. "
            "Options apply to a single question. Replies resume you automatically. While waiting, continue independent work or end your turn with the single word `Waiting`."))(self.ask)
        server.tool(structured_output=False, description=(
            "Answer all parts of a q… ask together. Your own request stays active. A follow-up without a q… ID uses final_answer."))(self.answer_question)
        server.tool(structured_output=False, description=(
            "Deliver the completed result of your original request. Never send a handoff or progress update."))(self.final_answer)
        server.tool(structured_output=False, description=(
            "Withdraw an unanswered user question by number or a pending clarification by q ID."))(self.cancel_question)
