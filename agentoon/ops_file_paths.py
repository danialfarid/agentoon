import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO


class Paths:
    @staticmethod
    def absolute(value: str) -> Path:
        path = Path(value)
        if path.anchor != "/" or ".." in path.parts or "\0" in value:
            raise ValueError("Expected an absolute path without traversal")
        return path

    @staticmethod
    @contextmanager
    def directory(path: Path, parent: int | None = None, create: bool = False) -> Iterator[int]:
        if parent is None:
            parts = Paths.absolute(str(path)).parts[1:]
            current = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        else:
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Expected a relative directory inside the workspace")
            parts = path.parts
            current = os.dup(parent)
        try:
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, 0o700, dir_fd=current)
                    except FileExistsError:
                        pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                os.close(current)
                current = child
            yield current
        finally:
            os.close(current)

    @staticmethod
    def file(parent: int, name: str, mode: str = "rb") -> BinaryIO:
        flags = {"rb": os.O_RDONLY, "xb": os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                 "r+b": os.O_RDWR | os.O_APPEND}
        if mode != "xb":
            entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(entry.st_mode):
                raise PermissionError("Expected a regular file without symlinks")
        descriptor = os.open(name, flags[mode] | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or mode == "r+b" and details.st_nlink != 1:
            os.close(descriptor)
            raise ValueError("Expected a regular file and an unshared staging file")
        return os.fdopen(descriptor, mode)

    @staticmethod
    def identity(details: os.stat_result) -> list[int | float]:
        return [details.st_dev, details.st_ino, getattr(details, "st_birthtime", 0)]

    @staticmethod
    def verify(parent: int, name: str, descriptor: int) -> None:
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(current, os.fstat(descriptor)):
            raise PermissionError("Managed path changed during operation")
