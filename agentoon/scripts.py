from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agentoon.reader import Reader
from agentoon.workspace import GOAL, KNOWLEDGE, MEMORY, METADATA
from agentoon.task_description import DESCRIPTION, TICKET

if TYPE_CHECKING:
    from agentoon.ops import Operations
    from mcp.server.mcpserver import MCPServer
    from agentoon.tool_guide import ToolGuide


class Scripts:
    directory = "_scripts"

    def __init__(self, operations: Operations, reader: Reader | None) -> None:
        self.operations = operations
        self.project = operations.work.project
        self.reader = reader

    def script_roots(self) -> tuple[Path, ...]:
        if self.reader:
            return (self.reader.package,)
        folder = self.operations.work.folder
        domain = self.project.task_owner(folder)
        if domain == self.project.root and (requester := self.project.requester(folder)):
            _, packages = self.project.task_ownership(requester)
            if len(packages) == 1 and not packages[0].startswith("@"):
                domain = self.project.package(packages[0])
            elif not packages:
                domain = self.project.task_owner(requester)
        return (self.project.root,) if domain == self.project.root else (self.project.root, domain)

    def project_scripts(self) -> dict[str, Path]:
        scripts: dict[str, Path] = {}
        base = self.reader.package if self.reader else self.project.root
        for root in self.script_roots():
            directory = root / self.directory
            if directory.resolve() != directory:
                raise ValueError("Expected a script directory without symlinks")
            if not directory.is_dir():
                continue
            for path in sorted(directory.iterdir()):
                if (path.suffix in {".py", ".sh"} and not path.name.startswith((".", "_"))
                        and path.is_file() and not path.is_symlink() and path.name.isprintable()):
                    scripts[str(path.relative_to(base))] = path
        return scripts

    def list_scripts(self, search: str = "") -> str:
        rows = ["check_python · syntax check .py paths without imports",
                "compare_files · compare SHA-256 of consecutive path pairs"]
        if not self.reader:
            rows.append("inventory · count domains, notes and requests below an optional project path")
        for name in self.project_scripts():
            if self.reader:
                rows.append(f"{name} · run via shell from the domain directory")
            else:
                rows.append(name if self.operations.write else f"{name} · requires writable DevOps")
        return "\n".join(row for row in rows if search.casefold() in row.casefold()) or "No matching scripts"

    def source(self, name: str) -> Path:
        if self.reader:
            return self.reader.source(name)
        path = self.project.checked(Path(name))
        if not path.is_file():
            raise ValueError(f"Expected a project file: {name}")
        return path

    def inventory(self, args: list[str]) -> str:
        if len(args) > 1:
            raise ValueError("Supply at most one project directory")
        root = self.project.package(args[0]) if args else self.project.root
        domains = requests = memory = knowledge = legacy = 0
        for folder, files in self.project.folders():
            if not folder.is_relative_to(root):
                continue
            if self.project.task_base(folder):
                requests += int(any(name in files for name in (TICKET, GOAL, DESCRIPTION)))
                continue
            if not self.project.domain_marker(folder):
                continue
            domains += 1
            for name in (MEMORY, KNOWLEDGE):
                path = self.project.memory_path(folder, name)
                if path.is_file():
                    legacy += int(path.parent.name != METADATA)
                    memory += int(name == MEMORY)
                    knowledge += int(name == KNOWLEDGE)
        return (f"{domains} domains · {requests} requests including legacy tasks · "
                f"{knowledge} knowledge files · {memory} memory files · {legacy} notes outside {METADATA}")

    def run_script(self, name: str, args: list[str] | None = None, memory_gib: float = 1,
                   timeout_seconds: float = 300) -> str:
        args = args or []
        if name == "inventory" and not self.reader:
            return self.inventory(args)
        if name == "check_python":
            if not args or any(not path.endswith(".py") for path in args):
                raise ValueError("Supply Python file paths")
            for path in args:
                compile(self.source(path).read_bytes(), path, "exec", dont_inherit=True)
            return f"Syntax OK · {len(args)} files"
        if name == "compare_files":
            if not args or len(args) % 2:
                raise ValueError("Supply pairs of file paths")
            for index in range(0, len(args), 2):
                left, right = args[index:index + 2]
                if self.digest(left) != self.digest(right):
                    raise ValueError(f"SHA-256 mismatch: {left} and {right}")
            return f"SHA-256 matched · {len(args) // 2} pairs"
        script = self.project_scripts().get(name)
        if not script or not self.operations.write or self.reader:
            raise ValueError("Choose a listed built-in or request writable DevOps for project scripts")
        interpreter = self.project.root / ".venv/bin/python"
        python = str(interpreter) if interpreter.is_file() else sys.executable
        command = [python, "-B"] if script.suffix == ".py" else ["/bin/bash"]
        status = self.operations.run_guarded([*command, str(script), *args], str(self.project.root),
                                             memory_gib, timeout_seconds=timeout_seconds)
        return f"{status['status']} · job {status['job_id']}"

    def digest(self, name: str) -> bytes:
        with self.source(name).open("rb") as file:
            return hashlib.file_digest(file, "sha256").digest()

    def register(self, server: MCPServer | ToolGuide) -> None:
        server.tool(structured_output=False, description="Find built-in checks and reusable _scripts/ files.")(self.list_scripts)
        description = ("Run a built-in check on domain-relative paths." if self.reader else
                       "Run a project-relative check or submit a listed script as a guarded job.")
        server.tool(structured_output=False, description=description)(self.run_script)
