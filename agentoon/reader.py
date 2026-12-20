import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from agentoon.symbols import SymbolKind, SymbolSearch
from agentoon.work_tools import WorkTools
from agentoon.workspace import Workspace

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer
    from agentoon.tool_guide import ToolGuide


class SourceFiles:
    max_search_bytes = 16 * 1024 * 1024
    max_line_bytes = 4 * 1024 * 1024
    max_excerpt_chars = 6000
    max_line_chars = 500

    def __init__(self, project: Workspace, package: Path, *, scoped: bool) -> None:
        self.project = project
        self.package = package
        self.scoped = scoped
        self.follow_dependencies = False

    def source(self, name: str) -> Path:
        if self.follow_dependencies and name.startswith("project:"):
            return SourceFiles(self.project, self.project.root, scoped=False).source(name.removeprefix("project:"))
        path = Path(name)
        if not self.package.is_relative_to(self.project.root):
            if path.is_absolute() or any(part.startswith(".") or part == "tasks" for part in path.parts):
                raise ValueError("Use a visible sibling source path outside task storage")
            candidate = self.package / path
            if candidate.resolve() != candidate or not candidate.is_file():
                raise ValueError("Expected a regular sibling source file")
        else:
            relative = self.package.relative_to(self.project.root) / path
            if path.is_absolute() or any(part.startswith(".") for part in relative.parts):
                raise ValueError("Use a visible package-relative path")
            candidate = self.project.checked(relative)
            if self.project.task_base(candidate) or not candidate.is_file():
                raise ValueError("Expected a regular source file outside task storage")
        if self.scoped and not self.follow_dependencies and any(self.project.domain_marker(parent) for parent in candidate.parents
                               if parent != self.package and parent.is_relative_to(self.package)):
            raise ValueError("Ask the nested domain to investigate its code")
        return candidate

    def files(self, pattern: str) -> Iterator[Path]:
        excluded = {"tasks", "_scratch", "node_modules", "__pycache__", "vendor", "dist", "build", *self.project.config.exclude_dirs}
        pattern = pattern.removeprefix("**/") or "*"
        for directory, folders, files in os.walk(self.package, onerror=self.walk_error):
            folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in excluded
                                and not (self.scoped and self.project.domain_marker(Path(directory, name))))
            for name in sorted(files):
                path = Path(directory, name)
                relative = path.relative_to(self.package)
                if (not name.startswith(".") and relative.match(pattern) and not path.is_symlink()
                        and path.is_file()):
                    yield relative

    @staticmethod
    def walk_error(error: OSError) -> None:
        raise error


class Reader(SourceFiles):
    def __init__(self, project: Workspace, task: str) -> None:
        folder = project.task(task)
        kind, packages, _ = project.task_settings(folder, project.task_scope(folder))
        if kind not in {"reader", "code"}:
            raise ValueError("Expected a reader or coder request")
        package = project.source_root(packages[0]) if packages else project.root
        super().__init__(project, package, scoped=project.is_request(folder))
        self.follow_dependencies = kind == "reader" and package.is_relative_to(project.root)
        self.work = WorkTools(project, folder)

    def read_code(self, symbols: list[str] | None = None, path: str = "", offset: int = 0) -> str:
        return SymbolSearch(self).run(symbols or [], offset, path=path)

    def find_code(self, match: str = "", pattern: str = "*", offset: int = 0,
                  symbols: list[str] | None = None, include: list[SymbolKind] | None = None) -> str:
        if symbols is not None:
            if match or not symbols or include == []:
                raise ValueError("Use either a literal match or a nonempty symbols query")
            return SymbolSearch(self).run(symbols, offset, pattern=pattern, include=include or ["definitions", "calls"])
        if include is not None:
            raise ValueError("Use include with symbols")
        if not pattern or not Path(pattern).parts or offset < 0 or len(match) > self.max_line_chars or "\n" in match or "\r" in match:
            raise ValueError("Use a file glob, a single literal and a nonnegative result offset")
        results: list[str] = []
        size = 0
        skipped = 0
        needle = match.encode()
        for relative in self.files(pattern):
            path = self.source(str(relative))
            entry = str(relative)
            if needle:
                if path.stat().st_size > self.max_search_bytes:
                    skipped += 1
                    continue
                with path.open("rb") as source:
                    data = source.read(self.max_search_bytes + 1)
                if b"\x00" in data or len(data) > self.max_search_bytes:
                    skipped += 1
                    continue
                index = data.find(needle)
                if index < 0:
                    continue
                line = data.count(b"\n", 0, index) + 1
                entry += f":{line}"
            if offset:
                offset -= 1
                continue
            if len(results) >= 60 or size + len(entry) > self.max_excerpt_chars - 150:
                results.append("More matches. Increase offset by the number of returned files.")
                break
            results.append(entry)
            size += len(entry) + 1
        if not results:
            results.append("No matching files")
        if skipped:
            results.append(f"Skipped {skipped} binary or oversized files (over 16 MiB).")
        return "\n".join(results)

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

    def register_search(self, server: "MCPServer | ToolGuide") -> None:
        paths = " Prefix a project-relative dependency path with project: to read across domains." if self.follow_dependencies else ""
        server.tool(structured_output=False, description="Read Python symbols or outline a domain-relative .py file. Page by returned offset." + paths)(self.read_code)
        server.tool(name="read_excerpt", structured_output=False, description="Read 1–60 lines of a domain-relative UTF-8 file, including logs and CSVs, by line or literal match." + paths)(self.excerpt_tool)
        server.tool(structured_output=False, description="No arguments lists files in this domain. Globs and returned paths are relative to the domain folder. Search a literal or batch Python symbols for definitions, calls or imports. Page by offset.")(self.find_code)

    def serve(self, interactive: bool, completion: str | None = None) -> None:
        from mcp.server.mcpserver import MCPServer

        server = MCPServer(name="agentoon-reader")
        self.register_search(server)
        self.work.register(server, interactive, completion)
        server.run(transport="stdio")


if __name__ == "__main__":
    arguments = sys.argv[3:]
    binding = arguments[arguments.index("--completion") + 1] if "--completion" in arguments else None
    Reader(Workspace(Path(sys.argv[1])), sys.argv[2]).serve("--interactive" in arguments, binding)
