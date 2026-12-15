from pydantic import Field, model_validator

from agentoon.config import Schema, Text
from agentoon.notes import MemoryEdit
from agentoon.workspace import Step


class WorkerNotes(Schema):
    memory_updates: list[MemoryEdit] = Field(default_factory=list)
    package_memory: dict[Text, Text] = Field(default_factory=dict)
    memory: str = ""


class Result(WorkerNotes):
    answer: Text


class Plan(WorkerNotes):
    children: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_names(self) -> "Plan":
        if len({child.target.casefold() for child in self.children}) != len(self.children):
            raise ValueError("Subtasks need distinct names")
        return self
