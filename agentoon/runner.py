import asyncio
import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from copy import copy
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import uuid4

from pydantic import TypeAdapter

from agentoon.code_tools import CodeTools
from agentoon.completion import Completion
from agentoon.config import CONFIG, Assignment, Route, Scope
from agentoon.deck import Deck
from agentoon.instructions import Instructions
from agentoon.labels import TaskLabel
from agentoon.progress import Progress
from agentoon.providers import Providers, TermDeck
from agentoon.responses import Plan, Result
from agentoon.workspace import ASSIGNMENT, GOAL, SESSION, Context, DomainSession, Step, Workspace


class Runner:
    plan_names: tuple[str, ...] = ("plan.json", "follow-up.json")

    def __init__(self, project: Workspace, write: bool = False, debug: bool = False, deck: Deck | None = None) -> None:
        self.deck = deck
        self.project = copy(project)
        self.project.interactive = deck is not None
        if deck is not None:
            self.project.termdeck_port = deck.port
        self.write = write
        self.debug = debug
        self.slots = asyncio.Semaphore(project.config.parallelism)

    def routing(self) -> str:
        return Instructions.read("routing", root=self.project.root)

    def can_delegate(self, task: Path, context: Context, final: bool) -> bool:
        depth = len(task.relative_to(self.project.top_task(task)).parts)
        return context.kind in {"task", "domain"} and not final and depth < self.project.config.max_depth

    def role_instructions(self, task: Path, context: Context, first: bool = True, final: bool = False) -> str:
        sections = partial(Instructions.read, root=self.project.root)
        interactive = self.project.backend == "termdeck"
        blocks = [sections("operations" if context.kind == "ops" else context.kind)]
        if context.kind in {"task", "domain"}:
            blocks.append(sections("memory"))
        blocks.append(sections("completion" if interactive else "response"))
        if interactive:
            blocks.append(sections("question"))
        if context.kind == "code":
            blocks.append(sections("edit" if self.write else "inspect"))
            if self.debug:
                blocks.append(sections("debug"))
        if not first:
            blocks.append(sections("synthesis"))
        if self.can_delegate(task, context, final):
            blocks.append(sections("specialists"))
            blocks.append(sections("submit" if interactive else "plan", limit=self.project.config.max_children))
            blocks.append(self.routing())
            if context.kind == "task" and context.packages and first:
                blocks.append(sections("consult" if interactive else "required"))
        return Instructions.join(*blocks)

    def context_prefix(self, task: Path, context: Context, first: bool = True, final: bool = False) -> str:
        blocks = [context.project_instructions]
        if context.kind == "code":
            blocks.append(Instructions.design_skills())
        blocks.extend([context.role_guidance, context.project_knowledge, context.knowledge, context.memory])
        if context.kind in {"domain", "code"} and context.packages and context.packages[0].startswith("@"):
            blocks.append(f"Source root: {self.project.source_root(context.packages[0])}")
        blocks.append(self.project.prompt_identity(task))
        if context.kind == "reader":
            blocks.append(f"Source package: {context.packages[0]}")
        elif context.packages:
            blocks.append(f"Packages: {json.dumps(context.packages)}")
        if self.can_delegate(task, context, final):
            blocks.append(self.project.prompt_directory(task))
        return Instructions.join(*blocks)

    @staticmethod
    def prompt(context: Context, results: dict[str, str] | None = None) -> str:
        prompt = f"Follow-up to {context.follow_up}: {context.goal}" if context.follow_up else context.goal
        if results is not None:
            prompt += "\n\nChild answers:\n" + json.dumps(results, ensure_ascii=False)
        return prompt

    def code_tools(self, context: Context, task: Path, completion: Completion | None = None) -> CodeTools:
        source = None
        if context.kind in {"domain", "code"} and context.packages and context.packages[0].startswith("@"):
            source = self.project.source_root(context.packages[0])
        tools = CodeTools(self.project.root, self.project.config.tools, self.write and context.kind == "code",
                          self.debug and context.kind == "code", source=source,
                          operations_only=context.kind in {"task", "ops", "reader"})
        tools.add_role_integrations(context.kind)
        owner = self.project.task_name(task)
        if context.kind == "reader":
            tools.add_reader(self.project.root, owner)
        else:
            privileged = self.write and self.deck is not None and self.deck.full_access and context.kind == "ops"
            tools.add_operations(self.project.root, owner, privileged)
        if self.project.backend == "termdeck":
            server = "agentoon_reader" if context.kind == "reader" else "agentoon_ops"
            tools.servers[server]["args"].append("--interactive")
            if completion:
                tools.servers[server]["args"].extend(["--completion", completion.model_dump_json()])
        return tools

    def route(self, task: Path, context: Context, *, preview: bool = False) -> Route:
        if context.route:
            return context.route
        saved = self.project.assignment(task, self.project.task_scope(task) if (task / CONFIG).is_file() else Scope())
        if saved and isinstance(saved.model, str) and ":" in saved.model and isinstance(saved.effort, str):
            return Workspace.exact_assignment(Scope(model=saved.model, effort=saved.effort)).route
        for name in (".termdeck.json", ".final.agent.json", ".follow-up.json.agent.json", ".plan.json.agent.json"):
            path = task / name
            if path.is_file() and (receipt := json.loads(self.project.read(path))).get("route"):
                return Route.model_validate(receipt["route"])
        available = self.project.config.fresh_available(self.project.termdeck_port)
        route = self.project.config.select_fresh(context.choice, available)
        if not preview:
            assignment = Assignment(model=f"{route.provider}:{route.name}", effort=route.effort, route=route)
            Workspace.save(task / ASSIGNMENT, assignment.model_dump_json())
        return route

    async def preview(self, task: Path, context: Context, *, original: bool = False) -> None:
        route = (self.project.session(task).route if (task / SESSION).exists()
                 else self.route(task, context, preview=True))
        await Providers.direct(self.project.root, route, self.prompt(context), self.write and context.kind == "code",
                               self.code_tools(context, task), native_memory=self.project.config.native_memory, preview=True,
                               settings=None if original else self.project.config.prompt, original=original,
                               role_instructions="" if original else self.role_instructions(task, context),
                               context_prefix="" if original else self.context_prefix(task, context),
                               cache_scope=context.cache_scope)

    async def ask(self, task: Path, reply: Path, results: dict[str, str] | None = None, final: bool = False) -> Plan | Result:
        async with self.slots:
            Progress(task).report_progress("Reviewing child results" if results else "Working")
            context = self.project.context(task)
            if reply.parent != task:
                context.goal = self.project.read(reply.parent / GOAL)
                context.follow_up = task.name
            termdeck = self.project.backend == "termdeck"
            completion = Completion.prepare(self.project, task, reply, results is None, final, self.write) if termdeck else None
            cached = reply.exists() and not (termdeck and (reply.parent / ".termdeck.json").exists())
            session = None
            if cached:
                text = self.project.read(reply)
            else:
                prompt = self.prompt(context, results)
                prefix = self.context_prefix(task, context, results is None, final)
                if context.kind == "domain" or (context.kind == "code" and len(context.packages) == 1):
                    session = self.domain_session(task, context)
                route = session.route if session else self.route(task, context)
                native_memory = self.project.config.native_memory
                tools = self.code_tools(context, task, completion)
                allow_edits = self.write and context.kind == "code"
                print(f"{task.relative_to(self.project.root)} → {route.provider} {route.name} {route.effort}",
                      flush=True)
                if termdeck:
                    text = await TermDeck.run(
                        self.project.root, task, route, prompt, allow_edits, reply, tools, session, native_memory,
                        self.project.verbose, settings=self.project.config.prompt, deck=self.deck,
                        label=self.project.task_label(task, context.packages), kind=context.kind, slots=self.slots, completion=completion,
                        executable=self.project.config.tools.termdeck, context_prefix=prefix, cache_scope=context.cache_scope,
                        role_instructions=self.role_instructions(task, context, results is None, final),
                    )
                else:
                    text = await Providers.direct(
                        self.project.root, route, prompt, allow_edits, tools, session, native_memory,
                        self.project.verbose, settings=self.project.config.prompt, context_prefix=prefix,
                        role_instructions=self.role_instructions(task, context, results is None, final), cache_scope=context.cache_scope,
                    )
            data = TypeAdapter(dict[str, object]).validate_json(text.strip().removeprefix("```json").removesuffix("```").strip())
            if not cached and not termdeck:
                if any(data.get(field) for field in ("memory", "memory_updates", "package_memory")):
                    raise ValueError("Only tasks and domain owners can record notes through remember")
                if session:
                    Workspace.save(task / SESSION, session.model_dump_json())
                Workspace.save(reply, text)
            trusted = Completion.accepted(self.project, task, reply, text, results is None, final, self.write)
            return self.validate_response(task, context, data, results is None, final, trusted=trusted)

    def domain_session(self, task: Path, context: Context) -> DomainSession:
        permissions = {**self.delegation_settings(), "debug": self.debug} if context.kind == "code" else None
        if (task / SESSION).exists():
            saved = self.project.session(task)
            if saved.package != context.packages[0]:
                raise ValueError("Saved session belongs to another domain")
            if saved.coder_permissions != permissions:
                raise ValueError("Resume the coder with its original permissions")
            return saved
        if context.follow_up:
            raise ValueError(f"Missing session for {context.follow_up}")
        return DomainSession(package=context.packages[0], route=self.route(task, context), coder_permissions=permissions,
                             backend=self.project.backend, native_memory=self.project.config.native_memory)

    def validate_response(self, task: Path, context: Context, data: dict[str, object],
                          first: bool, final: bool, *, delegate: bool = False, trusted: bool = False) -> Result | Plan:
        mode = "checkpoint" if trusted else "delegate" if delegate else None
        if not delegate and "children" not in data and isinstance(data.get("answer"), dict) and data["answer"]:
            data = {**data, "answer": json.dumps(data["answer"], ensure_ascii=False)}
        response = Plan.model_validate(data, context=mode) if "children" in data else Result.model_validate(data)
        owners = set(context.packages) if context.kind == "domain" else set()
        if any(edit.op != "add" for edit in response.memory_updates):
            raise ValueError("Append a superseding correction instead of editing memory")
        if response.memory_updates and (not owners or response.package_memory):
            raise ValueError("Memory updates require one owning domain and one edit format")
        if response.package_memory.keys() - owners:
            raise ValueError("Only a domain worker can record notes for its own folder")
        required = set(context.packages) if first and context.kind == "task" else set()
        if isinstance(response, Result):
            if required:
                raise ValueError("First request must consult the assigned domains")
            return response

        delegated = self.validate_plan(task, context, response, final=final, delegate=delegate, trusted=trusted)
        if required and delegated != {self.project.package(name) for name in required}:
            raise ValueError("Supply one domain request per assigned package")
        return response

    def validate_plan(self, task: Path, context: Context, plan: Plan, *, final: bool = False,
                      delegate: bool = False, checkpoint: Path | None = None, trusted: bool = False) -> set[Path]:
        depth = len(task.relative_to(self.project.top_task(task)).parts)
        if final or context.kind in {"code", "ops", "reader"} or depth >= self.project.config.max_depth:
            raise ValueError(f"Unexpected subtask plan in {task}")
        if len(plan.children) > self.project.config.max_children:
            raise ValueError("Plan exceeds max_children")
        delegated: set[Path] = set()
        available: dict[str, list[str]] | None = None
        for step in plan.children:
            if step.follow_up:
                package = self.project.resolve_follow_up(task, step)
                role, _ = self.project.task_ownership(task / step.target)
                step = step.model_copy(update={"kind": role, "packages": [package]})
            packages = context.packages if step.packages is None else step.packages
            if step.kind is None:
                raise ValueError("Specify a kind for each child task")
            if step.kind in {"code", "reader"}:
                if context.kind != "domain" or len(packages) != 1 or packages != context.packages:
                    raise ValueError("Only the owning domain can request its own reader or coder")
                if step.kind == "reader" and not step.packages:
                    raise ValueError("Specify the owning package for the reader")
            elif step.kind == "domain":
                if len(packages) != 1:
                    raise ValueError("Specify exactly one package per domain request")
                owner = self.project.package(packages[0])
                if owner in delegated or (context.kind == "domain" and owner == self.project.package(context.packages[0])):
                    raise ValueError("Combine related questions for a domain in one request")
                delegated.add(owner)
            elif step.kind == "ops":
                if step.packages:
                    raise ValueError("Ops workers take a goal without package ownership")
                packages = step.packages = []
            elif context.kind == "domain" or len(plan.children) == 1:
                raise ValueError("A single delegation must be a domain, reader, ops or code request")
            for package in packages:
                self.project.package(package)
            if step.kind == "task" and step.packages is None:
                step.packages = []
            folder = self.project.checked((task / step.target).relative_to(self.project.root))
            if checkpoint and folder.exists():
                if step.follow_up:
                    state = self.turn(folder, self.turn_id(checkpoint))
                else:
                    self.check_child(folder, step)
                    state = folder
                self.validate_checkpoints(folder, state)
            elif step.name and folder.exists():
                if not delegate or not self.deck or step.kind != "domain" or folder not in task.iterdir():
                    raise FileExistsError(folder)
                self.check_delegation(folder, step, packages)
            elif not step.follow_up:
                if delegate:
                    TaskLabel.validate_child(step.target, step.description)
                if checkpoint or trusted:
                    self.project.task_settings(folder, step)
                    self.project.exact_assignment(step)
                else:
                    if available is None:
                        available = self.project.config.fresh_available(self.project.termdeck_port)
                    if step.effort is None and step.model in available:
                        efforts = available[step.model]
                        step.effort = "medium" if "medium" in efforts else efforts[0]
                    assignment = self.project.validate_choice(folder, step, available)
                    step.model, step.effort = assignment.model, assignment.effort
        return delegated

    def turn_id(self, plan_path: Path) -> str:
        return hashlib.sha256(str(plan_path.relative_to(self.project.root)).encode()).hexdigest()

    def validate_checkpoints(self, task: Path, state: Path) -> None:
        if (state / "result.json").is_file():
            return
        context = self.project.context(task)
        if (task / SESSION).is_file():
            self.domain_session(task, context)
        else:
            self.route(task, context, preview=True)
        for name in self.plan_names:
            path = state / name
            if path.is_file():
                plan = Plan.model_validate_json(self.project.read(path), context="checkpoint")
                self.validate_plan(task, context, plan, checkpoint=path)

    def check_delegation(self, folder: Path, step: Step, packages: list[str]) -> None:
        if ((folder / "result.json").exists() or (folder / ".run.json").exists()
                or not (folder / "plan.json").is_file() or not (folder / SESSION).is_file()):
            raise FileExistsError(f"Expected an unfinished delegated domain plan: {folder}")
        saved = self.project.session(folder)
        if saved.backend != "termdeck" or [saved.package] != packages:
            raise ValueError(f"Saved domain session disagrees with request: {folder}")
        self.check_child(folder, step)
        settings = folder / ".delegate.json"
        if settings.exists() and json.loads(self.project.read(settings)) != self.delegation_settings():
            raise ValueError("Reissue with the original write and permission flags")
        self.validate_checkpoints(folder, folder)

    def delegation_settings(self) -> dict[str, bool]:
        return {"write": self.write, "full_access": bool(self.deck and self.deck.full_access)}

    def record(self, task: Path, response: Result | Plan, reply: Path, plan_name: str) -> None:
        batches: list[tuple[Path, str]] = []
        if response.memory_updates:
            owner = self.project.package(self.project.session(task).package)
            batches.append((owner, "\n".join(edit.text for edit in response.memory_updates)))
        if response.memory:
            batches.append((task, response.memory))
        for name, note in response.package_memory.items():
            batches.append((self.project.package(name), note))
        self.record_memory(reply, batches)
        filename = plan_name if isinstance(response, Plan) else "result.json"
        Workspace.save(reply.parent / filename, response.model_dump_json(indent=2, exclude_none=True, by_alias=True) + "\n")
        if isinstance(response, Result):
            self.project.mark(task, "done")
        reply.unlink(missing_ok=True)
        reply.with_suffix(".accepted.json").unlink(missing_ok=True)
        reply.with_suffix(".memory").unlink(missing_ok=True)

    def record_memory(self, reply: Path, batches: list[tuple[Path, str]]) -> None:
        checkpoint = reply.with_suffix(".memory")
        batches = [(folder, note.strip()) for folder, note in batches if note.strip()]
        expected = [{"folder": str(folder.relative_to(self.project.root)), "note": note,
                     "hash": hashlib.sha256(("\n" + note + "\n").encode()).hexdigest()}
                    for folder, note in batches]
        if checkpoint.exists():
            state = json.loads(checkpoint.read_text(encoding="utf-8"))
            if state["batches"] != expected:
                raise ValueError("Reply memory checkpoint does not match response")
        else:
            state = {"batches": expected, "done": 0, "boundary": None}
            Workspace.save(checkpoint, json.dumps(state, ensure_ascii=False))
        for index in range(state["done"], len(batches)):
            folder, note = batches[index]
            folder = self.project.checked(folder.relative_to(self.project.root))
            if folder.parent == self.project.root / ".agentoon/sources":
                folder.mkdir(parents=True, exist_ok=True)
            self.project.create_memory(folder)
            path = self.project.memory_path(folder, "memory.md")
            frame = ("\n" + note + "\n").encode("utf-8")
            delivered = False
            if state["boundary"] is not None:
                with path.open("rb") as stream:
                    stream.seek(state["boundary"])
                    delivered = frame in stream.read()
                if path.stat().st_size < state["boundary"]:
                    raise ValueError("Reply memory log was truncated")
            else:
                state["boundary"] = path.stat().st_size
                Workspace.save(checkpoint, json.dumps(state, ensure_ascii=False))
            if not delivered:
                self.project.append_memory(folder, note)
            state["done"] = index + 1
            state["boundary"] = None
            Workspace.save(checkpoint, json.dumps(state, ensure_ascii=False))

    def check_child(self, folder: Path, step: Step) -> None:
        local = self.project.task_scope(folder)
        assignment = self.project.assignment(folder, local)
        if assignment:
            local.model, local.effort = assignment.model, assignment.effort
        if step.effort is None and step.model == local.model:
            step.effort = local.effort
        expected = Scope(kind=step.kind, packages=step.packages, model=step.model, effort=step.effort)
        if self.project.read(folder / GOAL) != step.goal or local != expected:
            raise ValueError(f"Existing task disagrees with plan: {folder}")

    def prepare_child(self, task: Path, step: Step) -> Path:
        folder = self.project.checked((task / step.target).relative_to(self.project.root))
        if step.follow_up:
            self.project.resolve_follow_up(task, step)
            if self.project.task_ownership(folder)[0] == "code":
                self.domain_session(folder, self.project.context(folder))
            return folder
        if step.kind == "code" and not self.write:
            execution = task / ".delegate.json"
            if execution.is_file() and json.loads(self.project.read(execution))["write"]:
                raise ValueError("A saved implementation plan requires --write")
        if not folder.exists():
            self.project.create_scope(folder, step, step.goal, assignment=self.project.exact_assignment(step))
            if self.deck and step.kind == "domain":
                Workspace.save(folder / ".delegate.json", json.dumps(self.delegation_settings()))
        else:
            self.check_child(folder, step)
        if not (folder / "result.json").exists() and not (folder / SESSION).exists():
            self.route(folder, self.project.context(folder))
        return folder

    def turn(self, task: Path, key: str, goal: str | None = None) -> Path:
        if not key.isalnum():
            raise ValueError("Invalid turn identifier")
        state = self.project.checked((task / ".turns" / key).relative_to(self.project.root))
        if self.project.context(task).kind not in {"domain", "code"}:
            raise ValueError("Follow-ups require the original domain or coder")
        if goal is not None:
            state.mkdir(parents=True, exist_ok=True)
            if (state / GOAL).exists() and self.project.read(state / GOAL) != goal:
                raise ValueError("Follow-up goal disagrees with the saved turn")
            Workspace.save(state / GOAL, goal)
        return state

    async def dispatch(self, task: Path, plan: Plan, turn_id: str) -> dict[str, str]:
        answers: dict[str, str] = {}
        children = [self.prepare_child(task, step) for step in plan.children]
        Progress(task).report_progress("Waiting for workers")
        states = [self.turn(folder, turn_id, step.goal) if step.follow_up else folder
                  for folder, step in zip(children, plan.children, strict=True)]
        workers = [self.solve_steps(folder, state) for folder, state in zip(children, states, strict=True)]
        outcomes = await asyncio.gather(*workers, return_exceptions=True)
        for folder, outcome in zip(children, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                outcome.add_note(f"Child task {folder}")
                raise outcome
            answers[folder.name] = outcome.answer
        return answers

    async def solve_steps(self, task: Path, state: Path) -> Result:
        result_path = state / "result.json"
        if result_path.exists():
            return Result.model_validate_json(self.project.read(result_path))
        self.project.mark(task, "active")
        Progress(task).report_progress("Queued")
        answers: dict[str, str] = {}
        for plan_name in self.plan_names:
            plan_path = state / plan_name
            if plan_path.exists():
                plan = Plan.model_validate_json(self.project.read(plan_path), context="checkpoint")
            else:
                reply = state / f".{plan_name}.reply"
                response = await self.ask(task, reply, answers or None)
                self.record(task, response, reply, plan_name)
                if isinstance(response, Result):
                    return response
                plan = response
            for name, answer in (await self.dispatch(task, plan, self.turn_id(plan_path))).items():
                if name in answers:
                    answers[name] += "\nFollow-up: " + answer
                else:
                    answers[name] = answer

        reply = state / ".final.reply"
        summary = await self.ask(task, reply, answers, final=True)
        self.record(task, summary, reply, "follow-up.json")
        return summary

    @contextmanager
    def report_activity(self, task: Path) -> Iterator[None]:
        from agentoon.project_map import ProjectMap

        with ExitStack() as markers:
            for folder in self.project.task_chain(task)[1:]:
                markers.enter_context(NamedTemporaryFile(dir=folder, prefix=f".agentoon-run-{os.getpid()}-"))
            if ProjectMap.archiving(self.project.top_task(task)):
                raise ValueError("This task is being finished or archived")
            yield

    def delegated_pending_state(self, task: Path) -> Path:
        if (task / ".termdeck.json").is_file() and not (task / "result.json").exists():
            return task
        turns = self.project.checked(task.relative_to(self.project.root) / ".turns")
        pending = [turn for turn in turns.glob("*") if not turn.is_symlink() and turn.is_dir()
                   and (turn / ".termdeck.json").is_file() and not (turn / "result.json").exists()]
        if not pending:
            raise ValueError("No live worker receipt to reattach")
        if len(pending) > 1:
            raise ValueError("Multiple pending worker turns")
        return pending[0]

    async def reattach_delegated(self, task: Path) -> Result:
        with self.report_activity(task):
            state = self.delegated_pending_state(task)
            self.validate_checkpoints(task, state)
            return await self.solve_steps(task, state)

    async def run(self, task: Path, action: Literal["run", "resume", "follow-up"], goal: str | None = None) -> Result:
        with self.report_activity(task):
            pending = task / ".follow-up"
            state = task
            if action == "follow-up":
                if self.project.task_ownership(task)[0] == "code":
                    raise ValueError("Send coder follow-ups through the owning domain")
                if pending.exists():
                    raise ValueError("Resume the pending follow-up first")
                step = Step(follow_up=task.name, goal=goal)
                self.project.resolve_follow_up(task.parent, step)
                state = self.turn(task, uuid4().hex, step.goal)
            elif action == "resume" and pending.exists():
                state = self.turn(task, self.project.read(pending))
            execution = state / ".run.json"
            settings = {"write": self.write, "debug": self.debug, "backend": self.project.backend}
            if self.project.config.native_memory:
                settings["native_memory"] = True
            if action == "resume":
                if not execution.is_file():
                    raise ValueError("No saved run settings; resume the delegated domain that owns this worker")
                if json.loads(self.project.read(execution)) != settings:
                    raise ValueError("Resume with the original backend, native memory, write and debug settings")
                self.validate_checkpoints(task, state)
            else:
                if execution.exists() or any((state / file).exists() for file in ("plan.json", "result.json", ".reply", ".termdeck.json")):
                    raise ValueError("Task already started. Resume it or create a new task.")
                context = self.project.context(task)
                if action == "run":
                    self.route(task, context)
                Workspace.save(execution, json.dumps(settings))
                if action == "follow-up":
                    Workspace.save(pending, state.name)
            result = await self.solve_steps(task, state)
            if state != task:
                pending.unlink()
            return result
