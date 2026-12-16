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
    def __init__(self, root: Path, settings: Tools, write: bool, debug: bool,
                 *, operations_only: bool = False, source: Path | None = None) -> None:
        self.edit_root = source if write else None
        self.read_root = source if not write and not operations_only else None
        self.mcp_only = operations_only
        self.servers: dict[str, Server] = {}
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

    def add_reader(self, root: Path, task: str) -> None:
        args = ["-I", "-B", "-m", "agentoon.reader", str(root), task]
        self.servers["agentoon_reader"] = Server(command=sys.executable, args=args)

    def arguments(self, provider: Provider) -> list[str]:
        extra_root = self.edit_root or (self.read_root if provider == "claude" else None)
        options = ["--add-dir", str(extra_root)] if extra_root else []
        if not self.servers:
            return options
        if provider == "claude":
            config = json.dumps({"mcpServers": self.servers})
            allow = ",".join(f"mcp__{name}__*" for name in self.servers)
            return [*options, f"--mcp-config={config}", f"--allowedTools={allow}"]
        for name, server in self.servers.items():
            prefix = f"mcp_servers.{name}"
            if name in {"agentoon_ops", "agentoon_reader"} and "--completion" in server["args"]:
                for tool in ("finish_work", "submit_plan", "ask_user", "update_work"):
                    options.extend(["-c", f'{prefix}.tools.{tool}.approval_mode="approve"'])
            options.extend(["-c", f"{prefix}.command={json.dumps(server['command'])}",
                            "-c", f"{prefix}.args={json.dumps(server['args'])}",
                            "-c", f"{prefix}.startup_timeout_sec=90", "-c", f"{prefix}.required=true"])
        return options
