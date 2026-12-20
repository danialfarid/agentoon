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
SETTINGS = ".oo/settings.toml"
DESCRIPTION_LIMIT = 120


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Choice(Schema):
    model: LegacyLevel | ModelName | None = None
    effort: LegacyLevel | EffortName | None = None
    agents: list[ModelName] | None = None

    def explicit(self) -> tuple[str, str]:
        if not isinstance(self.model, str) or ":" not in self.model or not isinstance(self.effort, str):
            raise ValueError("Specify both model as provider:ID and effort by name")
        return self.model, self.effort


Kind = Literal["task", "domain", "code", "ops", "reader", "ux", "browser"]
ROOT_SPECIALISTS = {"ops": "DevOps", "ux": "UX", "browser": "Browser"}
RequestPermission = Literal["read-only", "workspace-write", "full-access"]


class Scope(Choice):
    permission: RequestPermission | None = None
    description: Annotated[str, StringConstraints(
        strip_whitespace=False, max_length=DESCRIPTION_LIMIT, pattern=r"^[^\r\n]*\S[^\r\n]*$"
    )] | None = None
    kind: Kind | None = None
    packages: list[Text] | None = None


class DomainSettings(Scope):
    expert: ModelName | None = None
    reader: ModelName | None = None
    coder: ModelName | None = None
    ops: ModelName | None = None
    ux: ModelName | None = None
    browser: ModelName | None = None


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


class DreamSettings(Choice):
    max_input_chars: int | None = Field(default=None, gt=0)

    @property
    def input_limit(self) -> int:
        if self.max_input_chars is not None:
            return self.max_input_chars
        model = str(self.model)
        if model.startswith("codex:") and model.endswith("-astra"):
            return 450000
        if model.startswith(("claude:fable", "claude:claude-fable")):
            return 750000
        return 160000


class Digestion(Choice):
    model: ModelName | None = None
    effort: EffortName | None = None
    idle_hours: float | None = Field(default=None, gt=0)
    max_hours: float = Field(default=24, gt=0)
    daily_at: Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")] | None = None


class Tools(Schema):
    sibling_sources: list[Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")]] = Field(default_factory=list)
    ops_scratch: Text | None = None
    termdeck: Text | None = None
    debugger: list[Text] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def discard_legacy_serena(cls, value: object) -> object:
        if isinstance(value, dict) and "serena" in value:
            return {key: item for key, item in value.items() if key != "serena"}
        return value


PromptSection = Literal["git_status", "command_history", "skills", "delegation", "model_catalog", "coordinator_tools"]


class Prompt(Schema):
    exclude: list[PromptSection] = Field(default_factory=list)
    codex_shared_cache: bool = True


class MemorySettings(Schema):
    compact_after_chars: int = Field(default=20000, gt=0)
    growth_chars: int = Field(default=10000, ge=0)
    frequent_hours: float = Field(default=24, gt=0)
    maximum_chars: int = Field(default=80000, gt=0)
    prompt_alert_chars: int = Field(default=100000, gt=0)  # About 25K tokens.
    scopes: dict[Text, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_limits(self) -> Self:
        if any(not 0 < value <= self.maximum_chars for value in [self.compact_after_chars, *self.scopes.values()]):
            raise ValueError("Memory limits must be positive and within maximum_chars")
        return self


class Config(Schema):
    memory: MemorySettings = Field(default_factory=MemorySettings)
    prompt: Prompt = Field(default_factory=Prompt)
    native_memory: bool = False
    defaults: DomainSettings = Field(default_factory=DomainSettings)
    domains: dict[str, DomainSettings] = Field(default_factory=dict)
    exclude_dirs: list[Text] = Field(default_factory=list)
    digestion: Digestion = Field(default_factory=Digestion)
    dream: DreamSettings | None = None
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
        if self.dream:
            self.dream.explicit()
        return self

    @staticmethod
    def path(root: Path) -> Path:
        settings = root / SETTINGS
        if settings.is_symlink() or settings.parent.is_symlink():
            raise ValueError("Linked project settings")
        return settings if settings.exists() else root / CONFIG

    @classmethod
    def read(cls, root: Path) -> Self:
        return cls.model_validate(tomllib.loads(cls.path(root).read_text(encoding="utf-8")))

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

    def fresh_available(self, termdeck_port: int | None) -> dict[str, list[str]]:
        from .model_catalog import discover

        available: dict[str, list[str]] = {}
        for provider, names in self.models.items():
            if not shutil.which(provider):
                continue
            discovered = discover(provider, termdeck_port=termdeck_port)
            entries = discovered if discovered is not None else {name: self.efforts[provider] for name in names}
            for name, efforts in entries.items():
                eligible = [effort for effort in efforts if effort not in {"none", "minimal", "low"}]
                if eligible:
                    available[f"{provider}:{name}"] = eligible
        return available

    def fresh_allowed(self, model: str, agents: list[str] | None, available: dict[str, list[str]]) -> bool:
        if agents is None or model in agents:
            return True
        name = model.partition(":")[2]
        providers = {key.partition(":")[0] for key in available if key.partition(":")[2] == name}
        providers.update(provider for provider, names in self.models.items() if name in names)
        return name in agents and len(providers) == 1

    def select_fresh(self, choice: Choice, available: dict[str, list[str]]) -> Route:
        model, effort = choice.explicit()
        if model not in available:
            raise ValueError(f"Unavailable model {model!r}; specify an available exact provider:ID")
        if effort not in available[model]:
            raise ValueError(f"Unknown effort {effort!r} for {model}")
        if not self.fresh_allowed(model, choice.agents, available):
            raise ValueError(f"Model {model!r} is outside the folder's allowed agents")
        provider, name = model.split(":", 1)
        return Route(provider=provider, name=name, effort=effort)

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
