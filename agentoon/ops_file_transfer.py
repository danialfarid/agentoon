import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from agentoon.ops_file_paths import Paths
from agentoon.ops_file_remote import Remote

MIB = 1 << 20


class Transfer:
    def __init__(self, source: Path, destination: Path, host: str, policy: dict[str, object],
                 thunderbolt: bool) -> None:
        self.source: Path = source
        self.destination: Path = destination
        self.host: str = host
        self.remote: Remote | None = None
        if host != "local":
            self.remote = Remote(policy, host, source, thunderbolt)
        elif thunderbolt:
            raise ValueError("Thunderbolt requires a configured SSH source")
        self.receipt: str = hashlib.sha256(os.fsencode(destination)).hexdigest() + ".json"

    @contextmanager
    def stage(self, parent: int, registry: int) -> Iterator[tuple[str, BinaryIO]]:
        origin = [self.host, str(self.source), str(self.destination)]
        try:
            record = Paths.file(registry, self.receipt)
        except FileNotFoundError:
            name = f".agentoon-{uuid4().hex}.part"
            with Paths.file(parent, name, "xb") as created:
                identity = Paths.identity(os.fstat(created.fileno()))
            with Paths.file(registry, self.receipt, "xb") as record:
                record.write(json.dumps([name, origin, identity]).encode())
        else:
            with record:
                name, previous, identity = json.load(record)
            if previous != origin or not re.fullmatch(r"\.agentoon-[0-9a-f]{32}\.part", name):
                raise ValueError("Destination has a pending transfer from another source")
        with Paths.file(parent, name, "r+b") as output:
            if Paths.identity(os.fstat(output.fileno())) != identity:
                raise PermissionError("Staging file replaced")
            yield name, output

    @staticmethod
    def local_copy(source: BinaryIO, output: BinaryIO, start: int, prefix: str) -> str:
        before = os.fstat(source.fileno())
        digest = hashlib.sha256()
        for copying, remaining in ((False, start), (True, before.st_size - start)):
            if copying and digest.hexdigest() != prefix:
                raise ValueError("Partial checksum mismatch")
            while remaining > 0:
                block = source.read(min(remaining, MIB))
                if not block:
                    raise OSError("Source shortened during transfer")
                digest.update(block)
                if copying:
                    output.write(block)
                remaining -= len(block)
        after = os.fstat(source.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise OSError("Source changed during transfer")
        return digest.hexdigest()

    def run(self, parent: int, registry: int, minimum: float) -> dict[str, object]:
        with ExitStack() as stack:
            data = None
            if self.remote is None:
                folder = stack.enter_context(Paths.directory(self.source.parent))
                data = stack.enter_context(Paths.file(folder, self.source.name))
            name, output = stack.enter_context(self.stage(parent, registry))
            start = os.fstat(output.fileno()).st_size
            prefix = hashlib.file_digest(output, "sha256").hexdigest()
            output.seek(0, os.SEEK_END)
            started = time.monotonic()
            if self.remote is not None:
                checksum = self.remote.copy(output, start, prefix)
            elif data is not None:
                checksum = self.local_copy(data, output, start, prefix)
            else:
                raise ValueError("Missing source")
            output.flush()
            os.fsync(output.fileno())
            elapsed = max(time.monotonic() - started, 1e-9)
            size = output.seek(0, os.SEEK_END)
            output.seek(0)
            verified = hashlib.file_digest(output, "sha256").hexdigest()
            if verified != checksum:
                raise OSError("Transferred file failed SHA-256 verification")
            rate = (size - start) / MIB / elapsed
            Paths.verify(parent, name, output.fileno())
            os.link(name, self.destination.name, src_dir_fd=parent, dst_dir_fd=parent,
                    follow_symlinks=False)
            os.unlink(name, dir_fd=parent)
            os.unlink(self.receipt, dir_fd=registry)
        return {
            "source": str(self.source), "destination": str(self.destination), "host": self.host,
            "interface": self.remote.interface if self.remote else None, "bytes": size,
            "resumed_bytes": start, "transferred_bytes": size - start, "seconds": elapsed,
            "mib_s": rate, "minimum_mib_s": minimum, "minimum_met": rate >= minimum,
            "sha256": checksum, "destination_sha256": verified,
        }
