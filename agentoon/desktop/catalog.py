from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import httpx
from fastapi import HTTPException

from agentoon.desktop.pricing import ModelPricing
from agentoon.model_catalog import _desktop_models, _rows

if TYPE_CHECKING:
    from termdeck.server import TermdeckServer


class DesktopCatalog:
    logger = logging.getLogger("uvicorn.error")
    refresh_seconds = 3600
    sources = {
        "codex": "https://developers.openai.com/api/docs/pricing.md",
        "claude": "https://platform.claude.com/docs/en/about-claude/pricing.md",
    }

    def __init__(self, server: TermdeckServer, port: int) -> None:
        self.server = server
        self.port = port
        self.models: dict[str, dict[str, object]] = {}

    async def refresh_models(self, provider: str) -> None:
        try:
            payload = await asyncio.wait_for(self.server._load_agent_models(provider), 30)
            rows = _rows(payload, codex_cache=False)
            if not rows:
                raise ValueError("No usable models")
        except (HTTPException, RuntimeError, OSError, ValueError) as error:
            self.logger.warning("Agentoon %s model refresh failed: %s", provider, error)
            return
        _desktop_models[self.port, provider] = rows
        self.models[provider] = payload
        self.logger.info("Agentoon refreshed %d %s models", len(rows), provider)

    @staticmethod
    async def refresh_prices(client: httpx.AsyncClient, provider: str, url: str) -> None:
        try:
            response = await client.get(url)
            response.raise_for_status()
            count = ModelPricing.update(provider, response.text)
        except (httpx.HTTPError, ValueError) as error:
            DesktopCatalog.logger.warning("Agentoon %s pricing refresh failed: %s", provider, error)
            return
        DesktopCatalog.logger.info("Agentoon refreshed %d %s prices", count, provider)

    async def refresh(self) -> None:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            await asyncio.gather(*(self.refresh_models(provider) for provider in self.sources),
                                 *(self.refresh_prices(client, provider, url) for provider, url in self.sources.items()))

    async def run(self) -> None:
        try:
            while True:
                await self.refresh()
                await asyncio.sleep(self.refresh_seconds)
        finally:
            for provider in self.sources:
                _desktop_models.pop((self.port, provider), None)
