import re
import tomllib
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AliasChoices, BeforeValidator, ConfigDict, Field, StringConstraints

from agentoon.config import DESCRIPTION_LIMIT, Schema, Text

DESCRIPTION = "desc.md"
TICKET = "task.yaml"
COMPLETION_NOTE_LIMIT = 2000
REQUIREMENTS = "<!-- agentoon:requirements -->"
Title = Annotated[str, StringConstraints(max_length=DESCRIPTION_LIMIT, pattern=r"^[^\r\n]*\S[^\r\n]*$")]
Status = Literal["backlog", "active", "blocked", "done"]
Size = Literal["XS", "S", "M", "L", "XL"]


def validate_calendar_date(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Expected YYYY-MM-DD")
    date.fromisoformat(value)
    return value


CalendarDate = Annotated[str, BeforeValidator(validate_calendar_date)]


class TicketLoader(yaml.SafeLoader):
    yaml_implicit_resolvers = {key: [(tag, pattern) for tag, pattern in values
                                     if tag != "tag:yaml.org,2002:timestamp"]
                               for key, values in yaml.SafeLoader.yaml_implicit_resolvers.items()}

    def compose_node(self, parent: object, index: object) -> yaml.Node:
        if self.check_event(yaml.AliasEvent):
            raise ValueError("YAML aliases are not permitted")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        result = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ValueError("YAML merges are not permitted")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("Invalid or duplicate YAML key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


class TicketDumper(yaml.SafeDumper):
    def analyze_scalar(self, scalar: str) -> yaml.emitter.ScalarAnalysis:
        analysis = super().analyze_scalar(scalar)
        if ("\n" in scalar and all(character == "\n" or character.isprintable() for character in scalar)
                and not re.search(r"[\x85\u2028\u2029]", scalar)):
            analysis.allow_block = True
        return analysis

    def represent_markdown(self, value: "Markdown") -> yaml.ScalarNode:
        style = '"' if re.search(r"[\x85\u2028\u2029]", value) else "|"
        return self.represent_scalar("tag:yaml.org,2002:str", value, style=style)


class Markdown(str):
    pass


TicketDumper.add_representer(Markdown, TicketDumper.represent_markdown)


class TaskDescription(Schema):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=False, populate_by_name=True)
    status: Status | Literal["auto"]
    title: Title | None = None
    points: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    impact: int | None = Field(default=None, ge=1, le=5)
    dependencies: list[Text] = Field(default_factory=list)
    priority: int | None = Field(default=None, ge=1, le=5)
    eta_date: CalendarDate | None = Field(default=None, validation_alias=AliasChoices("end_date", "eta_date"), serialization_alias="end_date")
    size: Size | None = None
    description: str | None = None
    requirements: str | None = None
    completion_note: str | None = Field(default=None, max_length=COMPLETION_NOTE_LIMIT)
    blocked_reason: str | None = Field(default=None, max_length=COMPLETION_NOTE_LIMIT)

    @classmethod
    def parse_yaml(cls, text: str, path: Path) -> "TaskDescription":
        return cls._parsed_yaml(text, path).model_copy(deep=True)

    @classmethod
    @lru_cache(maxsize=512)
    def _parsed_yaml(cls, text: str, path: Path) -> "TaskDescription":
        try:
            value = yaml.load(text, Loader=TicketLoader)
            if (not isinstance(value, dict) or "eta_date" in value or not isinstance(value.get("title"), str)
                    or not isinstance(value.get("description"), str)
                    or ("requirements" in value and not isinstance(value["requirements"], str))):
                raise ValueError("Expected ticket mapping with end_date")
            return cls.model_validate(value)
        except (yaml.YAMLError, ValueError, TypeError) as error:
            raise ValueError(f"Invalid task ticket in {path}: {error}") from error

    def render_yaml(self) -> str:
        fields = self.model_dump(exclude_none=True, by_alias=True)
        for key in ("description", "requirements", "completion_note"):
            if key in fields:
                fields[key] = Markdown(fields[key])
        return yaml.dump(fields, Dumper=TicketDumper, allow_unicode=True, sort_keys=False, width=120)

    @classmethod
    def parse(cls, text: str, path: Path) -> tuple["TaskDescription", str]:
        header, separator, requirements = text.removeprefix("+++\n").partition("\n+++")
        if not text.startswith("+++\n") or not separator or (requirements and not requirements.startswith("\n")):
            raise ValueError(f"Expected +++ delimited TOML in {path}")
        try:
            return cls.model_validate(tomllib.loads(header)), requirements.strip()
        except ValueError:
            raise ValueError(f"Invalid task metadata in {path}") from None

    def sections(self, body: str, legacy_goal: str = "") -> tuple[str, str]:
        if self.description is not None or self.requirements is not None:
            return self.description or "", self.requirements or ""
        if not self.title:
            return legacy_goal, body
        lines = body.splitlines()
        markers = [index for index, line in enumerate(lines) if line == REQUIREMENTS]
        if not markers:
            return body.strip(), ""
        index = markers[0]
        return "\n".join(lines[:index]).strip(), "\n".join(lines[index + 1:]).strip()
