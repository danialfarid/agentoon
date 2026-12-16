from __future__ import annotations

import asyncio
import json
import os
import shlex
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp import Client

    from agentoon.deck import Deck

from agentoon.code_tools import CodeTools
from agentoon.completion import Completion
from agentoon.config import Prompt, Route
from agentoon.labels import TaskLabel
from agentoon.progress import Progress
from agentoon.trace import PromptTrace
from agentoon.work_tools import Question
from agentoon.workspace import SESSION, DomainSession, Workspace


class Providers:
    @staticmethod
    def arguments(route: Route, write: bool, tools: CodeTools | None = None, native_memory: bool = False,
                  endpoint: str | None = None) -> list[str]:
        extensions = tools.arguments(route.provider) if tools else []
        if route.provider == "claude":
            allowed = "Read,Grep,Glob,Edit,Write,Bash" if write else "Read,Grep,Glob"
            if tools is None or tools.mcp_only:
                allowed = ""
            isolation = ["--safe-mode"]
            if extensions or native_memory or endpoint:
                settings = {"autoMemoryEnabled": native_memory, "claudeMdExcludes": [
                    "**/CLAUDE.md", "**/CLAUDE.local.md", "**/.claude/rules/**"]}
                if endpoint:
                    settings["env"] = {"ANTHROPIC_BASE_URL": endpoint}
                isolation = ["--setting-sources", "", "--disable-slash-commands", "--settings", json.dumps(settings)]
            effort = [] if route.effort == "default" else ["--effort", route.effort]
            return [*isolation, "--strict-mcp-config", "--tools", allowed, *effort, *extensions]

        arguments = ["-c", "project_doc_max_bytes=0"]
        if route.effort != "default":
            arguments.extend(["-c", f'model_reasoning_effort="{route.effort}"'])
        worker = Path(__file__).with_name("prompts") / "worker.md"
        arguments.extend(["-c", f"model_instructions_file={json.dumps(str(worker))}"])
        if tools is None or tools.mcp_only:
            arguments.extend(["--disable", "shell_tool"])
        elif not write:
            arguments.extend(["-c", 'approval_policy="never"'])
        arguments.extend(["--enable" if native_memory else "--disable", "memories"])
        for flag in ("use_memories", "generate_memories"):
            arguments.extend(["-c", f"memories.{flag}={str(native_memory).lower()}"])
        for feature in ("apps", "plugins", "in_app_browser", "multi_agent"):
            arguments.extend(["--disable", feature])
        proxy = endpoint or PromptTrace.codex_proxy()
        if proxy:
            arguments.extend([
                "-c", 'model_provider="agentoon"',
                "-c", 'model_providers.agentoon.name="agentoon"',
                "-c", f"model_providers.agentoon.base_url={json.dumps(proxy)}",
                "-c", 'model_providers.agentoon.wire_api="responses"',
                "-c", "model_providers.agentoon.requires_openai_auth=true",
                "-c", "model_providers.agentoon.supports_websockets=false",
            ])
        return arguments + extensions

    @staticmethod
    def command(route: Route, write: bool, tools: CodeTools | None = None,
                session: DomainSession | None = None, native_memory: bool = False,
                endpoint: str | None = None, *, full_access: bool = False) -> list[str]:
        options = ["--model", route.name, *Providers.arguments(route, write, tools, native_memory, endpoint)]
        resume = session.session_id if session else ""
        if route.provider == "claude":
            mode = ("bypassPermissions" if full_access else "acceptEdits") if write else "dontAsk"
            command = ["claude", "-p", "--permission-mode", mode, "--output-format", "json" if session else "text"]
            if resume:
                command.extend(["--resume", resume])
            elif not session and not native_memory:
                command.append("--no-session-persistence")
            return command + options
        mode = ("danger-full-access" if full_access else "workspace-write") if write else "read-only"
        command = ["codex", "exec", "--ignore-user-config", "--skip-git-repo-check",
                   "--color", "never", "--sandbox", mode, *options]
        if session:
            command.append("--json")
        elif not native_memory:
            command.append("--ephemeral")
        if resume:
            command.extend(["resume", resume])
        return [*command, "-"]

    @staticmethod
    def final_answer(output: str, session: DomainSession) -> str:
        if session.route.provider == "claude":
            response = json.loads(output)
            if response["is_error"]:
                raise RuntimeError("Claude reported a failed domain turn")
            session.bind(response["session_id"])
            return response["result"].strip()
        answer = None
        thread = None
        for line in output.splitlines():
            event = json.loads(line)
            if event["type"] == "thread.started":
                thread = event["thread_id"]
            elif event["type"] == "item.completed" and event["item"]["type"] == "agent_message":
                answer = event["item"]["text"]
        if not thread or not answer:
            raise RuntimeError("Codex did not return a thread and final answer")
        session.bind(thread)
        return answer.strip()

    @staticmethod
    async def direct(root: Path, route: Route, prompt: str, write: bool, tools: CodeTools | None = None,
                     session: DomainSession | None = None, native_memory: bool = False,
                     verbose: bool = False, preview: bool = False, settings: Prompt | None = None,
                     *, trace_file: bool = False, full_access: bool = False, context_prefix: str = "",
                     cache_scope: tuple[str, ...] = ()) -> str:
        trace = PromptTrace(route.provider, preview, settings, tool_free=tools is None, trace_file=trace_file,
                            context_prefix=context_prefix, project=root, cache_scope=cache_scope)
        async with trace.listen(verbose or preview) as endpoint:
            env = os.environ.copy()
            if endpoint and route.provider == "claude":
                env["ANTHROPIC_BASE_URL"] = endpoint
                if preview:
                    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
                    env["ANTHROPIC_API_KEY"] = "local-preview"
            command = Providers.command(route, write, tools, session, native_memory, endpoint, full_access=full_access)
            output = await Providers.execute(root, command, prompt, env, trace)
            if preview:
                if not trace.count:
                    raise RuntimeError("No API prompt reached the local preview")
                return ""
            return Providers.final_answer(output, session) if session else output

    @staticmethod
    async def execute(root: Path, command: list[str], prompt: str, env: dict[str, str], trace: PromptTrace) -> str:
        process = await asyncio.create_subprocess_exec(
            *command, cwd=root, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            output, errors = await process.communicate(prompt.encode())
        except asyncio.CancelledError:
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        if process.returncode and not (trace.preview and trace.count):
            detail = (errors or output).decode(errors="replace").strip().splitlines()
            message = detail[-1][:500] if detail else "no diagnostic"
            raise RuntimeError(f"{trace.provider} exited {process.returncode}: {message}")
        return output.decode().strip()


class TermDeck:
    @staticmethod
    def client(port: int | None = None, executable: str | None = None) -> Client:
        from mcp import Client, StdioServerParameters

        command = os.path.expanduser(os.environ.get("AGENTOON_TERMDECK") or executable or "termdeck")
        env = {key: os.environ[key] for key in ("TERMDECK_SESSION_ID", "TERMDECK_PORT") if key in os.environ}
        if port is not None:
            env["TERMDECK_PORT"] = str(port)
        return Client(StdioServerParameters(command=command, args=["mcp"], env=env))

    @staticmethod
    async def call(client: Client, tool: str, **arguments: object) -> dict[str, Any]:
        reply = await client.call_tool(tool, arguments)
        if reply.is_error:
            message = reply.content[0].text
            if tool == "close_session" and f"DELETE /api/sessions/{arguments['session_id']} answered 404:" in message:
                return {}
            raise RuntimeError(f"TermDeck {tool}: {message}")
        if not isinstance(reply.structured_content, dict):
            raise TypeError(f"Invalid TermDeck reply for {tool}")
        return reply.structured_content

    @staticmethod
    def idle_with_later_final(status: dict[str, Any], since: str) -> bool:
        turn = status.get("latest_turn")
        if status.get("processing") is not False or not turn or turn.get("role") != "assistant":
            return False
        if not turn.get("final", True) or not turn.get("timestamp"):
            return False
        submitted = datetime.fromisoformat(since.partition("~")[0])
        answered = datetime.fromisoformat(turn["timestamp"])
        return answered.replace(tzinfo=answered.tzinfo or UTC) > submitted.replace(tzinfo=submitted.tzinfo or UTC)

    @classmethod
    async def final_response(cls, client: Client, session_id: str, since: str, pending: Path) -> str:
        while True:
            answer = await cls.call(client, "wait_for_response", session_id=session_id, since=since,
                                    final=True, timeout_seconds=30)
            if answer["responses"]:
                return answer["responses"][-1]["text"]
            if answer.get("timed_out"):
                status = await cls.call(client, "session_status", session_id=session_id)
                if cls.idle_with_later_final(status, since):
                    raise RuntimeError(
                        f"Idle TermDeck session {session_id} has a later final outside the stamped response. "
                        f"Manually review the transcript and pending receipt {pending} before resuming."
                    )
            if answer.get("needs_attention") or answer.get("running") is False or answer.get("status") in {"error", "completed"}:
                raise RuntimeError(f"Inspect TermDeck session {session_id} before resuming")
            if not answer["timed_out"]:
                raise RuntimeError("TermDeck returned an empty final response")

    @classmethod
    async def check_worker(cls, client: Client, session_id: str, deadline: float, reply: Path) -> float:
        now = asyncio.get_running_loop().time()
        if now < deadline:
            return deadline
        status = await cls.call(client, "session_status", session_id=session_id)
        stopped = status.get("running") is False or status.get("status") in {"completed", "error", "closed", "dead"}
        if stopped and not reply.exists():
            raise RuntimeError(f"Inspect TermDeck session {session_id} before resuming")
        return now + 10

    @classmethod
    async def interactive_result(cls, client: Client, project: Workspace, task: Path, pending: Path,
                                 receipt: dict[str, Any], slots: asyncio.Semaphore | None) -> str:
        session_id = receipt["session_id"]
        binding = Completion.model_validate(receipt["completion"]) if "completion" in receipt else None
        if binding:
            binding.verify(receipt)
            if binding.path(project, task).parent != pending.parent:
                raise ValueError("Mismatched completion turn")
            answered = receipt.get("answered_question")
            if answered is not None:
                if (not isinstance(answered, dict) or type(answered.get("round")) is not int
                        or answered["round"] < 0 or answered["round"] + 1 != binding.round(receipt)
                        or not isinstance(answered.get("token"), str) or not answered["token"]):
                    raise ValueError("Invalid answered question")
                binding.retire_question(project, task, answered["round"], answered["token"])
        next_check = 0.0
        while True:
            if binding:
                reply = binding.path(project, task)
                binding.recover(project, task, binding.round(receipt))
                if reply.exists():
                    if "waiting" in receipt or Question.load(project, task):
                        raise RuntimeError("Reply conflicts with pending question")
                    return project.read(reply)
                question = Question.load(project, task)
                if not question and "waiting" not in receipt:
                    next_check = await cls.check_worker(client, session_id, next_check, reply)
                    await asyncio.sleep(0.5)
                    continue
            elif not receipt.get("waiting"):
                text = await cls.final_response(client, session_id, receipt["since"], pending)
                question = Question.load(project, task)
                if not question:
                    return text
            else:
                question = Question.load(project, task)
            if not question:
                raise RuntimeError("Check the pending question and terminal before resuming")
            if "waiting" not in receipt:
                receipt["waiting"] = question.token
                Workspace.save(pending, json.dumps(receipt))
            Progress(task).report_progress("Waiting for your answer")
            release = slots is not None and (not binding or question.blocking)
            if release and slots:
                slots.release()
            try:
                while True:
                    question = Question.load(project, task)
                    if not question or question.token != receipt["waiting"] or question.sending:
                        raise RuntimeError("Check the pending question and terminal before resuming")
                    if question.answer:
                        break
                    if binding:
                        next_check = await cls.check_worker(client, session_id, next_check, reply)
                    await asyncio.sleep(1)
            finally:
                if release and slots:
                    await slots.acquire()
            question.sending = True
            question.save(task)
            delivery = await cls.call(client, "send_prompt", session_id=session_id,
                                      text=f"User answer to {question.question}\n{question.answer}")
            if delivery.get("delivery") == "failed" or delivery.get("prompt_submitted") is False:
                question.sending = False
                question.answer = ""
                question.save(task)
                raise RuntimeError("Answer delivery failed. Check the terminal before resuming.")
            if delivery.get("delivery") == "unconfirmed" or not delivery.get("since"):
                raise RuntimeError("Answer delivery unconfirmed. Inspect the terminal before retrying.")
            receipt["since"] = delivery["since"]
            del receipt["waiting"]
            if binding:
                round_number = binding.round(receipt)
                receipt["answer_round"] = round_number + 1
                receipt["answered_question"] = {"round": round_number, "token": question.token}
            Workspace.save(pending, json.dumps(receipt))
            if binding:
                binding.retire_question(project, task, round_number, question.token)
            else:
                (task / Question.filename).unlink()
            Progress(task).report_progress("Continuing with your answer")

    @classmethod
    async def run(cls, root: Path, task: Path, route: Route, prompt: str, write: bool, reply: Path, tools: CodeTools | None = None,
                  session: DomainSession | None = None, native_memory: bool = False, verbose: bool = False,
                  settings: Prompt | None = None, *, deck: Deck | None = None, executable: str | None = None,
                  label: TaskLabel, kind: str = "task", context_prefix: str = "", cache_scope: tuple[str, ...] = (),
                  slots: asyncio.Semaphore | None = None, completion: Completion | None = None) -> str:
        pending = reply.parent / ".termdeck.json"
        record = reply.with_suffix(".agent.json")
        project = Workspace(root)
        resume = pending.exists()
        if completion and completion.path(project, task) != reply:
            raise ValueError("Mismatched completion reply")
        if not resume and not completion:
            raise ValueError("New TermDeck workers require completion binding")
        trace = PromptTrace(route.provider, settings=None if resume else settings,
                            tool_free=tools is None, trace_file=deck is not None,
                            context_prefix="" if resume else context_prefix, project=root, cache_scope=cache_scope)
        async with cls.client(deck.port if deck else None, executable) as client, trace.listen(verbose and not resume) as endpoint:
            if resume:
                receipt = json.loads(project.read(pending))
                if completion:
                    completion.verify(receipt)
                elif "completion" in receipt:
                    raise ValueError("Missing completion binding on resume")
                if "route" in receipt and Route.model_validate(receipt["route"]) != route:
                    raise ValueError("Pending TermDeck route disagrees with the saved assignment")
            else:
                if write and deck and deck.full_access:
                    mode = "full-access"
                elif route.provider == "codex":
                    mode = "workspace-write" if write else "read-only"
                else:
                    mode = "accept-edits" if write else "dont-ask"
                placement = {**deck.scope, "origin_session": deck.session} if deck else {}
                launched = await cls.call(
                    client, "spawn_agent", model=route.provider, model_name=route.name, permission=mode,
                    title=label.launch_title(kind), description=label.description, prompt=prompt, cwd=str(root), **placement,
                    session_ref=session.session_id if session else "",
                    additional_args=shlex.join(Providers.arguments(route, write, tools, native_memory, endpoint)),
                )
                if launched.get("prompt_submitted") is False or launched.get("delivery") == "failed":
                    raise RuntimeError(f"TermDeck rejected prompt for session {launched['session_id']}")
                receipt = {"session_id": launched["session_id"], "since": launched["since"], "route": route.model_dump()}
                receipt["completion"] = completion.model_dump()
                if trace.output:
                    receipt["trace_path"] = trace.output.name
                Workspace.save(pending, json.dumps(receipt))
            session_id = receipt["session_id"]
            if not completion and reply.exists():
                text = project.read(reply)
            else:
                text = await cls.interactive_result(client, project, task, pending, receipt, slots)
            if not reply.exists() or not record.exists():
                details = await cls.call(client, "get_session", session_id=session_id)
                provider_id = details.get("agent_session_id")
                if not isinstance(provider_id, str) or not provider_id.strip():
                    raise RuntimeError(f"Missing provider ID for TermDeck session {session_id}")
                if session:
                    session.route = route
                    session.bind(provider_id)
                    Workspace.save(task / SESSION, session.model_dump_json())
                Workspace.save(record, json.dumps({**receipt, "agent_session_id": provider_id}))
                if not completion:
                    Workspace.save(reply, text)
            if completion:
                completion.retire_reply(project, task, completion.round(receipt))
            await cls.call(client, "close_session", session_id=session_id)
            pending.unlink()
            return text
