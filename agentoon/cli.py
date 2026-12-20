import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

from agentoon.complexity import SourceMetrics
from agentoon.config import CONFIG, Config, Scope
from agentoon.deck import Deck
from agentoon.digestion import Digester
from agentoon.responses import Plan
from agentoon.runner import Runner
from agentoon.workspace import GOAL, REQUESTS, Workspace


class CommandLine:
    @staticmethod
    def version() -> str:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version("agentoon")
        except PackageNotFoundError:
            import tomllib

            return tomllib.loads(Path(__file__).parents[1].joinpath("pyproject.toml").read_text())["project"]["version"]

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
        parser.add_argument("--version", action="version", version=f"agentoon {CommandLine.version()}")
        parser.add_argument("--root", type=Path, default=Path.cwd(), help="Target project root")
        commands = parser.add_subparsers(dest="action", required=True)
        commands.add_parser("migrate-storage", help="Move idle project metadata to .oo, retaining originals")
        commands.add_parser("init", help="Create project configuration and memory")
        register = commands.add_parser("termdeck", help="Initialize if needed and register this project in TermDeck")
        register.add_argument("--port", type=int)
        desktop = commands.add_parser("desktop", help="Serve the Agentoon desktop on loopback in the foreground")
        desktop.add_argument("--port", type=int, default=8550)
        desktop.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Target project root")
        desktop.add_argument("--with-dreamer", action="store_true", help="Schedule dreams for this project")
        service = commands.add_parser("service", help="Manage the per-user desktop and Dreamer at login")
        actions = service.add_subparsers(dest="operation", required=True)
        install = actions.add_parser("install", help="Start the desktop at login for an initialized project")
        install.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Target project root")
        install.add_argument("--port", type=int, default=8550)
        install.add_argument("--no-dreamer", action="store_true", help="Run without scheduled model calls")
        for action in ("start", "stop", "status", "restart", "uninstall"):
            actions.add_parser(action)
        deck = commands.add_parser("deck", parents=[trace], help="Run a grouped task from a TermDeck terminal")
        deck.add_argument("name")
        CommandLine.add_routing(deck, required=True)
        deck.add_argument("--write", action="store_true", help="Enable implementation by coding workers")
        deck.add_argument("--permission", choices=("edits", "full-access"), default="edits",
                          help="Coding worker permissions. Coordinators and domains stay read-only.")
        delegate = commands.add_parser("delegate", parents=[trace], help="Dispatch a children plan from an interactive TermDeck task")
        delegate.add_argument("name")
        delegate.add_argument("--list", action="store_true", help="List available models, efforts, domains and conversations")
        delegate.add_argument("--write", action="store_true", help="Enable implementation by coding workers")
        delegate.add_argument("--permission", choices=("edits", "full-access"), default="edits")
        digest = commands.add_parser("digest", parents=[trace], help="Consolidate changed short-term notes")
        digest.add_argument("folder", nargs="?", type=Path, help="Limit to one project-relative scope")
        digest.add_argument("--due", action="store_true", help="Apply idle, daily and maximum interval triggers")
        watch = commands.add_parser("watch", parents=[trace], help="Check scheduled digestion every minute in the foreground")
        dream = commands.add_parser("dream", parents=[trace], help="Consolidate one bounded batch of changed domains")
        dream.add_argument("--preview", action="store_true", help="Show domain sizes and routing without a model or writes")
        dream.add_argument("--due", action="store_true", help="Respect scheduled triggers")
        for command in (digest, watch, dream):
            command.add_argument("--skip-legacy-tasks", action="store_true", help="Leave legacy tasks/ notes untouched")
        commands.add_parser("map", help="Refresh and print the project overview without digestion")
        tasks = commands.add_parser("requests", aliases=["tasks"], help="List open and completed requests as JSON")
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
        prompts = commands.add_parser("prompts", help="Show instructions or compare installed provider prompts")
        check = prompts.add_subparsers(dest="prompt_action").add_parser("check", help="Compare local CLI prompts")
        check.add_argument("provider", nargs="?", choices=["codex", "claude"])
        check.add_argument("--accept", action="store_true", help="Save the captured version as the project baseline")
        board = commands.add_parser("board", help="Open the local project task board")
        board.add_argument("--port", type=int, default=8540)
        board.add_argument("--termdeck-port", type=int)
        levels = commands.add_parser("levels", help="Show allowed agents and source metrics")
        levels.add_argument("folder")
        for action in ("package", "task", "request"):
            create = commands.add_parser(action, help=f"Initialize a {action} scope")
            create.add_argument("name")
            if action == "package":
                create.add_argument("--agent", dest="agents", action="append", help="Allowed provider:ID, repeat for multiple agents")
            if action in {"task", "request"}:
                CommandLine.add_routing(create)
                create.add_argument("--description", help="Action and subject for tabs and map (one line, up to "
                                                          "120 characters; required for nested tasks)")
                create.add_argument("--requirements", default="", help="Additional Markdown requirements")
                create.add_argument("--kind", choices=("task", "domain", "code", "ops", "reader", "ux", "browser"))
                create.add_argument("goal", help="Goal text, or - to read from stdin")
                create.add_argument("--package", dest="packages", action="append")
        for action in ("show", "run", "resume", "follow-up"):
            command = commands.add_parser(action, parents=[trace], help=f"{action.capitalize()} a task")
            command.add_argument("name")
            if action == "show":
                command.add_argument("--original", action="store_true", help="Preview the native worker prompt before Agentoon additions")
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
            directory = runner.project.directory(task)
            directory.update(overview=runner.project.domain_outline(directory["domains"]), routing=runner.routing())
            print(json.dumps(directory, ensure_ascii=False))
            return
        data = json.load(sys.stdin)
        top = project.top_task(task)
        with runner.report_activity(task):
            plan = runner.validate_response(task, context, data, first=False, final=False, delegate=True)
            if not isinstance(plan, Plan) or plan.memory:
                raise ValueError("Provide only a children plan on stdin")
            await deck.connect()
            if not os.environ.get("AGENTOON_DESKTOP_PORT"):
                project.save(task / ".coordinator.json", json.dumps({"session_id": deck.session}))
            project.mark(top, "active")
            answers = await runner.dispatch(task, plan, CommandLine.delegation_turn(project, task, plan))
            project.save(task / ".progress", "Reviewing child results")
            print(json.dumps(answers, ensure_ascii=False))

    @staticmethod
    async def resume_delegated(project: Workspace, task: Path, options: argparse.Namespace) -> None:
        saved = json.loads(project.read(task / ".delegate.json"))
        if options.write != saved["write"]:
            raise ValueError("Resume with the original write flag")
        if options.debug:
            raise ValueError("Delegated workers resume without --debug")
        state = Runner(project).delegated_pending_state(task)
        receipt = json.loads(project.read(state / ".termdeck.json"))
        port = receipt.get("completion", {}).get("termdeck_port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("Missing or invalid TermDeck port in worker receipt")
        deck = Deck(project.root, port, full_access=saved["full_access"])
        runner = Runner(project, write=saved["write"], deck=deck)
        print((await runner.reattach_delegated(task)).answer)

    @staticmethod
    def execute(options: argparse.Namespace) -> None:
        if options.action == "service":
            from agentoon.service import DesktopService

            service = DesktopService()
            if options.operation == "install":
                service.install(options.root, options.port, options.no_dreamer)
            else:
                service.manage(options.operation)
            return
        if options.action == "prompts":
            from agentoon.instructions import Instructions

            if options.prompt_action == "check":
                from agentoon.prompt_parity import PromptParity

                if not asyncio.run(PromptParity.check(options.root.resolve(strict=True), options.provider, options.accept)):
                    raise SystemExit(1)
                return
            print(Instructions.directory)
            return
        if options.action == "init":
            Workspace.initialize(options.root, portable=True)
            return
        if options.action == "termdeck":
            if not Config.path(options.root).exists():
                Workspace.initialize(options.root, portable=True)
            print(asyncio.run(Deck(options.root, options.port).register()))
            return
        if options.action == "desktop":
            from agentoon.desktop.core import Desktop

            Desktop.serve(options.root, options.port, with_dreamer=options.with_dreamer)
            return
        project = Workspace(options.root, verbose=getattr(options, "verbose", False))
        if options.action == "migrate-storage":
            from agentoon.migrate import Migration
            from agentoon.desktop.core import Desktop
            from termdeck.config import TermdeckConfig

            TermdeckConfig.DATA_DIR = Desktop.state_path()
            print(f"Original files retained at {Migration(project).run()}")
            return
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
        if options.action in {"map", "tasks", "requests"}:
            from agentoon.project_map import ProjectMap

            overview = ProjectMap(project)
            if options.action in {"tasks", "requests"}:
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
        if options.action == "dream":
            from agentoon.dream import Dreamer

            dreamer = Dreamer(Digester(project, skip_legacy_tasks=options.skip_legacy_tasks))
            if options.preview:
                print(json.dumps(dreamer.preview(), indent=2))
            else:
                asyncio.run(dreamer.run(options.due))
            return
        if options.action == "watch":
            asyncio.run(Digester(project, skip_legacy_tasks=options.skip_legacy_tasks).watch())
            return
        if options.action == "digest":
            folder = project.checked(options.folder) if options.folder else None
            asyncio.run(Digester(project, skip_legacy_tasks=options.skip_legacy_tasks).run(options.due, folder))
            return
        if options.action == "package":
            scope = Scope(agents=options.agents)
            available = project.config.fresh_available(project.termdeck_port) if scope.agents else {}
            for agent in scope.agents or []:
                if agent not in available:
                    project.config.named_model(agent)
            project.create_scope(project.package(options.name), scope)
            return
        if options.action == "request":
            options.name = str(Path(options.name).parent / REQUESTS / Path(options.name).name)
            options.action = "task"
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
        if options.action == "resume" and not (task / ".run.json").exists() and (task / ".delegate.json").is_file():
            asyncio.run(CommandLine.resume_delegated(project, task, options))
            return
        if options.action == "run":
            from agentoon.board import Board

            Board.prepare_launch(project, task)
        runner = Runner(project, options.write, options.debug)
        if options.action == "show":
            if project.is_request(task) and not options.original and not project.verbose:
                from agentoon.coordinator import Coordinator

                context = project.context(task)
                provider = context.route
                preview = Coordinator.relay(project, task, provider.provider if provider else "codex")
                print(preview.role_instructions, preview.context_prefix, context.goal, sep="\n\n")
                return
            if options.original:
                project.verbose = True
            context = project.context(task)
            print(f"kind={context.kind} model={context.choice.model} "
                  f"effort={context.choice.effort} backend={project.config.backend}")
            if project.verbose:
                asyncio.run(runner.preview(task, context, original=options.original))
            else:
                print(runner.role_instructions(task, context), runner.context_prefix(task, context), runner.prompt(context), sep="\n\n")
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
