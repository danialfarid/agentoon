from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import ClassVar


@dataclass(frozen=True)
class JobRequest:
    argv: list[str]
    cwd: str
    memory_gib: float
    storage_gib: float
    cpu_cores: int
    timeout_seconds: float
    wait_for_resources: bool
    priority: str

    def validate(self) -> None:
        if not isinstance(self.argv, list) or not self.argv or not self.argv[0] or not all(
            isinstance(arg, str) and "\x00" not in arg for arg in self.argv
        ):
            raise ValueError("Expected a nonempty argument list with an executable")
        if not Path(self.cwd).is_dir():
            raise NotADirectoryError(self.cwd)
        for value in (self.memory_gib, self.storage_gib, self.timeout_seconds):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Limits must be finite numbers")
        if self.memory_gib <= 0 or self.storage_gib < 0 or self.timeout_seconds <= 0:
            raise ValueError("Expected positive memory and timeout and nonnegative storage")
        if type(self.cpu_cores) is not int or self.cpu_cores < 1:
            raise ValueError("Expected a positive integer CPU count")
        if type(self.wait_for_resources) is not bool or self.priority not in ("low", "normal", "high"):
            raise ValueError("Expected boolean wait_for_resources and low, normal or high priority")


@dataclass(frozen=True)
class JobFiles:
    LOG_BYTES: ClassVar[int] = 65536
    TAIL_CHARS: ClassVar[int] = 16384
    directory: Path

    @property
    def cancel(self) -> Path:
        return self.directory / "cancel"

    @property
    def log(self) -> Path:
        return self.directory / "output.log"

    def read(self) -> dict[str, object]:
        return json.loads((self.directory / "status.json").read_bytes())

    def tail(self, count: int) -> str:
        if not count:
            return ""
        try:
            with self.log.open("rb") as stream:
                data = stream.read(self.LOG_BYTES)
        except FileNotFoundError:
            return ""
        lines = data.decode("utf-8", errors="replace").splitlines()
        return "\n".join(lines[-count:])[-self.TAIL_CHARS:]

    def publish(self, status: dict[str, object]) -> None:
        status["updated_at"] = time.time()
        temporary = self.directory / "status.tmp"
        temporary.write_text(json.dumps(status, allow_nan=False), encoding="utf-8")
        temporary.replace(self.directory / "status.json")


class Jobs:
    def __init__(self, state: Path, scratch: Path, owner: str, policy: dict[str, object]) -> None:
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("Expected a nonempty job owner")
        self.state: Path = state.resolve()
        self.scratch: Path = scratch.resolve()
        self.owner: str = owner
        self.policy: dict[str, object] = policy

    def run_guarded(
        self, argv: list[str], cwd: str, memory_gib: float, storage_gib: float = 0, cpu_cores: int = 1,
        timeout_seconds: float = 3600, wait_for_resources: bool = False, priority: str = "normal",
    ) -> dict[str, object]:
        if not cwd:
            raise ValueError("Expected a working directory")
        request = JobRequest(argv, str(Path(cwd).resolve()), memory_gib, storage_gib, cpu_cores,
                             timeout_seconds, wait_for_resources, priority)
        request.validate()
        job_id = uuid.uuid4().hex
        files = self._files(job_id)
        payload = json.dumps({
            "state": str(self.state), "scratch": str(self.scratch), "owner": self.owner,
            "policy": self.policy, "job_id": job_id, "request": asdict(request),
        }, allow_nan=False).encode()
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        files.directory.parent.mkdir(mode=0o700, exist_ok=True)
        files.directory.mkdir(mode=0o700)
        status: dict[str, object] = {
            "job_id": job_id, "owner": self.owner, "status": "queued", "terminal": False,
            "reason": "submitted", "submitted_at": time.time(), "started_at": None, "finished_at": None,
            "memory_gib": memory_gib, "storage_gib": storage_gib, "cpu_cores": cpu_cores,
            "priority": priority, "timeout_seconds": timeout_seconds, "pid": None, "exit_code": None,
            "memory_metric": "phys_footprint" if sys.platform == "darwin" else "rss",
            "peak_memory_gib": 0.0, "current_memory_gib": 0.0, "process_count": 0,
        }
        files.publish(status)
        try:
            supervisor = subprocess.Popen(
                [sys.executable, "-I", "-B", "-m", "agentoon.ops_job_supervisor"],
                cwd=Path(__file__).resolve().parents[1], start_new_session=True,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            threading.Thread(target=supervisor.wait, daemon=True).start()
            assert supervisor.stdin is not None
            with supervisor.stdin:
                supervisor.stdin.write(payload)
        except OSError:
            status.update(status="failed", terminal=True, reason="supervisor_start_failed",
                          finished_at=time.time())
            files.publish(status)
            raise
        return status

    def _files(self, job_id: str) -> JobFiles:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("Invalid job ID")
        return JobFiles(self.state / "jobs" / job_id)

    def job_status(self, job_id: str) -> dict[str, object]:
        status = self._files(job_id).read()
        if status["owner"] != self.owner:
            raise PermissionError("Job belongs to another owner")
        return status

    def inspect_job(self, job_id: str, tail_lines: int = 30) -> dict[str, object]:
        if type(tail_lines) is not int or not 0 <= tail_lines <= 200:
            raise ValueError("Expected 0 to 200 tail lines")
        status = self.job_status(job_id)
        status["tail"] = self._files(job_id).tail(tail_lines)
        return status

    def cancel_job(self, job_id: str) -> dict[str, object]:
        status = self.job_status(job_id)
        if not status["terminal"]:
            self._files(job_id).cancel.touch()
            status["cancel_requested"] = True
        return status
