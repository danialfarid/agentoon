from __future__ import annotations

import asyncio
import fcntl
import json
import os
import shlex
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

if TYPE_CHECKING:
    from mcp import Client

    from agentoon.deck import Deck
    from agentoon.work_tools import QuestionStore

from agentoon.code_tools import CodeTools
from agentoon.completion import Completion
from agentoon.config import Prompt, Route
from agentoon.labels import TaskLabel
from agentoon.progress import Progress
from agentoon.permission_prompt import PermissionPrompt
from agentoon.trace import PromptTrace
from agentoon.work_tools import Question, QuestionTerminal
from agentoon.workspace import SESSION, DomainSession, Workspace


class Providers:
    @staticmethod
    def codex_browser_options(tools: CodeTools | None) -> list[str]:
        disabled = ["--disable", "plugins", "--disable", "in_app_browser"]
        if not tools or not tools.browser_role:
            return disabled
        path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser() / "config.toml"
        if not path.is_file():
            return disabled
        with path.open("rb") as source:
            config = tomllib.load(source)
        plugins = config.get("plugins", {})
        browser = "unified-computer-use@openai-bundled"
        if not plugins.get(browser, {}).get("enabled") or any(
            config.get("features", {}).get(name) is False for name in ("plugins", "computer_use", "in_app_browser")
        ):
            return disabled
        selected = [f"{json.dumps(name)}={{enabled={str(name == browser).lower()}}}"
                    for name, settings in plugins.items() if settings.get("enabled")]
        return ["-c", "plugins={" + ",".join(selected) + "}"]

    @staticmethod
    def arguments(route: Route, write: bool, tools: CodeTools | None = None, native_memory: bool = False,
                  endpoint: str | None = None, *, original: bool = False) -> list[str]:
        base = [] if original else PermissionPrompt.base_arguments(route.provider)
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
            return [*isolation, *base, "--strict-mcp-config", "--tools", allowed, *effort, *extensions]

        arguments = ["-c", "check_for_update_on_startup=false"]
        if original:
            arguments.extend(["-c", "project_doc_max_bytes=0"])
        if route.effort != "default":
            arguments.extend(["-c", f'model_reasoning_effort="{route.effort}"'])
        arguments.extend(base)
        if tools is None or tools.mcp_only:
            arguments.extend(["--disable", "shell_tool"])
        elif not write:
            arguments.extend(["-c", 'approval_policy="never"'])
        arguments.extend(["--enable" if native_memory else "--disable", "memories"])
        for flag in ("use_memories", "generate_memories"):
            arguments.extend(["-c", f"memories.{flag}={str(native_memory).lower()}"])
        arguments.extend(Providers.codex_browser_options(tools))
        for feature in ("apps", "multi_agent"):
            arguments.extend(["--disable", feature])
        proxy = endpoint or PromptTrace.codex_proxy()
        if proxy:
            arguments.extend(Providers.codex_proxy_arguments(proxy))
        return arguments + extensions

    @staticmethod
    def codex_proxy_arguments(proxy: str) -> list[str]:
        return [
            "-c", 'model_provider="agentoon"',
            "-c", 'model_providers.agentoon.name="agentoon"',
            "-c", f"model_providers.agentoon.base_url={json.dumps(proxy)}",
            "-c", 'model_providers.agentoon.wire_api="responses"',
            "-c", "model_providers.agentoon.requires_openai_auth=true",
            "-c", "model_providers.agentoon.supports_websockets=false",
        ]

    @staticmethod
    def command(route: Route, write: bool, tools: CodeTools | None = None,
                session: DomainSession | None = None, native_memory: bool = False,
                endpoint: str | None = None, *, full_access: bool = False, original: bool = False) -> list[str]:
        options = ["--model", route.name, *Providers.arguments(route, write, tools, native_memory, endpoint, original=original)]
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
                     *, trace_file: bool = False, full_access: bool = False, context_prefix: str = "", role_instructions: str = "",
                     cache_scope: tuple[str, ...] = (), original: bool = False) -> str:
        if original and not preview:
            raise ValueError("Original instructions are for local previews only")
        trace = PromptTrace(route.provider, preview, settings, tool_free=tools is None, trace_file=trace_file,
                            context_prefix=context_prefix, role_instructions=role_instructions, project=root, cache_scope=cache_scope,
                            permission=PermissionPrompt.worker_mode(route.provider, write, full_access))
        async with trace.listen(verbose or preview) as endpoint:
            env = os.environ.copy()
            if endpoint and route.provider == "claude":
                env["ANTHROPIC_BASE_URL"] = endpoint
                if preview:
                    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
                    env["ANTHROPIC_API_KEY"] = "local-preview"
            command = Providers.command(route, write, tools, session, native_memory, endpoint,
                                        full_access=full_access, original=original)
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

        desktop_port = os.environ.get("AGENTOON_DESKTOP_PORT")
        if desktop_port:
            if port is not None and port != int(desktop_port):
                raise ValueError(f"Desktop TermDeck is on port {desktop_port}, not {port}")
            env = {key: os.environ[key] for key in ("TERMDECK_SESSION_ID", "TERMDECK_DATA_DIR") if key in os.environ}
            return Client(StdioServerParameters(
                # -P: the project's own cwd must not shadow the package (stock has a termdeck/ folder).
                command=sys.executable, args=["-P", "-m", "termdeck", "--host", "127.0.0.1", "--port", desktop_port, "mcp"],
                env=env))
        command = os.path.expanduser(os.environ.get("AGENTOON_TERMDECK") or executable or "termdeck")
        env = {key: os.environ[key] for key in ("TERMDECK_SESSION_ID", "TERMDECK_PORT") if key in os.environ}
        if port is not None:
            env["TERMDECK_PORT"] = str(port)
        return Client(StdioServerParameters(command=command, args=["mcp"], env=env))

    # Reads that are safe to repeat ride out a TermDeck restart; anything that types or spawns is not retried.
    RETRIED_TOOLS = frozenset({"session_status", "wait_for_response", "get_session"})
    UNREACHABLE = "cannot reach TermDeck"
    RESTART_GRACE_SECONDS = 180.0
    UNBLOCK_POLL_SECONDS = 3.0

    @classmethod
    async def call(cls, client: Client, tool: str, **arguments: object) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + cls.RESTART_GRACE_SECONDS
        while True:
            reply = await client.call_tool(tool, arguments)
            if not reply.is_error:
                break
            message = reply.content[0].text
            if tool == "close_session" and f"DELETE /api/sessions/{arguments['session_id']} answered 404:" in message:
                return {}
            if tool in cls.RETRIED_TOOLS and cls.UNREACHABLE in message and loop.time() < deadline:
                await asyncio.sleep(2)
                continue
            raise RuntimeError(f"TermDeck {tool}: {message}")
        if not isinstance(reply.structured_content, dict):
            raise TypeError(f"Invalid TermDeck reply for {tool}")
        return reply.structured_content

    @classmethod
    async def deliver_when_unblocked(cls, client: Client, task: Path, launched: dict[str, Any],
                                     prompt: str) -> dict[str, Any]:
        """The first prompt did not go in -- a dialog in the new terminal took the screen. TermDeck has
        flagged the terminal for attention; wait for the person to answer it there, then send the prompt.

        A blocked attempt types nothing, so trying again until it goes in is safe.
        """
        session_id = launched["session_id"]
        reason = launched.get("delivery_detail") or "the terminal is not ready for the prompt"
        Progress(task).report_progress(f"Waiting for you in terminal {session_id}: {reason}"[:160])
        while True:
            await asyncio.sleep(cls.UNBLOCK_POLL_SECONDS)
            status = await cls.call(client, "session_status", session_id=session_id)
            if status.get("running") is False or status.get("status") in {"completed", "error", "closed", "dead"}:
                raise RuntimeError(f"TermDeck session {session_id} ended before its first prompt went in ({reason})")
            delivery = await cls.call(client, "send_prompt", session_id=session_id, text=prompt)
            if delivery.get("prompt_submitted") is not False and delivery.get("delivery") != "failed":
                if not delivery.get("since"):
                    raise RuntimeError(f"First prompt to TermDeck session {session_id} is unconfirmed; inspect it")
                Progress(task).report_progress("Working")
                return {**launched, **delivery, "session_id": session_id}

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
        from agentoon.work_tools import QuestionStore

        session_id = receipt["session_id"]
        binding = Completion.model_validate(receipt["completion"]) if "completion" in receipt else None
        store = QuestionStore(project, task)
        if binding and binding.path(project, task).parent / ".termdeck.json" != pending:
            raise ValueError("Mismatched completion turn")
        next_check = 0.0
        while True:
            if binding:
                reply = binding.path(project, task)
                with binding.question_guard(project, task):
                    current = binding.receipt(project, task)
                    if current["session_id"] != session_id:
                        raise ValueError("Mismatched completion session")
                    receipt.clear()
                    receipt.update(current)
                    binding.recover_retirement(project, task, receipt)
                    binding.recover_locked(project, task, binding.round(receipt))
                    question = Question.load(project, task)
                    if (question and question.number is not None
                            and (not question.owner or question.owner.completion != binding)):
                        question = None
                    if reply.exists():
                        if "waiting" in receipt or question:
                            raise RuntimeError("Reply conflicts with pending question")
                        return project.read(reply)
                    if question and question.number is not None:
                        store.verify(question)
                    if question and "waiting" not in receipt:
                        receipt["waiting"] = question.token
                        store.save_receipt(pending, receipt)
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
            if not question or question.token != receipt.get("waiting", question.token):
                raise RuntimeError("Check the pending question and terminal before resuming")
            Progress(task).report_progress("Waiting for your answer")
            if question.number is not None:
                if not binding:
                    raise ValueError("A numbered worker question needs a matching completion")
                await cls.numbered_answer(store, binding, question, slots)
                continue
            await cls.legacy_answer(client, store, binding, pending, receipt, question, next_check, slots)

    @classmethod
    async def numbered_answer(cls, store: "QuestionStore", binding: Completion, original: Question,
                              slots: asyncio.Semaphore | None) -> None:
        from agentoon.deck import Deck

        if original.number is None:
            raise ValueError("Expected a numbered question")
        task, project = store.task, store.project
        released = slots is not None and original.blocking
        if released and slots:
            slots.release()
        try:
            while True:
                with binding.question_guard(project, task):
                    latest = binding.receipt(project, task)
                    if not original.owner or latest["session_id"] != original.owner.session:
                        raise ValueError("Mismatched completion session")
                    binding.recover_retirement(project, task, latest)
                    question = Question.load(project, task)
                    if (binding.round(latest) != original.owner.round or not question
                            or question.token != original.token or question.number != original.number):
                        return
                    if question.answer and not question.sending:
                        break
                await asyncio.sleep(0.5)
        finally:
            if released and slots:
                await slots.acquire()
        with binding.question_guard(project, task):
            question = Question.load(project, task)
            if (not question or question.token != original.token or question.number != original.number
                    or not question.answer or question.sending):
                return
            store.verify(question)
            if question.owner != original.owner or question.terminal is None:
                raise ValueError("Question binding changed")
            store.claim_answer(question)
        route = f"at/questions/{question.number}/deliver?" + urlencode({"project": question.terminal.project})
        deck = Deck(project.root, binding.termdeck_port or project.termdeck_port)
        try:
            await deck.request(route, {"task": binding.owner, "claim": question.claim})
        except (RuntimeError, TimeoutError):
            return

    @classmethod
    async def legacy_answer(cls, client: Client, store: "QuestionStore", binding: Completion | None,
                            pending: Path, receipt: dict[str, Any], original: Question, next_check: float,
                            slots: asyncio.Semaphore | None) -> None:
        project, task = store.project, store.task
        session_id = receipt["session_id"]
        if "waiting" not in receipt:
            receipt["waiting"] = original.token
            Workspace.save(pending, json.dumps(receipt))
        release = slots is not None and (not binding or original.blocking)
        if release and slots:
            slots.release()
        try:
            while True:
                question = Question.load(project, task)
                if not question or question.token != original.token or question.sending:
                    raise RuntimeError("Check the pending question and terminal before resuming")
                if question.answer:
                    break
                if binding:
                    next_check = await cls.check_worker(client, session_id, next_check, binding.path(project, task))
                await asyncio.sleep(1)
        finally:
            if release and slots:
                await slots.acquire()
        with Completion.question_guard(project, task):
            question = Question.load(project, task)
            if (not question or question.number is not None or question.token != original.token
                    or question.sending or not question.answer):
                raise RuntimeError("Check the pending question and terminal before resuming")
            question.sending = True
            question.save(task)
        delivery = await cls.call(client, "send_prompt", session_id=session_id,
                                  text=f"User answer to {question.question}\n{question.answer}")
        with Completion.question_guard(project, task):
            current = Question.load(project, task)
            if not current or current.token != question.token:
                raise RuntimeError("Check the pending question and terminal before resuming")
            if delivery.get("delivery") == "failed" or delivery.get("prompt_submitted") is False:
                current.sending = False
                current.answer = ""
                current.save(task)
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
                store.path(Question.filename).unlink()
        Progress(task).report_progress("Continuing with your answer")

    @staticmethod
    def question_generation(launched: dict[str, Any], route: Route, project: Path,
                            expected_slug: str, requested_conversation: str) -> QuestionTerminal | None:
        try:
            generation = QuestionTerminal.from_native(launched, project)
        except (ValueError, KeyError, TypeError):
            return None
        if (not expected_slug or generation.project != expected_slug or generation.provider != route.provider
                or (requested_conversation and generation.conversation != requested_conversation)):
            return None
        return generation

    @classmethod
    async def run(cls, root: Path, task: Path, route: Route, prompt: str, write: bool, reply: Path, tools: CodeTools | None = None,
                  session: DomainSession | None = None, native_memory: bool = False, verbose: bool = False,
                  settings: Prompt | None = None, *, deck: Deck | None = None, executable: str | None = None,
                  label: TaskLabel, kind: str = "task", context_prefix: str = "", role_instructions: str = "", cache_scope: tuple[str, ...] = (),
                  slots: asyncio.Semaphore | None = None, completion: Completion | None = None) -> str:
        project = Workspace(root)
        lock_path = project.checked((reply.parent / ".watch.lock").relative_to(project.root))
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("Another Agentoon process is already waiting for this worker") from error
            pending = reply.parent / ".termdeck.json"
            record = reply.with_suffix(".agent.json")
            resume = pending.exists()
            if completion and completion.path(project, task) != reply:
                raise ValueError("Mismatched completion reply")
            if not resume and not completion:
                raise ValueError("New TermDeck workers require completion binding")
            mode = PermissionPrompt.worker_mode(route.provider, write, bool(deck and deck.full_access))
            trace = PromptTrace(route.provider, permission=mode, settings=None if resume else settings,
                                tool_free=tools is None, trace_file=deck is not None,
                                context_prefix="" if resume else context_prefix, role_instructions="" if resume else role_instructions,
                                project=root, cache_scope=cache_scope)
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
                    placement = {**deck.scope, "origin_session": deck.session} if deck else {}
                    requested_conversation = session.session_id if session else ""
                    arguments = Providers.arguments(route, write, tools, native_memory, endpoint)
                    if route.provider == "codex" and mode == "full-access" and session and session.session_id:
                        if "--add-dir" in arguments:
                            offset = arguments.index("--add-dir")
                            del arguments[offset:offset + 2]
                    launched = await cls.call(
                        client, "spawn_agent", model=route.provider, model_name=route.name, permission=mode,
                        title=label.launch_title(kind), description=label.description, prompt=prompt, cwd=str(root), **placement,
                        session_ref=requested_conversation,
                        additional_args=shlex.join(arguments),
                    )
                    if launched.get("prompt_submitted") is False or launched.get("delivery") == "failed":
                        launched = await cls.deliver_when_unblocked(client, task, launched, prompt)
                    receipt = {"session_id": launched["session_id"], "since": launched["since"], "route": route.model_dump()}
                    receipt["completion"] = completion.model_dump()
                    if trace.output:
                        receipt["trace_path"] = trace.output.name
                    if os.environ.get("AGENTOON_DESKTOP_PORT"):
                        generation = cls.question_generation(
                            launched, route, project.root, placement.get("project") or os.environ.get("TERMDECK_PROJECT", ""),
                            requested_conversation)
                        if generation is not None:
                            receipt[QuestionTerminal.receipt_key] = generation.model_dump()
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
