import shutil
import tomllib
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

LegacyLevel = Annotated[int, Field(ge=1, le=4)]
Text = Annotated[str, Field(min_length=1)]
Provider = Literal["codex", "claude"]
ID_PATTERN = r"[a-zA-Z0-9][a-zA-Z0-9./_-]*(?:\[1m\])?"
ModelID = Annotated[str, StringConstraints(pattern=rf"^{ID_PATTERN}$", strip_whitespace=False)]
ModelName = Annotated[
    str, StringConstraints(pattern=rf"^(?:(?:codex|claude):)?{ID_PATTERN}$", strip_whitespace=False)
]
EffortName = Annotated[str, StringConstraints(pattern=r"^[a-z]+$", strip_whitespace=False)]
CONFIG = "agentoon.toml"
DESCRIPTION_LIMIT = 120


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Choice(Schema):
    model: LegacyLevel | ModelName | None = None
    effort: LegacyLevel | EffortName | None = None
    agents: Annotated[list[ModelName], Field(min_length=1)] | None = None

    def explicit(self) -> tuple[str, str]:
        if not isinstance(self.model, str) or ":" not in self.model or not isinstance(self.effort, str):
            raise ValueError("Specify both model as provider:ID and effort by name")
        return self.model, self.effort


Kind = Literal["task", "domain", "code", "ops"]


class Scope(Choice):
    description: Annotated[str, StringConstraints(
        strip_whitespace=False, max_length=DESCRIPTION_LIMIT, pattern=r"^[^\r\n]*\S[^\r\n]*$"
    )] | None = None
    kind: Kind | None = None
    packages: list[Text] | None = None


class LegacyCandidate(Schema):
    provider: Provider
    name: ModelID
    percent: Annotated[int, Field(ge=1, le=100)] | None = None


class Route(Schema):
    provider: Provider
    name: str
    effort: str


class Assignment(Schema):
    model: LegacyLevel | ModelName
    effort: LegacyLevel | EffortName
    route: Route | None = None


class Digestion(Choice):
    model: ModelName | None = None
    effort: EffortName | None = None
    idle_hours: float | None = Field(default=None, gt=0)
    max_hours: float = Field(default=24, gt=0)
    daily_at: Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")] | None = None


class Tools(Schema):
    ops_scratch: Text | None = None
    termdeck: Text | None = None
    serena: bool = True
    debugger: list[Text] = Field(default_factory=list)


PromptSection = Literal["git_status", "command_history", "skills", "delegation", "model_catalog", "coordinator_tools"]


class Prompt(Schema):
    exclude: list[PromptSection] = Field(default_factory=list)
    codex_shared_cache: bool = True


class Config(Schema):
    prompt: Prompt = Field(default_factory=Prompt)
    native_memory: bool = False
    exclude_dirs: list[Text] = Field(default_factory=list)
    digestion: Digestion = Field(default_factory=Digestion)
    tools: Tools = Field(default_factory=Tools)
    backend: Literal["direct", "termdeck"] = "direct"
    parallelism: int = Field(default=3, ge=1)
    max_depth: int = Field(default=2, ge=0)
    max_children: int = Field(default=4, ge=1)
    efforts: dict[Provider, Annotated[list[EffortName], Field(min_length=1)]]
    models: dict[Provider, Annotated[list[ModelID], Field(min_length=1)]]

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_routing(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        settings = {key: value for key, value in data.items() if key not in {"model", "effort", "complexity"}}
        groups = settings.get("models")
        if not isinstance(groups, dict) or set(groups) != {"1", "2", "3", "4"}:
            return settings
        models: dict[Provider, list[str]] = {}
        table = TypeAdapter(dict[str, object])
        digestion = table.validate_python(settings.get("digestion", {}), strict=True)
        efforts = table.validate_python(settings.get("efforts", {}), strict=True)
        choice = Choice(model=digestion.get("model"), effort=digestion.get("effort"))
        for level, entries in groups.items():
            if not isinstance(entries, list) or not entries:
                raise ValueError("Empty legacy model group")
            candidates = [LegacyCandidate.model_validate(item) for item in entries]
            if isinstance(choice.model, int) and str(choice.model) == level:
                first = candidates[0]
                choice.model = f"{first.provider}:{first.name}"
            for candidate in candidates:
                names = models.setdefault(candidate.provider, [])
                if candidate.name not in names:
                    names.append(candidate.name)
        settings["models"] = models
        if isinstance(choice.model, str):
            if ":" not in choice.model:
                providers = [provider for provider, names in models.items() if choice.model in names]
                if len(providers) != 1:
                    raise ValueError("Specify the provider for the legacy digestion model")
                choice.model = f"{providers[0]}:{choice.model}"
            if isinstance(choice.effort, int):
                names = efforts.get(choice.model.partition(":")[0])
                if not isinstance(names, list) or len(names) < choice.effort:
                    raise ValueError("Missing legacy digestion effort")
                choice.effort = names[choice.effort - 1]
            settings["digestion"] = {**digestion, **choice.model_dump(exclude_none=True)}
        return settings

    @model_validator(mode="after")
    def validate_routes(self) -> Self:
        if not self.models or self.models.keys() - self.efforts.keys():
            raise ValueError("Define models and matching provider efforts")
        if self.digestion.model is not None or self.digestion.effort is not None:
            self.digestion.explicit()
        return self

    @classmethod
    def read(cls, root: Path) -> Self:
        return cls.model_validate(tomllib.loads((root / CONFIG).read_text(encoding="utf-8")))

    def named_model(self, model: str) -> tuple[Provider, str]:
        for provider, names in self.models.items():
            prefix = f"{provider}:"
            if model.startswith(prefix) and (name := model.removeprefix(prefix)) in names:
                return provider, name
        raise ValueError(f"Unknown project model {model!r}; specify provider:ID")

    def allowed(self, model: str, agents: list[str] | None) -> bool:
        if agents is None or model in agents:
            return True
        # Older folder restrictions can use an unambiguous bare ID.
        name = model.partition(":")[2]
        return name in agents and sum(name in group for group in self.models.values()) == 1

    def available(self) -> dict[str, list[str]]:
        return {f"{provider}:{name}": self.efforts[provider]
                for provider, names in self.models.items() if shutil.which(provider) for name in names}

    def select(self, choice: Choice) -> Route:
        model, effort = choice.explicit()
        provider, name = self.named_model(model)
        if effort not in self.efforts[provider]:
            raise ValueError(f"Unknown effort {effort!r} for {provider}")
        if not self.allowed(model, choice.agents):
            raise ValueError(f"Model {model!r} is outside the folder's allowed agents")
        if not shutil.which(provider):
            raise FileNotFoundError(f"Provider executable {provider} not found on PATH")
        return Route(provider=provider, name=name, effort=effort)
