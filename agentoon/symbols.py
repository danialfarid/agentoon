from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Literal

if TYPE_CHECKING:
    from agentoon.reader import SourceFiles

SymbolKind = Literal["definitions", "calls", "imports"]
Definition = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


class PythonSymbols(ast.NodeVisitor):
    def __init__(self, source: str, path: Path) -> None:
        self.parents: list[str] = []
        self.classes: list[str] = []
        self.definitions: list[tuple[str, Definition]] = []
        self.locations: dict[tuple[str, SymbolKind], list[int]] = defaultdict(list)
        self.source = source.splitlines()
        self.visit(ast.parse(source, filename=str(path)))

    def definition(self, node: Definition) -> None:
        self.parents.append(node.name)
        name = ".".join(self.parents)
        self.definitions.append((name, node))
        self.locations[name, "definitions"].append(node.lineno)
        self.generic_visit(node)
        self.parents.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.classes.append(node.name)
        self.definition(node)
        self.classes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.definition(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.definition(node)

    def visit_Call(self, node: ast.Call) -> None:
        target = node.func
        parts: list[str] = []
        while isinstance(target, ast.Attribute):
            parts.append(target.attr)
            target = target.value
        if isinstance(target, ast.Name):
            parts.append(self.classes[-1] if self.classes and target.id in {"self", "cls"} else target.id)
        if parts:
            self.locations[".".join(reversed(parts)), "calls"].append(node.lineno)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.locations[alias.name, "imports"].append(node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            name = f"{node.module}.{alias.name}" if node.module else alias.name
            self.locations[name, "imports"].append(node.lineno)

    @staticmethod
    def matches(name: str, symbol: str) -> bool:
        return name == symbol or name.endswith("." + symbol)

    def find(self, symbols: list[str], include: list[SymbolKind]) -> Iterator[str]:
        for symbol in symbols:
            for kind in include:
                lines = sorted({line for (name, category), hits in self.locations.items()
                                if category == kind and self.matches(name, symbol) for line in hits})
                if lines:
                    yield f"{symbol} {kind}: " + ",".join(map(str, lines))

    def matches_in_file(self, symbols: list[str], include: list[SymbolKind]) -> Iterator[str]:
        for kind in include:
            matches = sorted({name for name, category in self.locations
                              if category == kind and any(self.matches(name, symbol) for symbol in symbols)})
            if matches:
                yield f"{kind} {', '.join(matches)}"

    def extract(self, symbols: list[str]) -> Iterator[str]:
        for name, node in self.definitions:
            if symbols:
                if any(self.matches(name, symbol) for symbol in symbols):
                    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                    yield f"{name} L{start}–{node.end_lineno}\n" + "\n".join(self.source[start-1:node.end_lineno])
            elif isinstance(node, ast.ClassDef):
                yield f"{node.lineno} class {name}"
            else:
                prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
                result = f" -> {ast.unparse(node.returns)}" if node.returns else ""
                yield f"{node.lineno} {prefix}{name}({ast.unparse(node.args)}){result}"


class SymbolSearch:
    def __init__(self, reader: SourceFiles) -> None:
        self.reader = reader

    def owner(self, relative: Path) -> str:
        from agentoon.workspace import TEST_DIRECTORIES

        for parent in relative.parents:
            if not parent.parts:
                break
            if any(part.casefold() in TEST_DIRECTORIES for part in parent.parts):
                continue
            if self.reader.project.domain_marker(self.reader.package / parent):
                return str(parent)
        return "/"

    def run(self, symbols: list[str], offset: int, *, path: str = "", pattern: str = "*.py",
            include: list[SymbolKind] | None = None, discovery: bool = False) -> str:
        if offset < 0 or (not symbols and not path):
            raise ValueError("Supply symbols or a Python path and a nonnegative offset")
        if any(not all(part.isidentifier() for part in symbol.split(".")) for symbol in symbols):
            raise ValueError("Use Python names such as Workspace.memory_path")
        if path and not path.endswith(".py"):
            raise ValueError("Use read_excerpt for non-Python files")
        paths = [Path(path)] if path else self.reader.files("*.py" if pattern == "*" else pattern)
        limit = self.reader.max_excerpt_chars - 140
        result = ""
        start = offset
        names = {symbol.rsplit(".", 1)[-1] for symbol in symbols}
        skipped = 0
        for relative in paths:
            if relative.suffix != ".py":
                continue
            file = self.reader.source(str(relative))
            if file.stat().st_size > self.reader.max_search_bytes:
                skipped += 1
                continue
            try:
                source = file.read_text(encoding="utf-8-sig")
                if names and not any(name in source for name in names):
                    continue
                index = PythonSymbols(source, relative)
                if discovery and include:
                    rows = index.matches_in_file(symbols, include)
                else:
                    rows = index.find(symbols, include) if include else index.extract(symbols)
                body = "\n".join(rows)
            except (SyntaxError, UnicodeError, RecursionError, ValueError) as error:
                if path:
                    raise ValueError(f"Cannot parse {relative}: {error}") from error
                skipped += 1
                continue
            if not body:
                continue
            if discovery:
                block = f"{self.owner(relative)} | {relative} | {' | '.join(body.splitlines())}\n"
            else:
                block = f"{relative}\n{body}\n"
            if offset >= len(block):
                offset -= len(block)
                continue
            result += block[offset:]
            offset = 0
            if len(result) > limit:
                break
        notice = f"\nSkipped {skipped} oversized or unreadable Python files" if skipped else ""
        if len(result) > limit:
            return result[:limit] + f"\nMore at offset={start + limit}" + notice
        return (result.rstrip() or "No matches") + notice
