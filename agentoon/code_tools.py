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
        self.servers: dict[str, Server] = {}
        if debug:
            if not settings.debugger:
                raise ValueError("Configure tools.debugger before using --debug")
            executable, *args = [os.path.expanduser(value) for value in settings.debugger]
            if not shutil.which(executable) or any(Path(arg).is_absolute() and not Path(arg).exists() for arg in args):
                raise FileNotFoundError("Check the debugger command in tools.debugger")
            self.servers["mcp-debugger"] = Server(command=executable, args=args)

    def add_role_integrations(self, kind: Kind) -> None:
        self.browser_role = kind in {"task", "code"}
        roles = {"task": ("documents", "research"), "code": ("browser",)}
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
                approved = ("request", "respond", "cancel_request") if requests else ("ask_user", "cancel_question")
                if name == "agentoon_reader":
                    approved += ("find_code", "read_excerpt")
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
