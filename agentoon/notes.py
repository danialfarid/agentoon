from typing import Literal, Self

from pydantic import model_validator

from agentoon.config import Schema, Text


class MemoryEdit(Schema):
    op: Literal["add", "update", "remove"]
    old: Text | None = None
    text: Text | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if (self.old is not None) != (self.op != "add") or (self.text is not None) != (self.op != "remove"):
            raise ValueError("add needs text, update needs old and text, remove needs old")
        if any(len(value.splitlines()) != 1 for value in (self.old, self.text) if value):
            raise ValueError("Memory edits address one complete line at a time")
        return self
