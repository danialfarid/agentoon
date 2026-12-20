import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import NotRequired, TypedDict

from agentoon.config import Kind, Provider, Tools


class Server(TypedDict):
    command: str
    args: list[str]
    env: NotRequired[dict[str, str]]


class CodeTools:
    @staticmethod
    def desktop_codex_arguments(kind: Kind) -> list[str]:
        if kind in {"domain", "task"}:
            tools = ("discover_symbols", "answer_dream", "read_reference")
        elif kind in {"code", "reader"}:
            tools = ("find_code", "read_excerpt", "read_code")
        else:
            return []
        return [arg for tool in tools for arg in ("-c", f'mcp_servers.agentoon_ops.tools.{tool}.approval_mode="approve"')]

    @staticmethod
    def desktop_claude_arguments(kind: Kind, command: list[str], skills: bool = True) -> list[str]:
        # The cuts the relay makes for Codex, made by Claude Code itself: account connectors, delegation,
        # messaging and scheduling tools. Web tools and skills stay as names the agent loads on demand.
        # UX and browser sessions keep their own tools.
        if kind in {"domain", "task"}:
            tools: list[str] = []
        elif kind == "reader":
            tools = ["Read", "Grep", "Glob", "Bash"]
        elif kind in {"code", "ops"}:
            tools = ["Read", "Grep", "Glob", "Edit", "Write", "Bash"]
        else:
            return []
        if "--tools" in command:
            return []
        flags = ["--strict-mcp-config"] if skills else ["--strict-mcp-config", "--disable-slash-commands"]
        tools += ["ToolSearch", "WebSearch", "WebFetch", *(["Skill"] if skills else [])]
        return [flag for flag in flags if flag not in command] + ["--tools", ",".join(tools)]

    @staticmethod
    def desktop_claude_environment(native_memory: bool) -> dict[str, str]:
        # Git status differs per session and would end the shared prompt prefix. CLAUDE.md stays loaded.
        environment = {"CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1"}
        if not native_memory:
            environment["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        return environment

    @staticmethod
    def strip_legacy_reader_options(command: list[str], provider: Provider) -> None:
        legacy = ["--disable", "shell_tool"] if provider == "codex" else ["--strict-mcp-config", "--tools", ""]
        for index in range(len(command) - len(legacy) + 1):
            if command[index:index + len(legacy)] == legacy:
                del command[index:index + len(legacy)]
                return

    @staticmethod
    def interactive_environment(name: str, server: Server) -> list[str]:
        if name not in {"agentoon_ops", "agentoon_reader"} or "--interactive" not in server["args"]:
            return []
        forward = ["TERMDECK_SESSION_ID"]
        if os.environ.get("AGENTOON_DESKTOP_PORT"):
            forward.extend(["AGENTOON_DESKTOP_PORT", "TERMDECK_DATA_DIR", "TERMDECK_PROJECT", "TERMDECK_PORT"])
        return forward

    def __init__(self, root: Path, settings: Tools, write: bool, debug: bool,
                 *, operations_only: bool = False, source: Path | None = None) -> None:
        self.edit_root = source if write else None
        self.read_root = source if not write and not operations_only else None
        self.mcp_only = operations_only
        self.browser_role = False
        self.design_role = False
        self.servers: dict[str, Server] = {}
        if debug:
            if not settings.debugger:
                raise ValueError("Configure tools.debugger before using --debug")
            executable, *args = [os.path.expanduser(value) for value in settings.debugger]
            if not shutil.which(executable) or any(Path(arg).is_absolute() and not Path(arg).exists() for arg in args):
                raise FileNotFoundError("Check the debugger command in tools.debugger")
            self.servers["mcp-debugger"] = Server(command=executable, args=args)

    def add_role_integrations(self, kind: Kind) -> None:
        self.browser_role = kind == "browser"
        self.design_role = kind == "ux"
        roles = {"task": ("documents", "research"), "ux": ("design",), "browser": ("browser", "research")}
        for name in roles.get(kind, ()):
            variable = f"AGENTOON_{name.upper()}_MCP"
            if command := os.environ.get(variable):
                args = shlex.split(command)
                if not args or not (executable := shutil.which(os.path.expanduser(args[0]))):
                    raise FileNotFoundError(f"Check the MCP command in {variable}")
                self.servers[name] = Server(command=executable, args=args[1:])

    def add_operations(self, root: Path, task: str, write: bool) -> None:
        args = ["-I", "-B", "-m", "agentoon", "--root", str(root), "ops", "--task", task]
        if write:
            args.append("--write")
        self.servers["agentoon_ops"] = Server(command=sys.executable, args=args)

    def add_reader(self, root: Path, task: str) -> None:
        args = ["-I", "-B", "-m", "agentoon.reader", str(root), task]
        self.servers["agentoon_reader"] = Server(command=sys.executable, args=args)

    def arguments(self, provider: Provider) -> list[str]:
        extra_root = self.edit_root or (self.read_root if provider == "claude" else None)
        options = ["--add-dir", str(extra_root)] if extra_root else []
        if not self.servers:
            return options
        if provider == "claude":
            servers: dict[str, Server] = {}
            for name, server in self.servers.items():
                forward = self.interactive_environment(name, server)
                servers[name] = server.copy()
                if forward:
                    servers[name]["env"] = {key: "${" + key + "}" for key in forward}
            config = json.dumps({"mcpServers": servers})
            allow = ",".join(f"mcp__{name}__*" for name in self.servers
                             if name in {"agentoon_ops", "agentoon_reader", "mcp-debugger"})
            return [*options, f"--mcp-config={config}", f"--allowedTools={allow}"]
        for name, server in self.servers.items():
            prefix = f"mcp_servers.{name}"
            forward = self.interactive_environment(name, server)
            if forward:
                options.extend(["-c", f'{prefix}.env_vars={json.dumps(forward)}'])
                requests = os.getenv("AGENTOON_DESKTOP_PORT") and "--completion" not in server["args"]
                approved = ("request", "ask", "final_answer", "answer_question", "cancel_question") if requests else ("ask_user", "cancel_question")
                if name == "agentoon_reader":
                    approved += ("find_code", "read_excerpt", "read_code")
                elif name == "agentoon_ops":
                    approved += ("remember", "list_domains", "list_requests" if requests else "list_tasks")
                if "--completion" in server["args"]:
                    approved += ("finish_work", "submit_plan")
                for tool in approved:
                    options.extend(["-c", f'{prefix}.tools.{tool}.approval_mode="approve"'])
            options.extend(["-c", f"{prefix}.command={json.dumps(server['command'])}",
                            "-c", f"{prefix}.args={json.dumps(server['args'])}",
                            "-c", f"{prefix}.startup_timeout_sec=90", "-c", f"{prefix}.required=true"])
        return options
