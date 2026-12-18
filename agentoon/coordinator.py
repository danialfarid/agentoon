from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
from contextlib import AsyncExitStack
from functools import partial
from pathlib import Path

from agentoon.config import Assignment, Choice, Provider, Scope
from agentoon.instructions import Instructions
from agentoon.providers import Providers
from agentoon.permission_prompt import PermissionPrompt
from agentoon.trace import PromptTrace
from agentoon.workspace import ASSIGNMENT, Workspace


class OpeningWorkspace(Workspace):
    def assignment(self, task: Path, scope: Scope) -> Assignment | None:
        path = self.checked((task / ASSIGNMENT).relative_to(self.root))
        if path.is_file():
            record = json.loads(self.read(path))
            if isinstance(record, dict) and record.keys() == {"model"}:
                Choice.model_validate(record)
                return None
        return super().assignment(task, scope)


class Coordinator:
    @staticmethod
    def relay(project: Workspace, task: Path, provider: Provider, permission: str = "default") -> PromptTrace:
        context = project.context(task, include_ticket_requirements=False)
        title = project.description(task) or task.name
        name = project.task_name(task)
        section = partial(Instructions.read, root=project.root)
        if os.getenv("AGENTOON_DESKTOP_PORT") or project.is_request(task):
            from agentoon.request_tree import RequestTree

            scoped = context.kind in {"task", "domain"}
            role = "domain" if scoped else "operations" if context.kind == "ops" else context.kind
            instructions = Instructions.join(section(role), section("requests") if scoped else "",
                                              section("common"), section("memory") if scoped else "")
            owner = project.task_owner(task)
            location = context.packages[0] if context.packages else str(owner.relative_to(project.root))
            identity = RequestTree.identifier(project, task)
            parent = project.requester(task)
            requester = RequestTree.identifier(project, parent) if parent else "user"
            directory = ""
            if scoped:
                catalog = project.directory(task, for_prompt=True)
                catalog.pop("follow-up", None)
                catalog.pop("tasks", None)
                catalog["available"] = list(catalog["available"])
                directory = Instructions.join(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")),
                                              RequestTree(project).outline(task))
            notes = Instructions.join(context.project_instructions, context.role_guidance, context.project_knowledge,
                                      context.knowledge, context.memory,
                                      f"Domain: {location if location != '.' else '/'}",
                                      f"Request {identity}: {title} ({task.relative_to(project.root)})",
                                      f"Requester: {requester}", directory)
        else:
            instructions = Instructions.join(
                section("coordinate", task=title, folder=task.relative_to(project.root)),
                section("specialists"), section("coordinator-tools", name=shlex.quote(name)),
                section("question"), section("memory"), section("coordinator-context"), section("routing"),
            )
            notes = Instructions.join(context.project_instructions, context.project_knowledge, context.knowledge,
                                      context.memory, project.prompt_identity(task), f"Task title: {title}",
                                      project.prompt_directory(task))
        return PromptTrace(provider, project=project.root, role_instructions=instructions, context_prefix=notes,
                           permission=permission)

    @staticmethod
    def external_arguments(provider: Provider, endpoint: str) -> list[str]:
        if provider == "codex":
            return Providers.codex_proxy_arguments(endpoint)
        settings = {"env": {"ANTHROPIC_BASE_URL": endpoint, "AGENTOON_CLAUDE_UPSTREAM": PromptTrace("claude").upstream()}}
        return ["--settings", json.dumps(settings)]

    @classmethod
    async def external(cls, project: Workspace, task: Path, provider: Provider, stack: AsyncExitStack,
                       permission: str = "default") -> list[str]:
        trace = await asyncio.to_thread(cls.relay, project, task, provider, permission)
        endpoint = await stack.enter_async_context(trace.listen(False))
        return [*PermissionPrompt.base_arguments(provider), *cls.external_arguments(provider, endpoint)]

    @classmethod
    def strip_external_arguments(cls, provider: Provider, parts: list[str]) -> None:
        for part in parts:
            match = re.search(r'http://127[.]0[.]0[.]1:[0-9]{1,5}/[0-9a-f]{32}"', part)
            if match:
                args = cls.external_arguments(provider, match[0][:-1])
                for index in range(len(parts) - len(args) + 1):
                    if parts[index:index + len(args)] == args:
                        base = PermissionPrompt.base_arguments(provider)
                        start = index - len(base)
                        if start >= 0 and parts[start:index] == base:
                            del parts[start:index + len(args)]
                        elif provider == "codex" and index >= 2 and parts[index - 2:index] == base[-2:]:
                            del parts[index - 2:index + len(args)]
                        else:
                            del parts[index:index + len(args)]
                        return

    @staticmethod
    def task_args(parts: list[str]) -> list[str]:
        for part in parts:
            if part.startswith("mcp_servers.agentoon_ops.args="):
                return json.loads(part.split("=", 1)[1])
            if part.startswith("--mcp-config={") and "agentoon_ops" in part:
                config = json.loads(part.split("=", 1)[1])
                return config["mcpServers"]["agentoon_ops"]["args"]
        return []

    @classmethod
    def launch_command(cls, command: str) -> str:
        if "agentoon_ops" not in command or "--interactive" not in command:
            return command
        parts = shlex.split(command)
        args = cls.task_args(parts)
        if "--interactive" not in args or "--completion" in args or "--task" not in args:
            return command
        if parts[0] not in ("codex", "claude"):
            raise ValueError("Expected a native Agentoon coordinator")
        cls.strip_external_arguments(parts[0], parts)
        name = args[args.index("--task") + 1]
        return shlex.join([sys.executable, "-I", "-B", "-m", "agentoon.coordinator", "launch", name, *parts])

    @staticmethod
    def launch(task: str, command: list[str]) -> None:
        provider = command[0]
        relay = subprocess.Popen(
            [sys.executable, "-I", "-B", "-m", "agentoon.coordinator", "serve", task, provider, str(os.getpid()),
             PermissionPrompt.launch_mode(command)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, start_new_session=True, text=True,
        )
        with relay.stdout as pipe:
            endpoint = pipe.readline().strip()
        if not endpoint.startswith("http://127.0.0.1:"):
            raise RuntimeError("Coordinator relay did not start")
        if provider == "codex":
            command[1:1] = Providers.codex_proxy_arguments(endpoint)
        else:
            os.environ["AGENTOON_CLAUDE_UPSTREAM"] = PromptTrace("claude").upstream()
            os.environ["ANTHROPIC_BASE_URL"] = endpoint
        command[1:1] = PermissionPrompt.base_arguments(provider)
        os.execvp(provider, command)

    @classmethod
    async def serve(cls, task: str, provider: Provider, parent: int, permission: str) -> None:
        project = OpeningWorkspace(Path.cwd(), termdeck_port=int(os.environ["AGENTOON_DESKTOP_PORT"]))
        trace = cls.relay(project, project.task(task), provider, permission)
        async with trace.listen(False) as endpoint:
            print(endpoint, flush=True)
            while os.getppid() == parent:
                await asyncio.sleep(1)


if __name__ == "__main__":
    if sys.argv[1] == "launch":
        Coordinator.launch(sys.argv[2], sys.argv[3:])
    elif sys.argv[1] == "serve":
        asyncio.run(Coordinator.serve(sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]))
