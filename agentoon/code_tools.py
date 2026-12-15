import json
import os
import shutil
import sys
from pathlib import Path
from typing import TypedDict

from agentoon.config import Provider, Tools


class Server(TypedDict):
    command: str
    args: list[str]


class CodeTools:
    def __init__(self, root: Path, settings: Tools, write: bool, debug: bool, domain: Path | None = None,
                 *, operations_only: bool = False) -> None:
        self.mcp_only = operations_only or (domain is not None and settings.serena)
        self.servers: dict[str, Server] = {}
        if settings.serena and not operations_only:
            context = Path(__file__).with_name("edit.yml" if write else "read.yml")
            self.servers["serena"] = Server(command="uvx", args=[
                "--from", "serena-agent==2.1.0", "serena", "start-mcp-server",
                "--agent-interface", "tools", "--project", str(domain or root), "--context", str(context), "--mode", "no-memories",
                "--enable-web-dashboard", "false", "--open-web-dashboard", "false",
                "--log-level", "WARNING",
            ])
        if debug:
            if not settings.debugger:
                raise ValueError("Configure tools.debugger before using --debug")
            executable, *args = [os.path.expanduser(value) for value in settings.debugger]
            if not shutil.which(executable) or any(Path(arg).is_absolute() and not Path(arg).exists() for arg in args):
                raise FileNotFoundError("Check the debugger command in tools.debugger")
            self.servers["mcp-debugger"] = Server(command=executable, args=args)

    def add_operations(self, root: Path, task: str, write: bool) -> None:
        args = ["-I", "-B", "-m", "agentoon", "--root", str(root), "ops", "--task", task]
        if write:
            args.append("--write")
        self.servers["agentoon_ops"] = Server(command=sys.executable, args=args)

    def arguments(self, provider: Provider) -> list[str]:
        if not self.servers:
            return []
        if provider == "claude":
            config = json.dumps({"mcpServers": self.servers})
            allow = ",".join(f"mcp__{name}__*" for name in self.servers)
            return [f"--mcp-config={config}", f"--allowedTools={allow}"]
        options = []
        for name, server in self.servers.items():
            prefix = f"mcp_servers.{name}"
            options.extend(["-c", f"{prefix}.command={json.dumps(server['command'])}",
                            "-c", f"{prefix}.args={json.dumps(server['args'])}",
                            "-c", f"{prefix}.startup_timeout_sec=90", "-c", f"{prefix}.required=true"])
        return options
