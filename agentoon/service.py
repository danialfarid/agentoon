from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from agentoon.desktop.core import Desktop
from agentoon.workspace import Workspace


class DesktopService:
    label = "com.agentoon.desktop"
    linux_unit = "agentoon.service"

    def __init__(self) -> None:
        if sys.platform not in {"darwin", "linux"}:
            raise RuntimeError("Desktop services require macOS or Linux with systemd.")
        self.mac = sys.platform == "darwin"
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{self.label}"
        self.home = Path.home()
        self.log = self.home / "Library/Logs/agentoon-desktop.log"
        config = Path(os.environ.get("XDG_CONFIG_HOME") or self.home / ".config")
        self.unit = (self.home / "Library/LaunchAgents" / f"{self.label}.plist" if self.mac
                     else config / "systemd/user" / self.linux_unit)

    @staticmethod
    def launcher() -> list[str]:
        if os.environ.get("AGENTOON_INSTALL_METHOD") == "npm":
            wrapper = Path(os.environ.get("AGENTOON_NPM_BIN", ""))
            if not wrapper.is_absolute() or not wrapper.is_file():
                raise ValueError("Run service install from the global npm launcher.")
            return [str(wrapper)]
        directory, cellar, _ = str(Path(__file__).resolve()).partition("/Cellar/agentoon/")
        if cellar:
            return [str(Path(directory) / "opt/agentoon/bin/agentoon")]
        entry = Path(sys.executable).parent / "agentoon"
        if entry.is_file():
            return [str(entry)]
        return [sys.executable, "-I", "-m", "agentoon"]

    @staticmethod
    def service_path() -> str:
        paths = [item for item in os.get_exec_path() if Path(item).is_absolute()]
        return os.pathsep.join(dict.fromkeys([*paths, "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin",
                                               "/usr/sbin", "/sbin"]))

    def render(self, command: list[str]) -> bytes:
        path = self.service_path()
        if self.mac:
            return plistlib.dumps(dict(Label=self.label, ProgramArguments=command, WorkingDirectory=str(self.home),
                                       EnvironmentVariables={"PATH": path, "AGENTOON_MANAGED_SERVICE": "1"}, RunAtLoad=True, KeepAlive=True,
                                       ThrottleInterval=30, StandardOutPath=str(self.log), StandardErrorPath=str(self.log)))
        argv = " ".join(json.dumps(arg, ensure_ascii=False).replace("%", "%%").replace("$", "$$")
                        for arg in command)
        environment = json.dumps("PATH=" + path, ensure_ascii=False).replace("%", "%%")
        return (f"[Unit]\nDescription=Agentoon desktop\n\n[Service]\nWorkingDirectory=%h\n"
                f"Environment={environment}\nEnvironment=AGENTOON_MANAGED_SERVICE=1\nExecStart={argv}\nRestart=always\nRestartSec=15\n"
                "KillMode=process\n\n[Install]\nWantedBy=default.target\n").encode()

    def manager(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        manager = ["launchctl"] if self.mac else ["systemctl", "--user"]
        result = subprocess.run([*manager, *arguments], text=True, capture_output=True)
        if check and result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"{manager[0]} failed")
        return result

    def running(self) -> bool:
        if self.mac:
            return "state = running" in self.manager("print", self.target, check=False).stdout
        return self.manager("is-active", "--quiet", self.linux_unit, check=False).returncode == 0

    def install(self, root: Path, port: int, no_dreamer: bool) -> None:
        from termdeck.environment_check import EnvironmentCheck

        root = root.expanduser().resolve(strict=True)
        Desktop.require_project(root)
        if not 1 <= port <= 65535:
            raise ValueError("Port must be from 1 to 65535")
        project = Workspace(root, termdeck_port=port)
        EnvironmentCheck.raise_if_required_missing()
        command = [*self.launcher(), "--root", str(root), "desktop", "--port", str(port)]
        dream = project.config.dream
        if dream and not no_dreamer:
            command.append("--with-dreamer")
        if not shutil.which(command[0]):
            raise FileNotFoundError(command[0])
        if not self.unit.exists():
            with Desktop.claim_state(Desktop.state_path()):
                pass
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        if self.mac:
            self.log.parent.mkdir(parents=True, exist_ok=True)
        if self.unit.is_symlink():
            raise ValueError(f"Refusing a linked service file: {self.unit}")
        if self.unit.exists():
            self.manage("stop")
        Workspace.save(self.unit, self.render(command).decode())
        if not self.mac:
            self.manager("daemon-reload")
            self.manager("enable", self.linux_unit)
        self.manage("start")
        print(f"Desktop http://127.0.0.1:{port} for {root}")
        if dream and not no_dreamer:
            print(f"Scheduled Dreamer enabled for {root} using {dream.model} {dream.effort}. Model usage may be billed.")
        else:
            print("Scheduled Dreamer off." if no_dreamer else "Scheduled Dreamer off. Project has no [dream] settings.")

    def manage(self, action: str) -> None:
        if action == "status":
            if not self.unit.is_file():
                print("Agentoon service is not installed.")
                return
            print(f"Agentoon desktop {'running' if self.running() else 'stopped'} ({self.unit})")
            print(f"Log: {self.log}" if self.mac else "Logs: journalctl --user -u agentoon.service")
            return
        if self.unit.is_symlink() or not self.unit.is_file():
            raise ValueError("No installed service. Run agentoon service install in an initialized project.")
        if self.mac:
            loaded = self.manager("print", self.target, check=False).returncode == 0
            if action in {"stop", "uninstall"}:
                if loaded:
                    self.manager("bootout", self.target)
            elif not loaded:
                self.manager("bootstrap", self.domain, str(self.unit))
            elif action == "restart":
                self.manager("kickstart", "-k", self.target)
            else:
                self.manager("kickstart", self.target)
        elif action == "uninstall":
            self.manager("disable", "--now", self.linux_unit)
        else:
            self.manager(action, self.linux_unit)
        if action == "uninstall":
            self.unit.unlink()
            if not self.mac:
                self.manager("daemon-reload")
            print("Removed the Agentoon login service. Project and desktop data retained.")
