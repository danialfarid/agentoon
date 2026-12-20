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

from agentoon.code_tools import CodeTools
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
    def relay(project: Workspace, task: Path, provider: Provider, permission: str = "default",
              *, fresh: bool = False) -> PromptTrace:
        context = project.context(task, include_ticket_requirements=False)
        title = project.description(task) or task.name
        name = project.task_name(task)
        section = partial(Instructions.read, root=project.root)
        settings = None
        managed = bool(os.getenv("AGENTOON_DESKTOP_PORT")) or project.is_request(task)
        if managed:
            from agentoon.request_tree import RequestTree

            scoped = context.kind in {"task", "domain"}
            role = "domain" if scoped else "operations" if context.kind == "ops" else context.kind
            requester = project.requester(task)
            instructions = Instructions.join(section(role), section("domain-routing") if scoped else "",
                                              section("requests") if scoped else "",
                                              section("common"), section("request-replies"), section("memory") if scoped else "")
            if provider == "codex":
                from agentoon.tool_guide import ToolGuide

                instructions = Instructions.join(instructions, ToolGuide.codex(project, task, permission == "full-access"))
            owner = project.task_owner(task)
            location = context.packages[0] if context.packages else str(owner.relative_to(project.root))
            directory = ""
            if scoped:
                settings = project.config.prompt
                catalog = project.directory(task, for_prompt=True)
                catalog.pop("follow-up", None)
                catalog.pop("tasks", None)
                catalog["available"] = list(catalog["available"])
                experts = catalog.pop("domains", "")
                directory = Instructions.join(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")),
                                              f"Available domain experts — request({{domain: path, title: …, message: …}})\n{experts}" if experts else "",
                                              "" if fresh else RequestTree(project, current=True).outline(task, open_only=True))
                from agentoon.dream_review import DreamReview

                directory = Instructions.join(directory, DreamReview(project).pending(location))
            notes = Instructions.join(context.project_instructions, context.role_guidance, context.project_knowledge,
                                      context.knowledge, "Newer notes take precedence in a conflict." if context.memory else "",
                                      context.memory, f"Your domain: {location if location != '.' else '/'}",
                                      "Requester: another expert" if requester else "Requester: user", directory)
        else:
            instructions = Instructions.join(
                section("coordinate", task=title, folder=task.relative_to(project.root)),
                section("common"), section("specialists"), section("coordinator-tools", name=shlex.quote(name)),
                section("question"), section("memory"), section("coordinator-context"), section("routing"),
            )
            notes = Instructions.join(context.project_instructions, context.project_knowledge, context.knowledge,
                                      context.memory, project.prompt_identity(task), f"Task title: {title}",
                                      project.prompt_directory(task))
        trace = PromptTrace(provider, settings=settings, project=project.root, role_instructions=instructions, context_prefix=notes,
                            permission=permission)
        if managed and provider == "codex":
            trace.filter.use_request_tools(context.kind)
        trace.skip_own_calls = managed and provider == "claude"
        if os.getenv("AGENTOON_DESKTOP_PORT"):
            from agentoon.context_meter import ContextMeter

            size = sum(ContextMeter.size(text) for text in (context.project_knowledge, context.knowledge, context.memory))
            trace.meter = ContextMeter(project.root, name, size)
            limit = project.config.memory.prompt_alert_chars
            if sum(map(len, (context.project_knowledge, context.knowledge, context.memory))) > limit:
                # One bell item per domain. Its text has no size in it, so a dismissed one stays dismissed.
                from agentoon.dream_review import DreamReview
                from agentoon.dream_tools import Review

                DreamReview(project).publish([Review(domain=location, to="suggestion", text=(
                    f"Prompts in {location if location != '.' else '/'} now carry more than {limit} characters "
                    f"(about {round(limit / 4000)}K tokens) of knowledge and memory. "
                    "Consider splitting the domain or moving detail into refs/."))], {})
        return trace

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
    def preload_claude_tools(command: list[str]) -> None:
        for index, part in enumerate(command):
            if part.startswith("--mcp-config={"):
                config = json.loads(part.partition("=")[2])
                if "agentoon_ops" in config["mcpServers"]:
                    config["mcpServers"]["agentoon_ops"]["alwaysLoad"] = True
                    command[index] = "--mcp-config=" + json.dumps(config)

    @staticmethod
    def launch(task: str, command: list[str]) -> None:
        provider = command[0]
        project = OpeningWorkspace(Path.cwd())
        kind, _ = project.task_ownership(project.task(task))
        if kind == "reader":
            CodeTools.strip_legacy_reader_options(command, provider)
        relay = subprocess.Popen(
            [sys.executable, "-I", "-B", "-m", "agentoon.coordinator", "serve", task, provider, str(os.getpid()),
             PermissionPrompt.launch_mode(command), "resume" if {"fork", "resume", "--resume"} & set(command) else "fresh"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, start_new_session=True, text=True,
        )
        with relay.stdout as pipe:
            endpoint = pipe.readline().strip()
        if not endpoint.startswith("http://127.0.0.1:"):
            raise RuntimeError("Coordinator relay did not start")
        if provider == "codex":
            command[1:1] = Providers.codex_proxy_arguments(endpoint)
            command[1:1] = CodeTools.desktop_codex_arguments(kind)
        else:
            Coordinator.preload_claude_tools(command)
            command[1:1] = CodeTools.desktop_claude_arguments(
                kind, command, "skills" not in project.config.prompt.exclude)
            os.environ.update(CodeTools.desktop_claude_environment(project.config.native_memory))
            os.environ["AGENTOON_CLAUDE_UPSTREAM"] = PromptTrace("claude").upstream()
            os.environ["ANTHROPIC_BASE_URL"] = endpoint
        command[1:1] = PermissionPrompt.base_arguments(provider)
        os.execvp(provider, command)

    @classmethod
    async def serve(cls, task: str, provider: Provider, parent: int, permission: str, mode: str) -> None:
        project = OpeningWorkspace(Path.cwd(), termdeck_port=int(os.environ["AGENTOON_DESKTOP_PORT"]))
        trace = cls.relay(project, project.task(task), provider, permission, fresh=mode == "fresh")
        async with trace.listen(False) as endpoint:
            print(endpoint, flush=True)
            while os.getppid() == parent:
                await asyncio.sleep(1)


if __name__ == "__main__":
    if sys.argv[1] == "launch":
        Coordinator.launch(sys.argv[2], sys.argv[3:])
    elif sys.argv[1] == "serve":
        asyncio.run(Coordinator.serve(sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6]))
