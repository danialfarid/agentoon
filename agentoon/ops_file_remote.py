import ipaddress
import re
import shlex
import socket
import subprocess
import sys
from pathlib import Path
from typing import BinaryIO

from agentoon.ops_file_paths import Paths

REMOTE_READ = """
import hashlib, os, stat, sys
source, start, prefix = sys.argv[1:]
parent = os.open("/", os.O_DIRECTORY)
parts = source.strip("/").split("/")
for part in parts[:-1]:
    child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    os.close(parent)
    parent = child
if not stat.S_ISREG(os.stat(parts[-1], dir_fd=parent, follow_symlinks=False).st_mode):
    sys.exit(1)
fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
before = os.fstat(fd)
if not stat.S_ISREG(before.st_mode) or not 0 <= int(start) <= before.st_size:
    sys.exit(1)
digest = hashlib.sha256()
output = sys.stdout.buffer
for sending, remaining in ((False, int(start)), (True, before.st_size - int(start))):
    if sending:
        if digest.hexdigest() != prefix:
            sys.exit(1)
        output.write(before.st_size.to_bytes(8, "big"))
    while remaining:
        block = os.read(fd, min(remaining, 1048576))
        if not block:
            sys.exit(1)
        digest.update(block)
        if sending:
            output.write(block)
        remaining -= len(block)
after = os.fstat(fd)
if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
    sys.exit(1)
output.write(digest.digest())
"""


class Remote:
    def __init__(self, policy: dict[str, object], host: str, source: Path, thunderbolt: bool) -> None:
        hosts = policy.get("hosts")
        if not isinstance(hosts, dict) or not isinstance(hosts.get(host), dict):
            raise PermissionError("Unknown SSH source host")
        target: dict[str, object] = hosts[host]
        if not {"address", "interface", "source_roots"} <= target.keys():
            raise ValueError("SSH host needs address, interface and source_roots")
        roots = target["source_roots"]
        address = target["address"]
        interface = target["interface"]
        if not isinstance(roots, list) or not any(
            isinstance(root, str) and Paths.absolute(root) in source.parents for root in roots
        ):
            raise PermissionError("Source outside configured SSH roots")
        if not isinstance(address, str) or not re.fullmatch(
            r"(?:[\w.][\w.-]*@)?[\w:][\w.:-]*", address, re.ASCII
        ):
            raise ValueError("Invalid SSH address")
        if not isinstance(interface, str) or not re.fullmatch(r"[\w.-]+", interface, re.ASCII):
            raise ValueError("Invalid SSH interface")
        hostname = address.split("@")[-1]
        addresses = socket.getaddrinfo(hostname, 22, type=socket.SOCK_STREAM)
        ip = str(ipaddress.ip_address(addresses[0][4][0]))
        self.verify_route(ip, interface, thunderbolt)
        self.interface: str = interface
        self.source: Path = source
        self.command: list[str] = [
            "ssh", "-F", "/dev/null", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
            "-oConnectTimeout=10", "-oServerAliveInterval=15", "-oServerAliveCountMax=3",
            f"-oHostName={ip}", f"-oHostKeyAlias={hostname}", "--", address,
        ]

    @staticmethod
    def inspect(*command: str) -> str:
        return subprocess.run(command, capture_output=True, text=True, check=True, timeout=10).stdout

    @classmethod
    def verify_route(cls, ip: str, interface: str, thunderbolt: bool) -> None:
        if sys.platform == "darwin":
            route = cls.inspect("/sbin/route", "-n", "get", ip)
            match = re.search(r"^\s*interface:\s*(\S+)", route, re.MULTILINE)
        else:
            route = cls.inspect("ip", "route", "get", ip)
            match = re.search(r"\bdev\s+(\S+)", route)
        if not match or match[1] != interface:
            raise PermissionError("SSH route does not match the configured interface")
        if not thunderbolt:
            return
        if sys.platform == "darwin":
            ports = cls.inspect("/usr/sbin/networksetup", "-listallhardwareports")
            pattern = r"^Hardware Port: Thunderbolt[^\n]*\nDevice: (\S+)"
            if interface in re.findall(pattern, ports, re.MULTILINE):
                return
        else:
            driver = Path("/sys/class/net") / interface / "device/driver"
            if driver.resolve().name == "thunderbolt-net":
                return
        raise PermissionError("Unable to verify Thunderbolt interface")

    def copy(self, output: BinaryIO, start: int, prefix: str) -> str:
        command = shlex.join(["python3", "-I", "-B", "-S", "-c", REMOTE_READ, str(self.source),
                              str(start), prefix])
        with subprocess.Popen([*self.command, command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            try:
                stream = process.stdout
                if stream is None:
                    raise OSError("Missing SSH stream")
                header = stream.read(8)
                remaining = int.from_bytes(header, "big") - start
                if len(header) != 8 or remaining < 0:
                    raise OSError("SSH source unavailable or partial checksum mismatch")
                while remaining:
                    block = stream.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise OSError("Interrupted SSH transfer")
                    output.write(block)
                    remaining -= len(block)
                checksum = stream.read(32)
                if len(checksum) != 32 or stream.read(1) or process.wait(timeout=10):
                    raise OSError("SSH transfer failed or source changed")
                return checksum.hex()
            finally:
                if process.poll() is None:
                    process.kill()
