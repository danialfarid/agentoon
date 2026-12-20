from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO
from urllib.parse import urlparse
from uuid import NAMESPACE_URL, uuid5

from aiohttp import ClientSession, ClientTimeout, web

from agentoon.config import Prompt, Provider
from agentoon.context_meter import ContextMeter
from agentoon.instructions import Instructions
from agentoon.prompt_filter import PromptFilter
from agentoon.permission_prompt import PermissionPrompt


class PromptTrace:
    fields = frozenset({"model", "instructions", "system", "messages", "input", "tools", "tool_choice",
              "reasoning", "thinking", "output_config", "text"})
    excluded_headers = frozenset({"host", "connection", "content-length", "transfer-encoding", "keep-alive"})
    secret = re.compile(r"(?i)(bearer\s+|\bsk-(?:proj-|ant-)?)[a-z0-9._~-]{16,}")

    def __init__(self, provider: Provider, preview: bool = False, settings: Prompt | None = None,
                 *, permission: str = "default", tool_free: bool = False, trace_file: bool = False, context_prefix: str = "",
                 role_instructions: str = "", project: Path | None = None, cache_scope: tuple[str, ...] = ()) -> None:
        self.filter = PromptFilter(settings, tool_free=tool_free, permission=permission if role_instructions else None)
        self.cache_namespace = (
            uuid5(NAMESPACE_URL, json.dumps(["agentoon", project.resolve().as_uri(), *cache_scope]))
            if provider == "codex" and project and context_prefix and cache_scope
            and (settings is None or settings.codex_shared_cache) else None
        )
        if role_instructions:
            role_instructions = Instructions.join(role_instructions, PermissionPrompt.prefix(provider, permission, project))
        self.role_instructions = role_instructions
        self.context_prefix = context_prefix
        self.trace_file = trace_file
        self.output: TextIO | None = None
        self.verbose = False
        self.provider = provider
        self.preview = preview
        self.count = 0
        self.meter: ContextMeter | None = None
        self.skip_own_calls = False
        self.prefix = "/" + secrets.token_hex(16)

    @staticmethod
    def codex_proxy() -> str | None:
        proxy = os.environ.get("AGENTOON_CODEX_BASE_URL")
        if proxy:
            parsed = urlparse(proxy)
            if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("AGENTOON_CODEX_BASE_URL must be a local HTTP proxy")
        return proxy

    def upstream(self) -> str:
        if self.provider == "codex":
            return self.codex_proxy() or "https://chatgpt.com/backend-api/codex"
        return os.environ.get("AGENTOON_CLAUDE_UPSTREAM") or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"

    async def receive(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        path = request.raw_path[len(self.prefix):]
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in self.excluded_headers and k.lower() != "content-encoding"}
        if request.path.endswith("/responses" if self.provider == "codex" else "/messages"):
            data = json.loads(body)
            removed = self.filter.apply(self.provider, data)
            before = len(body)
            # Claude Code's own calls (quota probe, session title) carry no tools; an agent's always carry Agentoon's.
            agent_call = not self.skip_own_calls or bool(data.get("tools"))
            if self.role_instructions and agent_call:
                self.filter.add_instructions(self.provider, data, self.role_instructions)
            if self.context_prefix and agent_call:
                self.filter.prepend_context(self.provider, data, self.context_prefix)
            if self.cache_namespace:
                identifier = str(uuid5(self.cache_namespace, data["model"]))
                data["prompt_cache_key"] = identifier
                headers = {k: v for k, v in headers.items() if k.lower() != "session-id"}
                headers["session-id"] = identifier
            if removed or (agent_call and (self.context_prefix or self.role_instructions)):
                body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            self.count += 1
            if self.meter and not self.preview:
                self.meter.observe(data, self.context_prefix)
            if self.verbose:
                prompt = {key: value for key, value in data.items() if key in self.fields}
                record = {"provider": self.provider, "request": self.count, "removed": removed,
                          "bytes_before": before, "bytes_after": len(body), "prompt": prompt}
                if self.context_prefix or self.role_instructions:
                    prefix = (self.role_instructions + self.context_prefix).encode()
                    record.update(context_bytes=len(prefix), context_sha256=hashlib.sha256(prefix).hexdigest())
                if self.cache_namespace:
                    record["cache_scope"] = hashlib.sha256(identifier.encode()).hexdigest()[:12]
                print(self.secret.sub("[redacted]", json.dumps(record, ensure_ascii=False)),
                      file=self.output or sys.stderr, flush=True)
                if self.output:
                    print(f"{self.provider} request {self.count} · {before} → {len(body)} bytes", flush=True)
        if self.preview:
            return web.json_response({"error": {"type": "invalid_request_error", "message": "Local preview"}}, status=400)
        url = self.upstream().rstrip("/") + path
        async with (
            ClientSession(auto_decompress=False, timeout=ClientTimeout(total=None, sock_connect=30)) as client,
            client.request(request.method, url, data=body, headers=headers, allow_redirects=False) as response,
        ):
            outgoing = web.StreamResponse(status=response.status, headers={
                k: v for k, v in response.headers.items() if k.lower() not in self.excluded_headers
            })
            await outgoing.prepare(request)
            async for chunk in response.content.iter_any():
                await outgoing.write(chunk)
            return outgoing

    @asynccontextmanager
    async def listen(self, verbose: bool) -> AsyncIterator[str | None]:
        self.verbose = verbose or self.preview
        if not self.verbose and not self.filter.exclude and not self.context_prefix and not self.role_instructions:
            yield None
            return
        app = web.Application(client_max_size=0)
        app.router.add_route("*", self.prefix + "/{path:.*}", self.receive)
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            with ExitStack() as stack:
                if self.verbose and self.trace_file:
                    self.output = stack.enter_context(NamedTemporaryFile(
                        mode="w", encoding="utf-8", prefix="agentoon-prompts-", suffix=".jsonl", delete=False))
                    print(f"API prompts saved to {self.output.name}", flush=True)
                yield f"http://127.0.0.1:{runner.addresses[0][1]}{self.prefix}"
        finally:
            await runner.cleanup()
