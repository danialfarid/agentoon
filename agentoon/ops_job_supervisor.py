from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

import psutil

from agentoon.ops_job_tree import JobTree
from agentoon.ops_jobs import JobFiles, JobRequest

if TYPE_CHECKING:
    from agentoon.ops_resources import Resources


class Supervisor:
    LEASE_SECONDS: ClassVar[int] = 30
    SAMPLE_SECONDS: ClassVar[float] = 0.1
    REPORT_SECONDS: ClassVar[float] = 0.5
    RETRY_SECONDS: ClassVar[dict[str, float]] = {"low": 2.0, "normal": 1.0, "high": 0.5}

    def __init__(
        self, state: str, scratch: str, owner: str, policy: dict[str, object],
        job_id: str, request: JobRequest,
    ) -> None:
        self.state: Path = Path(state)
        self.scratch: Path = Path(scratch)
        self.owner: str = owner
        self.policy: dict[str, object] = policy
        self.files: JobFiles = JobFiles(self.state / "jobs" / job_id)
        self.status: dict[str, object] = self.files.read()
        self.request: JobRequest = request
        self.resources: Resources
        self.reservation_id: str
        self.renew_at: float
        self.stage: str = "initialization"

    def run(self) -> None:
        self.status["supervisor_pid"] = os.getpid()
        reason = "supervisor_error"
        try:
            from agentoon.ops_resources import Resources

            self.resources = Resources(self.state, self.scratch, f"{self.owner}/job/{self.files.directory.name}",
                                       self.policy)
            reason = self._reserve_and_run()
        except (OSError, ValueError, ImportError, psutil.Error) as error:
            reason = f"{self.stage}_failed"
            self.status["error"] = f"{type(error).__name__}: {error}"[:512]
        finally:
            result = {"completed": "succeeded", "cancelled": "cancelled"}.get(reason, "failed")
            self.status.update(status=result, terminal=True, reason=reason, finished_at=time.time(),
                               current_memory_gib=0.0, process_count=0)
            self.files.publish(self.status)

    def _reserve_and_run(self) -> str:
        self.stage = "reservation"
        req = self.request
        while not self.files.cancel.exists():
            try:
                receipt = self.resources.reserve_resources(
                    req.memory_gib, req.storage_gib, req.cpu_cores, self.LEASE_SECONDS,
                )
            except BlockingIOError as busy:
                self.status["resource_detail"] = str(busy)[:256]
                if not req.wait_for_resources:
                    return "resources_busy"
                self.status.update(reason="waiting_for_resources")
                self.files.publish(self.status)
                time.sleep(self.RETRY_SECONDS[req.priority])
                continue
            self.reservation_id = str(receipt["reservation_id"])
            try:
                self.status["reservation_id"] = self.reservation_id
                self.renew_at = time.monotonic() + self.LEASE_SECONDS / 3
                self.status.pop("resource_detail", None)
                return "cancelled" if self.files.cancel.exists() else self._execute()
            finally:
                self._release()
        return "cancelled"

    def _release(self) -> None:
        try:
            self.resources.release_resources(self.reservation_id)
            self.status["released"] = True
        except (OSError, ValueError) as error:
            self.status.update(released=False, release_error=str(error)[:256])

    def _execute(self) -> str:
        self.stage = "launch"
        tree = JobTree(self.request)
        try:
            self.stage = "monitor"
            self.status.update(status="running", reason=None, pid=tree.process.pid,
                               started_at=time.time())
            reason = self._monitor(tree)
        finally:
            tree.finish(self.status)
            tree.publish_log(self.files.log)
        if reason:
            return reason
        return "completed" if self.status["exit_code"] == 0 else "nonzero_exit"

    def _monitor(self, tree: JobTree) -> str | None:
        deadline = time.monotonic() + self.request.timeout_seconds
        report_at = 0.0
        while not tree.exited():
            now = time.monotonic()
            if self.files.cancel.exists():
                return "cancelled"
            if now >= deadline:
                return "timeout"
            if tree.sample(self.status) > self.request.memory_gib:
                return "memory_limit"
            if now >= self.renew_at:
                self.stage = "renewal"
                self.resources.renew(self.reservation_id, self.LEASE_SECONDS)
                self.renew_at = now + self.LEASE_SECONDS / 3
                self.stage = "monitor"
            if now >= report_at:
                tree.publish_log(self.files.log)
                self.files.publish(self.status)
                report_at = now + self.REPORT_SECONDS
            tree.collect_until(min(deadline, now + self.SAMPLE_SECONDS))
        return None


if __name__ == "__main__":
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    payload = json.load(sys.stdin)
    Supervisor(request=JobRequest(**payload.pop("request")), **payload).run()
