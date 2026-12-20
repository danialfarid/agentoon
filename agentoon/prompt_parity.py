import asyncio
import difflib
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from aiohttp import web

from agentoon.code_tools import CodeTools
from agentoon.config import Kind, Provider
from agentoon.instructions import Instructions
from agentoon.permission_prompt import PermissionPrompt
from agentoon.providers import Providers
from agentoon.trace import PromptTrace


class LocalCapture(PromptTrace):
    def __init__(self, provider: Provider) -> None:
        super().__init__(provider, preview=True)
        self.first: dict[str, Any] | None = None

    async def receive(self, request: web.Request) -> web.Response:
        if self.first is None and request.path.endswith("/responses" if self.provider == "codex" else "/messages"):
            self.first = await request.json()
        return web.json_response({"error": {"type": "invalid_request_error", "message": "Local preview"}}, status=400)

    async def capture(self, cwd: Path, flags: list[str], kind: Kind | None = None) -> dict[str, Any]:
        async with self.listen(False) as url:
            env = os.environ.copy()
            if self.provider == "codex":
                command = ["codex", "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                           "--color", "never", "-c", "project_doc_max_bytes=0", "--disable", "memories",
                           *Providers.codex_proxy_arguments(url), *flags, "-"]
            else:
                env.update(ANTHROPIC_BASE_URL=url, ANTHROPIC_API_KEY="local-preview",
                           CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
                isolation = ["--disable-slash-commands", "--strict-mcp-config", "--tools", ""]
                if kind:
                    env.update(CodeTools.desktop_claude_environment(False))
                    isolation = CodeTools.desktop_claude_arguments(kind, [])
                command = ["claude", "-p", "--no-session-persistence", "--setting-sources", "",
                           *isolation, "--model", "sonnet", *flags]
            process = await asyncio.create_subprocess_exec(*command, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
                                                           stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            try:
                _, errors = await asyncio.wait_for(process.communicate(b"Local prompt check."), 45)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            if not self.first:
                detail = self.secret.sub("[redacted]", errors.decode(errors="replace").strip()[-360:])
                raise RuntimeError(f"No local {self.provider} capture. {detail}")
            return self.first


class PromptParity:
    @staticmethod
    def codex(data: dict[str, Any]) -> tuple[str, str]:
        blocks = [block["text"] for item in data["input"] if item.get("role") == "developer"
                  and item.get("type") == "message" for block in item["content"] if block.get("type") == "input_text"]
        base = next((block for block in blocks if not block.lstrip().startswith(("<", "## Memory"))), "")
        permission = next((block for block in blocks if block.startswith("<permissions instructions>")), "")
        if not base or not permission:
            raise ValueError("Codex changed its request layout. Inspect the local preview before updating the baseline.")
        permission = permission.partition("\n## Approved command prefixes")[0].removesuffix("</permissions instructions>")
        permission = re.sub(r"(?m)^ *The writable roots? (?:are|is) .*$", "", permission)
        return base.strip(), permission.rstrip() + "\n</permissions instructions>"

    @staticmethod
    def claude(data: dict[str, Any]) -> tuple[str, str]:
        system = data["system"]
        base = system if isinstance(system, str) else Instructions.join(*[
            block["text"].strip() for block in system if block.get("type") == "text"
            and not block["text"].startswith("x-anthropic-billing-header:")])
        if not base:
            raise ValueError("Claude returned no system prompt")
        return base.strip(), ""

    @staticmethod
    def payload(data: dict[str, Any]) -> str:
        # What Claude Code adds around the system prompt for a desktop role: a new tool, a grown description
        # or a new context block shows up here when the CLI changes.
        tools = sorted(f"{tool['name']} {len(json.dumps(tool, separators=(',', ':')))}" for tool in data.get("tools", []))
        context = []
        for message in data["messages"]:
            blocks = message["content"] if isinstance(message["content"], list) else [{"type": "text", "text": message["content"]}]
            for block in blocks:
                text = block.get("text") or ""
                if message["role"] == "system" or text.startswith("<system-reminder>"):
                    label = re.findall(r"(?m)^#{1,2} .+$", text) or [line for line in text.splitlines()
                                                                      if line.strip() and not line.startswith("<")][:1]
                    context.append(f"{message['role']}: {', '.join(label)[:120]}")
        return "\n".join(["Tools (name, bytes): " + (", ".join(tools) or "none"), "Context blocks: " + ("; ".join(context) or "none")])

    @classmethod
    async def snapshot(cls, root: Path, provider: Provider) -> str:
        with TemporaryDirectory(prefix="agentoon-parity-") as scratch:
            cwd = Path(scratch)
            version = await asyncio.create_subprocess_exec(provider, "--version", cwd=cwd, stdout=asyncio.subprocess.PIPE)
            output, _ = await version.communicate()
            if version.returncode:
                raise RuntimeError(f"Unable to read the installed {provider} version")
            sections = [f"# {output.decode().strip()}", "## Original CLI instructions"]
            seen: dict[str, str] = {}
            for mode, flags in PermissionPrompt.flags[provider].items():
                data = await LocalCapture(provider).capture(cwd, flags)
                base, permission = cls.codex(data) if provider == "codex" else cls.claude(data)
                if mode == "default":
                    sections.append(base)
                    seen[base] = mode
                sections.append(f"### {mode}")
                if base not in seen:
                    sections.append(base)
                    seen[base] = mode
                if permission and permission not in seen:
                    sections.append(permission)
                    seen[permission] = mode
                else:
                    sections.append(f"Same as {seen[permission or base]}." if seen[permission or base] != mode
                                    else "No separate permission block.")
            if provider == "claude":
                sections.append("## Desktop roles (print mode)")
                for role, kind in (("expert", "domain"), ("reader", "reader"), ("coder", "code")):
                    sections.extend([f"### {role}", cls.payload(await LocalCapture(provider).capture(cwd, [], kind))])
            sections.extend(["## Agentoon replacement", Instructions.read("worker"),
                             Instructions.read(provider, root=root), Instructions.read("permissions", root=root)])
            for mode in PermissionPrompt.flags[provider]:
                sections.extend([f"### {mode}", Instructions.read("permissions-" + mode, root=root) or "(No additional text.)"])
            result = Instructions.join(*sections) + "\n"
            result = result.replace(str(cwd), "<workspace>").replace(str(Path.home()), "<home>")
            if PromptTrace.secret.search(result) or any(marker in result for marker in
                    ("## Approved command prefixes", "<environment_context>", "# AGENTS.md instructions for", "<skills_instructions>")):
                raise ValueError(f"Unexpected private context in the {provider} capture")
            return result

    @classmethod
    async def check(cls, root: Path, provider: Provider | None, accept: bool) -> bool:
        pending: dict[Path, str] = {}
        for name in [provider] if provider else PermissionPrompt.flags:
            path = Instructions.path(root, f"original-{name}.md")
            current = await cls.snapshot(root, name)
            original = path.read_text() if path.exists() else ""
            if original == current:
                print(f"{name} matches {path}")
                continue
            pending[path] = current
            if not original:
                print(f"No baseline for {name} at {path}")
            elif not accept:
                print("".join(difflib.unified_diff(original.splitlines(True), current.splitlines(True),
                                                  fromfile=str(path), tofile=f"installed-{name}")), end="")
        if accept:
            for path, current in pending.items():
                Instructions.write(path, current)
                print(f"Saved {path}")
        elif pending:
            print("Review the changes, then use agentoon prompts check [provider] --accept to update the baseline.")
        return accept or not pending
