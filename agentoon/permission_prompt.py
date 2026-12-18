import json
from pathlib import Path

from agentoon.config import Provider
from agentoon.instructions import Instructions


class PermissionPrompt:
    flags = {
        "codex": {"default": [], "read-only": ["--sandbox", "read-only"],
                  "workspace-write": ["--sandbox", "workspace-write"],
                  "full-access": ["--dangerously-bypass-approvals-and-sandbox"]},
        "claude": {"default": [], "accept-edits": ["--permission-mode", "acceptEdits"],
                   "auto": ["--permission-mode", "auto"], "full-access": ["--dangerously-skip-permissions"],
                   "manual": ["--permission-mode", "manual"], "dont-ask": ["--permission-mode", "dontAsk"],
                   "plan": ["--permission-mode", "plan"]},
    }

    aliases = {"danger-full-access": "full-access", "bypassPermissions": "full-access",
               "acceptEdits": "accept-edits", "dontAsk": "dont-ask"}

    @classmethod
    def launch_mode(cls, arguments: list[str]) -> str:
        if "--dangerously-bypass-approvals-and-sandbox" in arguments or "--dangerously-skip-permissions" in arguments:
            return "full-access"
        for index, argument in enumerate(arguments):
            flag, _, value = argument.partition("=")
            if flag in {"--sandbox", "--permission-mode", "-s"}:
                mode = value or arguments[index + 1]
                return cls.aliases.get(mode, mode)
        return "default"

    @staticmethod
    def worker_mode(provider: Provider, write: bool, full_access: bool) -> str:
        if write and full_access:
            return "full-access"
        if provider == "codex":
            return "workspace-write" if write else "read-only"
        return "accept-edits" if write else "dont-ask"

    @classmethod
    def prefix(cls, provider: Provider, mode: str, root: Path | None) -> str:
        if mode not in cls.flags[provider]:
            raise ValueError(f"Unknown {provider} permission mode {mode}")
        return Instructions.join(Instructions.read(provider, root=root),
                                 Instructions.read("permissions", root=root),
                                 Instructions.read("permissions-" + mode, root=root))

    @staticmethod
    def base_arguments(provider: Provider) -> list[str]:
        base = str(Instructions.directory / "worker.md")
        if provider == "claude":
            return ["--system-prompt-file", base]
        return ["-c", "project_doc_max_bytes=0", "-c", f"model_instructions_file={json.dumps(base)}"]
