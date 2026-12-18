from __future__ import annotations

import errno
import json
import os
import re
import stat
from datetime import datetime, timezone
from typing import ClassVar, TypedDict

from agentoon.workspace import Workspace


class Milestone(TypedDict):
    text: str
    at: str


class StatusLog:
    filename: ClassVar[str] = "status.md"
    backfill_flag: ClassVar[str] = "status_log_v1"
    bullet: ClassVar[re.Pattern[str]] = re.compile(
        r'- (?P<at>\S+) (?:``(?P<encoded>"[^`\r\n]*")``|`(?P<legacy>[^`\r\n]+)`) — (?P<text>"[^\r\n]*")\n'
    )
    markdown: ClassVar[dict[int, str]] = {
        ord(character): "\\u%04x" % ord(character) for character in "<>&`*_~[]\u2028\u2029"
    }

    def __init__(self, project: Workspace, task: str) -> None:
        if project.task_name(project.task(task)) != task:
            raise ValueError("Expected a canonical Agentoon task")
        self.project: Workspace = project
        self.task: str = task

    def open(self, flags: int) -> int:
        from agentoon.desktop.settings import project_settings_dir

        root = self.project.root
        if root.resolve() != root:
            raise ValueError("Symlinked status project")
        directory = project_settings_dir(root)
        if flags & os.O_CREAT:
            directory.mkdir(mode=0o700, exist_ok=True)
        try:
            scope = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            if directory.is_symlink() or error.errno == errno.ELOOP:
                raise ValueError("Symlinked status directory") from error
            raise
        try:
            return self.open_file(scope, flags)
        finally:
            os.close(scope)

    @classmethod
    def open_file(cls, scope: int, flags: int) -> int:
        try:
            cls.check_file(os.stat(cls.filename, dir_fd=scope, follow_symlinks=False))
        except FileNotFoundError:
            if not flags & os.O_CREAT:
                raise
        descriptor = os.open(cls.filename, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=scope)
        try:
            cls.check_file(os.fstat(descriptor))
        except (OSError, ValueError):
            os.close(descriptor)
            raise
        return descriptor

    @staticmethod
    def check_file(info: os.stat_result) -> None:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular, unlinked status log")

    @staticmethod
    def utc(value: str) -> str:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError("Expected a timezone-aware status timestamp")
        return stamp.astimezone(timezone.utc).isoformat()

    @classmethod
    def encode(cls, value: str) -> str:
        return json.dumps(value, ensure_ascii=False).translate(cls.markdown)

    def append(self, entries: list[Milestone]) -> None:
        task = self.encode(self.task)
        bullets = [f'- {self.utc(entry["at"])} ``{task}`` — {self.encode(entry["text"])}\n' for entry in entries]
        data = (" \n" + "".join(bullets)).encode("utf-8")
        descriptor = self.open(os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        try:
            if os.write(descriptor, data) != len(data):
                raise OSError("Incomplete status log append")
        finally:
            os.close(descriptor)

    def entries(self) -> list[Milestone]:
        try:
            descriptor = self.open(os.O_RDONLY)
        except FileNotFoundError:
            return []
        entries: list[Milestone] = []
        with os.fdopen(descriptor, "rb") as stream:
            for raw in stream:
                try:
                    match = self.bullet.fullmatch(raw.decode("utf-8"))
                    if not match:
                        continue
                    task = json.loads(match["encoded"]) if match["encoded"] else match["legacy"]
                    if task != self.task:
                        continue
                    text = json.loads(match["text"])
                    if isinstance(text, str) and text.strip():
                        entries.append({"text": text, "at": self.utc(match["at"])})
                except (ValueError, OverflowError):
                    continue
        return entries

    @classmethod
    def merge(cls, entries: list[Milestone]) -> list[Milestone]:
        unique: dict[tuple[str, str], datetime] = {}
        for entry in entries:
            try:
                at = cls.utc(entry["at"])
            except (ValueError, OverflowError):
                continue
            unique[(at, entry["text"])] = datetime.fromisoformat(at)
        return [{"at": at, "text": text} for at, text in sorted(unique, key=unique.__getitem__, reverse=True)]
