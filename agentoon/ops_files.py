import fcntl
import json
import math
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

import psutil

from agentoon.ops_file_paths import Paths
from agentoon.ops_file_transfer import Transfer


@dataclass
class Usage:
    files: int = 0
    logical_bytes: int = 0
    allocated_bytes: int = 0

    def scan(self, directory: int, remove: bool = False) -> None:
        device = os.fstat(directory).st_dev
        for name in os.listdir(directory):
            entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if entry.st_dev != device:
                raise PermissionError("Refusing to cross a workspace mount")
            if stat.S_ISDIR(entry.st_mode):
                with Paths.directory(Path(name), directory) as child:
                    if not os.path.samestat(os.fstat(child), entry):
                        raise PermissionError("Workspace directory replaced")
                    self.scan(child, remove)
                    if remove:
                        Paths.verify(directory, name, child)
                        os.rmdir(name, dir_fd=directory)
            elif stat.S_ISREG(entry.st_mode):
                self.files += 1
                self.logical_bytes += entry.st_size
                self.allocated_bytes += entry.st_blocks * 512
                if remove:
                    os.unlink(name, dir_fd=directory)
            else:
                raise PermissionError("Workspace contains a symlink or special file")


class Files:
    def __init__(self, state: Path, scratch: Path, owner: str, policy: dict[str, object]) -> None:
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("Expected a workspace owner")
        self.registry: Path = Paths.absolute(str(state)) / "workspaces"
        self.scratch: Path = Paths.absolute(str(scratch))
        self.owner: str = owner
        self.policy: dict[str, object] = policy

    def create_workspace(self) -> dict[str, object]:
        workspace_id = uuid4().hex
        path = self.scratch / workspace_id
        with (
            Paths.directory(self.registry, create=True) as records,
            Paths.directory(self.scratch, create=True) as root,
        ):
            os.mkdir(workspace_id, 0o700, dir_fd=root)
            os.mkdir(workspace_id, 0o700, dir_fd=records)
            with (
                Paths.directory(Path(workspace_id), records) as registry,
                Paths.directory(Path(workspace_id), root) as directory,
            ):
                identity = Paths.identity(os.fstat(directory))
                marker = None
                if not identity[2]:
                    marker = f".agentoon-{uuid4().hex}"
                    os.mkdir(marker, 0o700, dir_fd=directory)
                with Paths.file(registry, "owner.json", "xb") as record:
                    record.write(json.dumps([self.owner, str(path), identity, marker]).encode())
        return {"workspace_id": workspace_id, "path": str(path)}

    @contextmanager
    def _workspace(self, workspace_id: str) -> Iterator[tuple[int, int, int, int]]:
        if not isinstance(workspace_id, str) or not re.fullmatch(r"[0-9a-f]{32}", workspace_id):
            raise ValueError("Invalid workspace ID")
        relative = Path(workspace_id)
        with (
            Paths.directory(self.registry) as records,
            Paths.directory(relative, records) as registry,
            Paths.directory(self.scratch) as root,
        ):
            fcntl.flock(registry, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with Paths.file(registry, "owner.json") as record:
                owner, path, identity, marker = json.load(record)
            if owner != self.owner or path != str(self.scratch / relative):
                raise PermissionError("Workspace is not owned by this caller")
            with Paths.directory(relative, root) as directory:
                if Paths.identity(os.fstat(directory)) != identity:
                    raise PermissionError("Managed workspace replaced")
                if marker is not None:
                    details = os.stat(marker, dir_fd=directory, follow_symlinks=False)
                    if not stat.S_ISDIR(details.st_mode):
                        raise PermissionError("Invalid workspace identity marker")
                yield root, directory, records, registry

    def storage_analysis(self) -> dict[str, object]:
        usage = Usage()
        workspaces = 0
        location = self.scratch
        while True:
            try:
                with Paths.directory(location) as root:
                    disk = os.fstatvfs(root)
                break
            except FileNotFoundError:
                location = location.parent
        mounts = [part for part in psutil.disk_partitions(all=True)
                  if self.scratch.is_relative_to(part.mountpoint)]
        filesystem = max(mounts, key=lambda part: len(part.mountpoint)).fstype if mounts else "unknown"
        try:
            with Paths.directory(self.registry) as records:
                names = os.listdir(records)
        except FileNotFoundError:
            names = []
        for name in names:
            if not re.fullmatch(r"[0-9a-f]{32}", name):
                continue
            with (
                Paths.directory(self.registry / name) as registry,
                Paths.file(registry, "owner.json") as record,
            ):
                owner, path, _, _ = json.load(record)
            if owner == self.owner and path == str(self.scratch / name):
                with self._workspace(name) as (_, directory, _, _):
                    usage.scan(directory)
                    workspaces += 1
        return {
            "scratch": str(self.scratch), "filesystem": filesystem, "workspaces": workspaces,
            "total_bytes": disk.f_blocks * disk.f_frsize, "free_bytes": disk.f_bavail * disk.f_frsize,
            **asdict(usage),
            "accounting": "Free bytes are available to the caller. Allocated bytes may not be reclaimed "
                          "due to APFS clones, snapshots and shared containers.",
        }

    def cleanup(self, workspace_id: str, confirm: bool = False) -> dict[str, object]:
        if type(confirm) is not bool:
            raise ValueError("Expected a boolean confirmation")
        usage = Usage()
        with self._workspace(workspace_id) as (root, directory, records, registry):
            usage.scan(directory)
            if confirm:
                receipts = os.listdir(registry)
                if not all(re.fullmatch(r"(owner|[a-f0-9]{64})\.json", name) for name in receipts):
                    raise PermissionError("Unexpected workspace registry entries")
                Paths.verify(root, workspace_id, directory)
                Paths.verify(records, workspace_id, registry)
                Usage().scan(directory, remove=True)
                os.rmdir(workspace_id, dir_fd=root)
                for name in receipts:
                    os.unlink(name, dir_fd=registry)
                os.rmdir(workspace_id, dir_fd=records)
        return {"workspace_id": workspace_id, "path": str(self.scratch / workspace_id),
                "dry_run": not confirm, "removed": confirm, **asdict(usage)}

    def transfer(self, source: str, destination: str, host: str = "local", minimum_mib_s: float = 0,
                 require_thunderbolt: bool = False) -> dict[str, object]:
        if (type(minimum_mib_s) not in (int, float) or not math.isfinite(minimum_mib_s)
                or minimum_mib_s < 0):
            raise ValueError("Expected a finite nonnegative minimum MiB/s")
        if type(require_thunderbolt) is not bool:
            raise ValueError("Expected a boolean Thunderbolt requirement")
        origin = Paths.absolute(source)
        target = Paths.absolute(destination)
        relative = target.relative_to(self.scratch)
        if len(relative.parts) < 2 or target.name.casefold().startswith(".agentoon-"):
            raise ValueError("Expected a new filename in a managed workspace")
        workspace_id = relative.parts[0]
        with (
            self._workspace(workspace_id) as (_, directory, _, registry),
            Paths.directory(Path(*relative.parts[1:-1]), directory) as parent,
        ):
            if os.fstat(parent).st_dev != os.fstat(directory).st_dev:
                raise PermissionError("Destination crosses a workspace mount")
            try:
                os.stat(target.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                transfer = Transfer(origin, target, host, self.policy, require_thunderbolt)
                result = transfer.run(parent, registry, minimum_mib_s)
                return {"workspace_id": workspace_id, **result}
            raise FileExistsError(destination)
