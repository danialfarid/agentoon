from __future__ import annotations

import os
from typing import TYPE_CHECKING

import httpx

from agentoon.request_tree import RequestTree
from agentoon.work_tools import QuestionStore, WorkTools

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer


class RequestTools:
    def __init__(self, work: WorkTools) -> None:
        self.work = work

    def send(self, action: str, to: str, text: str = "", model: str | None = None,
             effort: str | None = None) -> str:
        session = os.environ["TERMDECK_SESSION_ID"]
        project = self.work.project
        store = QuestionStore(project, self.work.folder)
        store.await_coordinator(session)
        if store.coordinator_identity()[0] != session:
            raise ValueError("This conversation no longer owns the request")
        port = int(os.environ["AGENTOON_DESKTOP_PORT"])
        body = {"project": os.environ["TERMDECK_PROJECT"], "source": project.task_name(self.work.folder),
                "session": session, "action": action, "to": to, "text": text, "model": model, "effort": effort}
        result = httpx.post(f"http://127.0.0.1:{port}/api/at/requests", json=body,
                            trust_env=False, timeout=180, follow_redirects=False)
        if not result.is_success:
            raise ValueError(f"Agentoon request failed ({result.status_code}): {result.text[:1000]}")
        return result.text

    def request(self, to: str, requirements: str, options: list[str] | None = None,
                model: str | None = None, effort: str | None = None) -> str:
        if to == "user" or (to == "requester" and self.work.project.requester(self.work.folder) is None):
            return self.work.ask_user(requirements, options, blocking=False)
        if options:
            requirements += "\n" + "\n".join(f"- {option}" for option in options)
        return self.send("request", to, requirements, model, effort)

    def clarify(self, to: str, requirements: str, options: list[str] | None = None) -> str:
        if to not in {"requester", "user"}:
            raise ValueError("Ask the requester or user")
        return self.request(to, requirements, options)

    def respond(self, text: str, to: str = "") -> str:
        return self.send("respond", to, text)

    def cancel_request(self, id: str) -> str:
        number = id.removeprefix("#")
        if number.isdecimal():
            return self.work.cancel_question(int(number))
        return self.send("cancel", id)

    def list_requests(self, id: str = "", depth: int | None = None, search: str = "") -> str:
        return RequestTree(self.work.project).outline(self.work.folder, id, depth, search)

    def register(self, server: MCPServer) -> None:
        if self.work.kind in {"domain", "task"}:
            server.tool(structured_output=False, description=(
                "New work: address a domain path, / for project, . for current domain, reader, coder or ops. "
                "Send only requirements and essential evidence. For a continuation of the same work use its r ID. "
                "For clarification use requester or user. Responses arrive automatically."))(self.request)
            server.tool(structured_output=False, description="Save concise takeaways, one per line.")(self.work.remember)
            server.tool(structured_output=False, description="Search domain paths and descriptions under path, optionally by depth.")(self.work.list_domains)
            server.tool(structured_output=False, description="Search this request and its descendants by ID, depth or text.")(self.list_requests)
        else:
            server.tool(name="request", structured_output=False,
                        description="Ask requester or user for clarification. Multiple questions are welcome.")(self.clarify)
        server.tool(structured_output=False, description=(
            "Deliver the result to the requester. Supply to=q… to answer a clarification without finishing."))(self.respond)
        server.tool(structured_output=False, description=(
            "Withdraw an unanswered user question by number or a pending clarification by q ID."))(self.cancel_request)
