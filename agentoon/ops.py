import hashlib
import inspect
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from agentoon.instructions import Instructions
from agentoon.ops_files import Files
from agentoon.ops_jobs import Jobs
from agentoon.ops_resources import Resources
from agentoon.work_tools import WorkTools
from agentoon.workspace import Workspace

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer
    from agentoon.tool_guide import ToolGuide

Result = dict[str, object]
Operation = Callable[..., Result]


class Operations:
    @staticmethod
    def config_directory() -> Path:
        if home := os.getenv("AGENTOON_OPS_HOME"):
            return Path(home).resolve()
        return Path.home() / ".config/agentoon"

    @classmethod
    def guidance(cls, sources: list[Path] | None = None) -> str:
        paths = [cls.config_directory() / "ops/knowledge.md"]
        selected = [path for path in paths if path.is_file()]
        if sources is not None:
            sources.extend(selected)
        return "\n\n".join(path.read_text().strip() for path in selected)

    def __init__(self, project: Workspace, task: str, write: bool) -> None:
        folder = project.task(task)
        self.work = WorkTools(project, folder)
        top = project.top_task(folder)
        self.task = project.task_name(top)
        self.write = write
        owner = hashlib.sha256(str(top).encode()).hexdigest()
        config = self.config_directory()
        state = config / "state" if os.getenv("AGENTOON_OPS_HOME") else Path.home() / ".local/state/agentoon/ops"
        path = config / "ops.toml"
        policy = tomllib.loads(path.read_text()) if path.is_file() else {}
        scratch = Path(policy.pop("scratch", project.config.tools.ops_scratch or state / "scratch")).expanduser()
        if not scratch.is_absolute() or ".." in scratch.parts or scratch != scratch.resolve():
            raise ValueError("Use an absolute scratch path without symlinks")
        if scratch.parts[1:2] == ("Volumes",) and not Path(*scratch.parts[:3]).is_mount():
            raise FileNotFoundError("The configured scratch volume is not mounted")
        volume = next(path for path in (scratch, *scratch.parents) if path.is_dir())
        self.hosts: dict[str, dict[str, str]] = policy.get("hosts", {})
        self.resources = Resources(state, volume, owner, policy)
        self.jobs = Jobs(state, volume, owner, policy)
        self.files = Files(state, scratch, owner, policy)

    def remote(self, machine: str, operation: str, arguments: Result) -> Result:
        if not self.write or machine not in self.hosts or "project" not in self.hosts[machine]:
            raise PermissionError("Select a configured execution host with --write")
        host = self.hosts[machine]
        if not re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w:][\w.:-]*", host["address"], re.ASCII):
            raise ValueError("Invalid SSH address")
        command = [host.get("agentoon", "agentoon"), "--root", host["project"], "ops", "--task", self.task,
                   "--write", operation]
        reply = subprocess.run(
            ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=8",
             "--", host["address"], shlex.join(command)],
            input=json.dumps(arguments, allow_nan=False), text=True, capture_output=True, timeout=25, check=False,
        )
        if reply.returncode:
            raise RuntimeError(f"Remote {operation} failed on {machine} with exit code {reply.returncode}")
        return json.loads(reply.stdout)

    def machine_status(self, machine: str = "local") -> Result:
        status = self.resources.machine_status() if machine == "local" else self.remote(machine, "machine_status", {})
        return {**status, "machine": machine}

    def find_machine(self, memory_gib: float, storage_gib: float = 0, cpu_cores: int = 1,
                     machines: list[str] | None = None) -> Result:
        candidates = machines or ["local"]
        failures: dict[str, str] = {}
        for name in candidates:
            status = self.machine_status(name)
            blocked = Resources.blocked(status, memory_gib, storage_gib, cpu_cores)
            if not blocked:
                return {"machine": name, "reservable": status["reservable"], "blocked": failures}
            failures[name] = ", ".join(blocked)
        return {"machine": None, "blocked": failures}

    def run_guarded(self, argv: list[str], cwd: str, memory_gib: float, storage_gib: float = 0,
                    cpu_cores: int = 1, timeout_seconds: float = 3600, wait_for_resources: bool = False,
                    priority: str = "normal", machine: str = "local") -> Result:
        arguments: Result = {
            "argv": argv, "cwd": cwd, "memory_gib": memory_gib, "storage_gib": storage_gib,
            "cpu_cores": cpu_cores, "timeout_seconds": timeout_seconds,
            "wait_for_resources": wait_for_resources, "priority": priority,
        }
        return self.job_operation(machine, self.jobs.run_guarded, arguments)

    def job_operation(self, machine: str, method: Operation, arguments: Result) -> Result:
        if not self.write:
            raise PermissionError("Job access requires --write")
        result = method(**arguments) if machine == "local" else self.remote(machine, method.__name__, arguments)
        return {**result, "machine": machine}

    def job_status(self, job_id: str, machine: str = "local") -> Result:
        return self.job_operation(machine, self.jobs.job_status, {"job_id": job_id})

    def inspect_job(self, job_id: str, tail_lines: int = 30, machine: str = "local") -> Result:
        return self.job_operation(machine, self.jobs.inspect_job, {"job_id": job_id, "tail_lines": tail_lines})

    def cancel_job(self, job_id: str, machine: str = "local") -> Result:
        return self.job_operation(machine, self.jobs.cancel_job, {"job_id": job_id})

    def tools(self) -> dict[str, tuple[Operation, str]]:
        tools: dict[str, tuple[Operation, str]] = {
            "machine_status": (self.machine_status, "Check memory, swap, CPU, scratch and reservations."),
            "find_machine": (self.find_machine, "Find the first host with capacity. Defaults to local. No reservation."),
        }
        if self.write:
            tools.update({
                "reserve_resources": (self.resources.reserve_resources, "Lease local capacity for external work."),
                "renew": (self.resources.renew, "Extend a local reservation."),
                "release_resources": (self.resources.release_resources, "Release a local reservation."),
                "run_guarded": (self.run_guarded, "Submit argv with automatic reservation, tree memory cap and timeout."),
                "job_status": (self.job_status, "Check queue, execution, peak memory and termination."),
                "inspect_job": (self.inspect_job, "Read a bounded tail of the job log and diagnostics."),
                "cancel_job": (self.cancel_job, "Stop a job owned by this task."),
                "create_workspace": (self.files.create_workspace, "Allocate local task scratch."),
                "storage_analysis": (self.files.storage_analysis, "Check scratch space and workspace usage."),
                "transfer": (self.files.transfer, "Copy a file into local task scratch and verify integrity."),
                "cleanup": (self.files.cleanup, "Preview removal of task scratch. Confirm explicitly to remove."),
            })
        return tools

    def execute(self, operation: str | None, interactive: bool = False, completion: str | None = None) -> None:
        if self.work.kind == "reader" and interactive and not operation:
            from agentoon.reader import Reader

            Reader(self.work.project, self.work.project.task_name(self.work.folder)).serve(interactive, completion)
            return
        if operation:
            tools = self.tools()
            if operation not in tools:
                raise ValueError(f"Available operations: {', '.join(tools)}")
            arguments = {} if sys.stdin.isatty() else json.loads(sys.stdin.read().strip() or "{}")
            if not isinstance(arguments, dict):
                raise ValueError("Supply a JSON object")
            method = tools[operation][0]
            try:
                inspect.signature(method).bind(**arguments)
            except TypeError as error:
                raise ValueError(str(error)) from error
            print(json.dumps(method(**arguments), allow_nan=False))
            return
        from mcp.server.mcpserver import MCPServer

        roles = None
        if self.work.kind in {"task", "domain"} and not (interactive and not completion and os.getenv("AGENTOON_DESKTOP_PORT")):
            roles = Instructions.read("specialists", root=self.work.project.root)
        server = MCPServer(name="agentoon-ops", instructions=roles)
        self.register_specialists(server, interactive)
        self.work.register(server, interactive, completion)
        server.run(transport="stdio")

    def register_specialists(self, server: "MCPServer | ToolGuide", interactive: bool) -> None:
        if self.work.kind in {"code", "ops"}:
            from agentoon.reader import Reader
            from agentoon.scripts import Scripts

            reader = None
            if self.work.kind == "code":
                reader = Reader(self.work.project, self.work.project.task_name(self.work.folder))
                reader.register_search(server)
            Scripts(self, reader).register(server)
        if self.work.kind == "ops" or not interactive:
            for name, (function, description) in self.tools().items():
                server.tool(name=name, description=description)(function)
