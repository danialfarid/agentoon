from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

from agentoon.config import Config


class DreamSchedule:
    logger = logging.getLogger("uvicorn.error")

    def __init__(self, root: Path) -> None:
        self.root = root

    async def run(self) -> None:
        self.logger.info("Agentoon Dreamer schedule active for %s", self.root)
        while True:
            try:
                if Config.read(self.root).dream:
                    await self.check()
            except (OSError, ValueError, RuntimeError) as error:
                self.logger.error("Dreamer check failed for %s, retrying in 15 minutes: %s", self.root, error)
                await asyncio.sleep(900)
            else:
                await asyncio.sleep(60)

    async def check(self) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-IB", "-m", "agentoon", "--root", str(self.root), "dream", "--due",
            stdin=asyncio.subprocess.DEVNULL,
        )
        try:
            if await process.wait():
                raise RuntimeError(f"agentoon dream exited with status {process.returncode}")
        finally:
            if process.returncode is None:
                process.terminate()
                await process.wait()
