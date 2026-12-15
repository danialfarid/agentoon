from __future__ import annotations

import ctypes
import errno
import os
import select
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import ClassVar

import psutil

from agentoon.ops_jobs import JobFiles, JobRequest


class DarwinUsage(ctypes.Structure):
    _fields_ = [
        ("uuid", ctypes.c_uint8 * 16),
        ("user_time", ctypes.c_uint64),
        ("system_time", ctypes.c_uint64),
        ("pkg_idle_wkups", ctypes.c_uint64),
        ("interrupt_wkups", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("wired_size", ctypes.c_uint64),
        ("resident_size", ctypes.c_uint64),
        ("phys_footprint", ctypes.c_uint64),
        ("remaining_v4", ctypes.c_uint64 * 28),
    ]


class JobTree:
    RUSAGE_INFO_V4: ClassVar[int] = 4
    PROC_PGRP_ONLY: ClassVar[int] = 2

    def __init__(self, request: JobRequest) -> None:
        self.known: set[psutil.Process] = set()
        self.peak_gib: float = 0.0
        self.tail: bytearray = bytearray()
        self.dirty: bool = False
        self.eof: bool = False
        self.libc: ctypes.CDLL | None = None
        if sys.platform == "darwin":
            self.libc = ctypes.CDLL(None, use_errno=True)
            self.libc.proc_pid_rusage.argtypes = (
                ctypes.c_int, ctypes.c_int, ctypes.POINTER(DarwinUsage),
            )
            self.libc.proc_pid_rusage.restype = ctypes.c_int
        self.process: subprocess.Popen[bytes] = subprocess.Popen(
            request.argv, cwd=request.cwd, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
        )

    def _footprint(self, process: psutil.Process) -> int:
        if self.libc is None:
            return process.memory_info().rss
        usage = DarwinUsage()
        if self.libc.proc_pid_rusage(process.pid, self.RUSAGE_INFO_V4, ctypes.byref(usage)):
            code = ctypes.get_errno()
            if code in (errno.ESRCH, errno.ENOENT) or process.status() == psutil.STATUS_ZOMBIE:
                return 0
            raise OSError(code, os.strerror(code))
        return usage.phys_footprint

    def _group_members(self) -> set[int]:
        if self.libc is None:
            return set()
        capacity = len(self.known) + 16
        while True:
            members = (ctypes.c_int * capacity)()
            size = ctypes.sizeof(members)
            used = self.libc.proc_listpids(self.PROC_PGRP_ONLY, self.process.pid, members, size)
            if used < size:
                return set(members[:max(0, used) // ctypes.sizeof(ctypes.c_int)])
            capacity *= 2

    def _discover(self) -> None:
        with suppress(psutil.NoSuchProcess):
            self.known.update(psutil.Process(self.process.pid).children(recursive=True))
        self.known = {child for child in self.known if child.is_running()}
        known_pids = {child.pid for child in self.known}
        for pid in self._group_members() - known_pids - {self.process.pid}:
            with suppress(ProcessLookupError, psutil.NoSuchProcess):
                child = psutil.Process(pid)
                if os.getpgid(pid) == self.process.pid:
                    self.known.add(child)

    def sample(self, status: dict[str, object]) -> float:
        self._discover()
        sizes: dict[int, int] = {}
        with suppress(psutil.NoSuchProcess):
            sizes[self.process.pid] = self._footprint(psutil.Process(self.process.pid))
        for child in self.known:
            with suppress(psutil.NoSuchProcess):
                sizes[child.pid] = self._footprint(child)
        total = sum(sizes.values()) / (1 << 30)
        status.update(current_memory_gib=total, process_count=len(sizes))
        if total > self.peak_gib:
            self.peak_gib = total
            largest = max(sizes, key=sizes.__getitem__)
            status.update(peak_memory_gib=total, peak_process_count=len(sizes),
                          largest_pid_at_peak=largest, largest_gib_at_peak=sizes[largest] / (1 << 30))
        return total

    def exited(self) -> bool:
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        return os.waitid(os.P_PID, self.process.pid, flags) is not None

    def _read(self, timeout: float) -> bool:
        stream = self.process.stdout
        assert stream is not None
        if self.eof or not select.select([stream], [], [], timeout)[0]:
            return False
        data = os.read(stream.fileno(), JobFiles.LOG_BYTES)
        if not data:
            self.eof = True
            return False
        self.tail.extend(data)
        del self.tail[:-JobFiles.LOG_BYTES]
        self.dirty = True
        return True

    def collect_until(self, deadline: float) -> None:
        while (remaining := deadline - time.monotonic()) > 0:
            if self.eof:
                time.sleep(remaining)
                break
            self._read(remaining)

    def publish_log(self, path: Path) -> None:
        if self.dirty:
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(self.tail)
            temporary.replace(path)
            self.dirty = False

    def _kill_group(self) -> None:
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            if sys.platform != "darwin" or not self.exited():
                raise

    def finish(self, status: dict[str, object]) -> None:
        try:
            self._discover()
        finally:
            try:
                self._kill_group()
                for child in self.known:
                    with suppress(psutil.NoSuchProcess):
                        child.kill()
            finally:
                status["exit_code"] = self.process.wait()
                assert self.process.stdout is not None
                with self.process.stdout:
                    for _ in range(64):
                        if not self._read(0):
                            break
