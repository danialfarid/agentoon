import re
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import Field

from agentoon.config import Schema, Text

DESCRIPTION = "desc.md"
Status = Literal["backlog", "active", "blocked", "done"]


class TaskDescription(Schema):
    status: Status
    points: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    impact: int | None = Field(default=None, ge=1, le=5)
    dependencies: list[Text] = Field(default_factory=list)
    priority: int | None = None

    @classmethod
    def parse(cls, text: str, path: Path) -> tuple["TaskDescription", str]:
        header, separator, requirements = text.removeprefix("+++\n").partition("\n+++")
        if not text.startswith("+++\n") or not separator or (requirements and not requirements.startswith("\n")):
            raise ValueError(f"Expected +++ delimited TOML in {path}")
        try:
            return cls.model_validate(tomllib.loads(header)), requirements.strip()
        except ValueError:
            raise ValueError(f"Invalid task metadata in {path}") from None

    @staticmethod
    def initial(status: Status, requirements: str = "") -> str:
        header = f'+++\nstatus = "{status}"\n+++\n'
        return header + f"\n{requirements.strip()}\n" if requirements.strip() else header

    @classmethod
    def changed(cls, text: str, path: Path, status: Status) -> str:
        current, _ = cls.parse(text, path)
        if current.status == status:
            return text
        header, _, body = text.partition("\n+++")
        updated, count = re.subn(r"""(?m)^(\s*status\s*=\s*)["'][a-z]+["']""",
                                 rf'\g<1>"{status}"', header, count=1)
        if not count:
            raise ValueError(f"Expected a status line in {path}")
        return updated + "\n+++" + body
