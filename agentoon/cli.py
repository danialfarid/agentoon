import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from agentoon.complexity import SourceMetrics
from agentoon.config import CONFIG, Scope
from agentoon.deck import Deck
from agentoon.digestion import Digester
from agentoon.responses import Plan
from agentoon.runner import Runner
from agentoon.workspace import GOAL, Workspace


class CommandLine:
    @staticmethod
    def add_routing(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
        parser.add_argument("--model", required=required, help="Project model as provider:ID")
        parser.add_argument("--effort", required=required, help="Named provider reasoning effort")

    @staticmethod
    def parser() -> argparse.ArgumentParser:
        trace = argparse.ArgumentParser(add_help=False)
        trace.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS,
                           help="Log API prompts to stderr (temporary files for deck). With show, preview locally.")
        parser = argparse.ArgumentParser(prog="agentoon", parents=[trace])
        parser.add_argument("--root", type=Path, default=Path.cwd(), help="Target project root")
        commands = parser.add_subparsers(dest="action", required=True)
        commands.add_parser("init", help="Create root configuration, memory and tasks directory")
        register = commands.add_parser("termdeck", help="Initialize if needed and register this project in TermDeck")
        register.add_argument("--port", type=int)
        deck = commands.add_parser("deck", parents=[trace], help="Run a grouped task from a TermDeck terminal")
        deck.add_argument("name")
        CommandLine.add_routing(deck, required=True)
        deck.add_argument("--write", action="store_true", help="Enable implementation by coding workers")
        deck.add_argument("--permission", choices=("edits", "full-access"), default="edits",
                          help="Coding worker permissions. Coordinators and domains stay read-only.")
        delegate = commands.add_parser("delegate", parents=[trace], help="Dispatch an approved plan from an interactive TermDeck task")
        delegate.add_argument("name")
        delegate.add_argument("--list", action="store_true", help="List available models, efforts, domains and conversations")
        delegate.add_argument("--write", action="store_true", help="Enable implementation by coding workers")
        delegate.add_argument("--permission", choices=("edits", "full-access"), default="edits")
        digest = commands.add_parser("digest", parents=[trace], help="Consolidate changed short-term notes")
        digest.add_argument("folder", nargs="?", type=Path, help="Limit to one project-relative scope")
        digest.add_argument("--due", action="store_true", help="Apply idle, daily and maximum interval triggers")
        commands.add_parser("watch", parents=[trace], help="Check scheduled digestion every minute in the foreground")
        commands.add_parser("map", help="Refresh and print the project overview without digestion")
        tasks = commands.add_parser("tasks", help="List unarchived tasks and worker activity as JSON")
        tasks.add_argument("--owner", help="Only this domain's tasks, or . for project tasks")
        archive = commands.add_parser("archive", allow_abbrev=False, help="Review and archive one approved done tree")
        archive.add_argument("name")
        archive.add_argument("--approve", action="store_true", required=True, help="Confirm approval for this task only")
        finish = commands.add_parser("finish", help="Mark an interactive task done without archiving it")
        finish.add_argument("name")
        finish.add_argument("summary")
        ops = commands.add_parser("ops", help="Serve Ops over MCP stdio or call one operation with JSON stdin")
        ops.add_argument("--task", required=True)
        ops.add_argument("--completion", help=argparse.SUPPRESS)
        ops.add_argument("--interactive", action="store_true")
        ops.add_argument("--write", action="store_true", help="Allow jobs, reservations, files and configured hosts")
        ops.add_argument("operation", nargs="?")
        commands.add_parser("memory-stats", help="Show per-scope memory sizes, limits and history")
        commands.add_parser("prompts", help="Show the editable Agentoon prompt directory")
        board = commands.add_parser("board", help="Open the local project task board")
        board.add_argument("--port", type=int, default=8540)
        board.add_argument("--termdeck-port", type=int)
        levels = commands.add_parser("levels", help="Show allowed agents and source metrics")
        levels.add_argument("folder")
        for action in ("package", "task"):
            create = commands.add_parser(action, help=f"Initialize a {action} scope")
            create.add_argument("name")
            if action == "package":
                create.add_argument("--agent", dest="agents", action="append", help="Allowed provider:ID, repeat for multiple agents")
            if action == "task":
                CommandLine.add_routing(create)
                create.add_argument("--description", help="Action and subject for tabs and map (one line, up to "
                                                          "120 characters; required for nested tasks)")
                create.add_argument("--requirements", default="", help="Separate Markdown requirements for task.yaml")
                create.add_argument("--kind", choices=("task", "domain", "code", "ops", "reader"))
                create.add_argument("goal", help="Goal text, or - to read from stdin")
                create.add_argument("--package", dest="packages", action="append")
        for action in ("show", "run", "resume", "follow-up"):
            command = commands.add_parser(action, parents=[trace], help=f"{action.capitalize()} a task")
            command.add_argument("name")
            if action == "show":
                command.add_argument("--original", action="store_true", help="Preview with prompt filters disabled")
            if action == "follow-up":
                command.add_argument("goal", help="Ask the named domain again, or - to read from stdin")
            command.add_argument("--write", action="store_true", help="Allow requested source edits")
            command.add_argument("--debug", action="store_true", help="Attach the project debugger MCP")
        return parser

    @staticmethod
    async def run_deck(project: Workspace, task: Path, options: argparse.Namespace) -> None:
        deck = Deck(project.root, full_access=options.permission == "full-access")
        runner = Runner(project, write=options.write, deck=deck)
        scope = Scope(kind="task", model=options.model, effort=options.effort)
        project.termdeck_port = deck.port
        await deck.start(project, task, scope)
        result = await runner.run(task, "run")
        print(result.answer)

    @staticmethod
    def delegation_turn(project: Workspace, task: Path, plan: Plan) -> str:
        if len(plan.children) == 1 and (step := plan.children[0]).follow_up:
            folder = task / step.target
            turns = project.checked(folder.relative_to(project.root) / ".turns")
            pending = [
                turn.name for turn in turns.glob("*") if not turn.is_symlink() and turn.is_dir()
                and (turn / GOAL).is_file() and not (turn / "result.json").exists()
                and project.read(turn / GOAL) == step.goal
            ]
            if len(pending) > 1:
                raise ValueError("Multiple unfinished turns match the same follow-up")
            if pending:
                return pending[0]
        return uuid4().hex

    @staticmethod
    async def delegate(project: Workspace, task: Path, options: argparse.Namespace) -> None:
        deck = Deck(project.root, full_access=options.permission == "full-access")
        runner = Runner(project, write=options.write, deck=deck)
        context = project.context(task)
        if context.kind != "task":
            raise ValueError("Start delegation from a coordinator task")
        if options.list:
            from agentoon.project_map import ProjectMap

            directory = runner.project.directory(task)
            directory.update(overview=ProjectMap(runner.project).overview(current=task), routing=runner.routing())
            print(json.dumps(directory, ensure_ascii=False))
            return
        data = json.load(sys.stdin)
        top = project.top_task(task)
        with runner.report_activity(task):
            plan = runner.validate_response(task, context, data, first=False, final=False, delegate=True)
            if not isinstance(plan, Plan) or plan.memory:
                raise ValueError("Provide only an approved children plan on stdin")
            await deck.connect()
            project.save(task / ".coordinator.json", json.dumps({"session_id": deck.session}))
            project.mark(top, "active")
            answers = await runner.dispatch(task, plan, CommandLine.delegation_turn(project, task, plan))
            project.save(task / ".progress", "Reviewing child results")
            print(json.dumps(answers, ensure_ascii=False))

    @staticmethod
    def execute(options: argparse.Namespace) -> None:
        if options.action == "prompts":
            from agentoon.instructions import Instructions

            print(Instructions.directory)
            return
        if options.action == "init":
            Workspace.initialize(options.root)
            return
        if options.action == "termdeck":
            if not (options.root / CONFIG).exists():
                Workspace.initialize(options.root)
            print(asyncio.run(Deck(options.root, options.port).register()))
            return
        project = Workspace(options.root, verbose=getattr(options, "verbose", False))
        if options.action == "memory-stats":
            print(json.dumps(Digester(project).statistics(), ensure_ascii=False))
            return
        if options.action == "board":
            from agentoon.board import Board

            Board(project, options.termdeck_port).serve(options.port)
            return
        if options.action == "ops":
            from agentoon.ops import Operations

            Operations(project, options.task, options.write).execute(options.operation, options.interactive, options.completion)
            return
        if options.action in {"map", "tasks"}:
            from agentoon.project_map import ProjectMap

            overview = ProjectMap(project)
            if options.action == "tasks":
                print(json.dumps(overview.tasks(options.owner), ensure_ascii=False))
            else:
                print(overview.refresh())
            return
        if options.action == "levels":
            folder = project.package(options.folder)
            if agents := project.allowed_agents(folder):
                print(f"agents={', '.join(agents)}")
            metrics = SourceMetrics.measure(folder)
            print(f"lines={metrics.lines} functions={metrics.functions} max_ccn={metrics.max_ccn}")
            return
        if options.action == "watch":
            asyncio.run(Digester(project).watch())
            return
        if options.action == "digest":
            folder = project.checked(options.folder) if options.folder else None
            asyncio.run(Digester(project).run(options.due, folder))
            return
        if options.action == "package":
            scope = Scope(agents=options.agents)
            available = project.config.fresh_available(project.termdeck_port) if scope.agents else {}
            for agent in scope.agents or []:
                if agent not in available:
                    project.config.named_model(agent)
            project.create_scope(project.package(options.name), scope)
            return
        task = project.task(options.name)
        if options.action in {"archive", "finish"}:
            from agentoon.archive import TaskArchive
            from agentoon.project_map import ProjectMap

            archive = TaskArchive(project)
            if options.action == "archive":
                asyncio.run(archive.review(task, approved=options.approve))
            else:
                archive.finish(task, options.summary)
            overview = ProjectMap(project)
            project.save(overview.path, overview.overview() + "\n")
            return
        if options.action == "delegate":
            asyncio.run(CommandLine.delegate(project, task, options))
            return
        if options.action == "deck":
            asyncio.run(CommandLine.run_deck(project, task, options))
            return
        if options.action == "task":
            goal = sys.stdin.read() if options.goal == "-" else options.goal
            scope = Scope(kind=options.kind, model=options.model, effort=options.effort,
                          packages=options.packages, description=options.description)
            project.create_scope(task, scope, goal, requirements=options.requirements)
            return
        if options.action == "run":
            from agentoon.board import Board

            Board.prepare_launch(project, task)
        runner = Runner(project, options.write, options.debug)
        if options.action == "show":
            if options.original:
                project.config.prompt.exclude = []
                project.verbose = True
            context = project.context(task)
            print(f"kind={context.kind} model={context.choice.model} "
                  f"effort={context.choice.effort} backend={project.config.backend}")
            if project.verbose:
                asyncio.run(runner.preview(task, context))
            else:
                print(runner.context_prefix(task, context), runner.prompt(context), sep="\n\n")
            return
        goal = None
        if options.action == "follow-up":
            goal = sys.stdin.read() if options.goal == "-" else options.goal
        result = asyncio.run(runner.run(task, options.action, goal))
        print(result.answer)


def main() -> None:
    parser = CommandLine.parser()
    try:
        CommandLine.execute(parser.parse_args())
    except (ValueError, OSError, RuntimeError) as error:
        parser.error(str(error))
