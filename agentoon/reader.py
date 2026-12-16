import sys
from pathlib import Path

from agentoon.work_tools import WorkTools
from agentoon.workspace import Workspace


class Reader:
    max_line_bytes = 4 * 1024 * 1024
    max_excerpt_chars = 6000
    max_line_chars = 500

    def __init__(self, project: Workspace, task: str) -> None:
        folder = project.task(task)
        kind, packages, _ = project.task_settings(folder, project.task_scope(folder))
        if kind != "reader":
            raise ValueError("Expected a reader task")
        self.project = project
        self.package = project.source_root(packages[0])
        self.work = WorkTools(project, folder)

    def source(self, name: str) -> Path:
        path = Path(name)
        if not self.package.is_relative_to(self.project.root):
            if path.is_absolute() or any(part.startswith(".") or part == "tasks" for part in path.parts):
                raise ValueError("Use a visible sibling source path outside task storage")
            candidate = self.package / path
            if candidate.resolve() != candidate or not candidate.is_file():
                raise ValueError("Expected a regular sibling source file")
            return candidate
        relative = self.package.relative_to(self.project.root) / path
        if path.is_absolute() or any(part.startswith(".") for part in relative.parts):
            raise ValueError("Use a visible package-relative path")
        candidate = self.project.checked(relative)
        if self.project.task_base(candidate) or not candidate.is_file():
            raise ValueError("Expected a regular source file outside task storage")
        return candidate

    def read_excerpt(self, path: str, match: str = "", start_line: int = 1, limit: int = 20) -> str:
        if (start_line < 1 or not 1 <= limit <= 60 or len(match) > self.max_line_chars
                or "\n" in match or "\r" in match):
            raise ValueError("Use one-based lines, a limit of 1–60 and a literal of at most 500 characters")
        results: list[str] = []
        needle = match.encode()
        length = 0
        with self.source(path).open("rb") as source:
            number = 0
            while raw := source.readline(self.max_line_bytes + 1):
                number += 1
                if len(raw) > self.max_line_bytes or b"\x00" in raw:
                    raise ValueError(f"Binary data or line over 4 MiB at line {number}")
                if number < start_line or needle not in raw.rstrip(b"\r\n"):
                    continue
                line = raw.decode("utf-8").rstrip("\r\n")
                offset = max(0, line.index(match) - min(120, self.max_line_chars - len(match)))
                excerpt = line[offset:offset + self.max_line_chars]
                clipped = ("…" if offset else "") + excerpt + ("…" if offset + len(excerpt) < len(line) else "")
                entry = f"{number}: {clipped}"
                if len(results) >= limit or length + len(entry) + 1 > self.max_excerpt_chars - 50:
                    results.append(f"More results from line {number}")
                    break
                results.append(entry)
                length += len(entry) + 1
        return "\n".join(results) or "No matching lines"

    def excerpt_tool(self, path: str, match: str = "", start_line: int = 1, limit: int = 20) -> str:
        from mcp.server.mcpserver.exceptions import ToolError

        try:
            return self.read_excerpt(path, match, start_line, limit)
        except UnicodeDecodeError as error:
            raise ToolError("Expected UTF-8 text") from error
        except ValueError as error:
            raise ToolError(str(error)) from error
        except OSError as error:
            raise ToolError("Could not read the named file in this package") from error

    def serve(self, interactive: bool, completion: str | None = None) -> None:
        from mcp.server.mcpserver import MCPServer

        server = MCPServer(name="agentoon-reader")
        server.tool(name="read_excerpt", description="Read a UTF-8 file by line or literal match. Long lines are clipped.")(
            self.excerpt_tool)
        self.work.register(server, interactive, completion)
        server.run(transport="stdio")


if __name__ == "__main__":
    arguments = sys.argv[3:]
    binding = arguments[arguments.index("--completion") + 1] if "--completion" in arguments else None
    Reader(Workspace(Path(sys.argv[1])), sys.argv[2]).serve("--interactive" in arguments, binding)
