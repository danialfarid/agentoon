from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import stat
from collections import Counter
from pathlib import Path
from typing import Any


class ContextMeter:
    def __init__(self, root: Path, task: str, notes: int = 0) -> None:
        from termdeck.config import TermdeckConfig

        digest = hashlib.sha256(json.dumps([str(root), task]).encode()).hexdigest()
        self.path = TermdeckConfig.DATA_DIR / "agentoon-context" / f"{digest}.json"
        self.notes = notes

    @staticmethod
    def size(value: object) -> int:
        if value is None:
            return 0
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return len(text.encode("utf-8"))

    @staticmethod
    def tool(name: str, args: object) -> str:
        if name in {"exec", "functions.exec"} and isinstance(args, str):
            calls = set(re.findall(r"\btools\.([a-zA-Z0-9_]+)\s*\(", args))
            if len(calls) == 1:
                name = calls.pop()
        label = name.split("__")[-1]
        if label in {"discover_symbols", "find_code", "read_code", "read_excerpt", "list_scripts", "run_script", "inspect_job",
                     "job_status", "request", "ask", "answer_question", "cancel_question", "final_answer",
                     "respond", "list_domains", "list_requests", "remember"}:
            return label
        if label in {"exec_command", "shell", "shell_command", "Bash", "write_stdin"}:
            return "Shell"
        if label in {"Read", "Grep", "Glob", "read_file"}:
            return "File search and reads"
        if label in {"apply_patch", "Write", "Edit", "MultiEdit"}:
            return "Edits"
        return "Other tools"

    def measure(self, data: dict[str, Any], prefix: str) -> Counter[str]:
        counters: Counter[str] = Counter(requests=1)
        counters["Tool definitions"] = self.size(data.get("tools"))
        counters["Instructions"] = self.size(data.get("instructions")) + self.size(data.get("system"))
        names: dict[str, str] = {}
        for item in data.get("messages") or data.get("input") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "additional_tools":
                counters["Tool definitions"] += self.size(item)
                continue
            if item.get("role") in {"developer", "system"}:
                counters["Instructions"] += self.size(item.get("content"))
                continue
            content = item.get("content")
            if isinstance(content, list) and item.get("role"):
                parts = content
            else:
                parts = [item]
            for part in parts:
                if not isinstance(part, dict):
                    continue
                kind = part.get("type")
                if kind in {"tool_use", "function_call", "custom_tool_call"}:
                    value = part.get("arguments", part.get("input"))
                    tool = self.tool(str(part.get("name")), value)
                    names[str(part.get("call_id") or part.get("id"))] = tool
                    counters["Tool arguments"] += self.size(value)
                elif kind in {"tool_result", "function_call_output", "custom_tool_call_output"}:
                    tool = names.get(str(part.get("call_id") or part.get("tool_use_id")), "Other tools")
                    counters["result:" + tool] += self.size(part.get("output", part.get("content")))
                elif prefix and part.get("text") == prefix:
                    size = self.size(prefix)
                    counters["Memory and knowledge"] += min(self.notes, size)
                    counters["Other Agentoon context"] += max(size - self.notes, 0)
                else:
                    counters["Messages and other content"] += self.size(part.get("text", part))
        return +counters

    def counts(self, addition: Counter[str] | None = None) -> Counter[str]:
        if addition is not None:
            self.path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        if self.path.parent.resolve() != self.path.parent:
            raise ValueError("Linked context directory")
        flags = os.O_RDONLY if addition is None else os.O_RDWR | os.O_CREAT
        try:
            fd = os.open(self.path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except FileNotFoundError:
            if addition is None:
                return Counter()
            raise
        with os.fdopen(fd, "r" if addition is None else "r+", encoding="utf-8") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Invalid context statistics file")
            fcntl.flock(stream, fcntl.LOCK_SH if addition is None else fcntl.LOCK_EX)
            values = json.loads(stream.read() or "{}")
            if not isinstance(values, dict) or any(type(n) is not int or n < 0 for n in values.values()):
                raise ValueError("Invalid context statistics")
            counters = Counter(values)
            if addition is not None:
                counters.update(addition)
                stream.seek(0)
                json.dump(counters, stream)
                stream.truncate()
            return counters

    def observe(self, data: dict[str, Any], prefix: str) -> None:
        try:
            self.counts(self.measure(data, prefix))
        except (OSError, ValueError, TypeError, RecursionError) as error:
            logging.getLogger(__name__).warning("Context measurement unavailable: %s", type(error).__name__)
