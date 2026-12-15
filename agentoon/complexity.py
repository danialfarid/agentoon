import ast
from dataclasses import dataclass
from pathlib import Path

import lizard


@dataclass(frozen=True)
class SourceMetrics:
    lines: int
    functions: int
    max_ccn: int

    @classmethod
    def measure(cls, folder: Path) -> "SourceMetrics":
        lines = functions = max_ccn = 0
        for path in folder.iterdir():
            if path.is_symlink() or not path.is_file() or not lizard.get_reader_for(path.name):
                continue
            source = path.read_text(encoding="utf-8")
            report = lizard.analyze_file.analyze_source_code(path.name, source)
            lines += report.nloc
            if path.suffix == ".py":
                tree = ast.parse(source, filename=str(path))
                functions += sum(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) for node in ast.walk(tree))
            else:
                functions += len(report.function_list)
            for function in report.function_list:
                max_ccn = max(max_ccn, function.cyclomatic_complexity)
        return cls(lines, functions, max_ccn)
