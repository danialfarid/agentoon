from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar


@dataclass(frozen=True)
class TokenRates:
    input: float
    cached: float
    output: float
    write: float | None = None

    def estimate(self, counts: dict[str, int]) -> float | None:
        fresh = counts["input_tokens"] - counts["cache_read_tokens"] - counts.get("cache_creation_tokens", 0)
        if fresh < 0:
            return None
        return (fresh * self.input + counts["cache_read_tokens"] * self.cached
                + counts.get("cache_creation_tokens", 0) * (self.write if self.write is not None else self.input * 1.25)
                + counts["output_tokens"] * self.output) / 1_000_000


class ModelPricing:
    standard: ClassVar[dict[str, TokenRates]] = {
        "gpt-6.3-astra": TokenRates(8, .4, 40),
        "gpt-6.2-astra": TokenRates(8, .4, 40),
        "gpt-6.2-sol": TokenRates(2, .1, 10),
        "gpt-6.1-sol": TokenRates(2, .1, 10),
        "gpt-6.1-terra": TokenRates(1, .05, 5),
        "gpt-6-astra": TokenRates(10, 1, 50),
        "gpt-6-sol": TokenRates(2, .2, 10),
        "gpt-6-luna": TokenRates(.1, .01, .5),
        "gpt-5.6-sol": TokenRates(5, .5, 30),
        "gpt-5.6-terra": TokenRates(2, .2, 12),
        "gpt-5.6-luna": TokenRates(.2, .02, 1.2),
        "gpt-5.5": TokenRates(5, .5, 30),
        "gpt-5.4": TokenRates(2.5, .25, 15),
        "gpt-5.4-mini": TokenRates(.75, .075, 4.5),
        "gpt-5.3-codex": TokenRates(1.75, .175, 14),
        "claude-fable-5-2": TokenRates(8, .2, 40),
        "claude-fable-5-1": TokenRates(10, .25, 50),
        "claude-fable-5": TokenRates(10, 1, 50),
        "claude-opus-5-5": TokenRates(4, .2, 20),
        "claude-sonnet-5-5": TokenRates(2, .1, 10),
        "claude-haiku-5-5": TokenRates(.1, .01, .5),
        "claude-opus-5": TokenRates(5, .5, 25),
        "claude-sonnet-5": TokenRates(2, .2, 10),
        "claude-opus-4-8": TokenRates(5, .5, 25),
        "claude-opus-4-7": TokenRates(5, .5, 25),
        "claude-opus-4-6": TokenRates(5, .5, 25),
        "claude-opus-4-5": TokenRates(5, .5, 25),
        "claude-opus-4-1": TokenRates(15, 1.5, 75),
        "claude-opus-4": TokenRates(15, 1.5, 75),
        "claude-sonnet-4-6": TokenRates(3, .3, 15),
        "claude-sonnet-4-5": TokenRates(3, .3, 15),
        "claude-sonnet-4": TokenRates(3, .3, 15),
        "claude-haiku-4-5": TokenRates(1, .1, 5),
    }
    long_context: ClassVar[dict[str, tuple[int, TokenRates]]] = {
        "gpt-6.3-astra": (272000, TokenRates(16, .8, 60)),
        "gpt-6.2-astra": (272000, TokenRates(16, .8, 60)),
        "gpt-6.2-sol": (272000, TokenRates(4, .2, 15)),
        "gpt-6.1-terra": (272000, TokenRates(2, .1, 7.5)),
        "gpt-6-luna": (272000, TokenRates(.2, .02, .75)),
        "claude-haiku-5-5": (100000, TokenRates(.5, .05, 2.5)),
    }

    @staticmethod
    def dollars(cell: str) -> float:
        match = re.fullmatch(r"\$(\d+(?:\.\d+)?)(?: / MTok(?:<sup>\d+</sup>)?)?", cell)
        if not match or not 0 < (rate := float(match[1])) < 10000:
            raise ValueError("Invalid published token rate")
        return rate

    @classmethod
    def update(cls, provider: str, markdown: str) -> int:
        short: dict[str, TokenRates] = {}
        long: dict[str, tuple[int, TokenRates]] = {}
        if provider == "codex":
            markdown = markdown.partition("### Standard pricing data")[2].partition("\n### ")[0]
        header = []
        for line in markdown.splitlines():
            if not line.startswith("|"):
                if provider == "claude" and short:
                    break
                header = []
                continue
            cells = [part.strip() for part in line.strip("|").split("|")]
            if cells[0] == "Model":
                header = cells
                continue
            if not header or len(header) != len(cells) or cells[0].startswith("-"):
                continue
            if provider == "codex":
                name = cells[0].split(" ")[0]
                if not re.fullmatch(r"(?:gpt-|o\d)[a-z0-9.\-]+", name):
                    continue
                if header == ["Model", "Input", "Output", "Cached input"]:
                    if "-" not in cells:
                        short[name] = TokenRates(cls.dollars(cells[1]), cls.dollars(cells[3]), cls.dollars(cells[2]))
                elif header == ["Model", *(f"{length} context {kind}" for length in ("Short", "Long")
                                            for kind in ("input", "output", "cached input", "30m write", "12h write"))]:
                    if cells[3] == "-":
                        continue
                    for offset in (1, 6):
                        price = TokenRates(cls.dollars(cells[offset]), cls.dollars(cells[offset + 2]),
                                           cls.dollars(cells[offset + 1]),
                                           None if cells[offset + 3] == "-" else cls.dollars(cells[offset + 3]))
                        if offset == 1:
                            short[name] = price
                        else:
                            long[name] = (272000, price)
            elif header == ["Model", "Base input tokens", "5m cache writes", "1h cache writes",
                            "Cache hits and refreshes", "Output tokens"]:
                match = re.fullmatch(r"Claude ([A-Za-z]+) (\d+(?:\.\d+)*)(?: \(for prompts (up to|over) ([\d,]+) tokens\))?", cells[0])
                if match:
                    name = f"claude-{match[1].lower()}-{match[2].replace('.', '-')}"
                    price = TokenRates(cls.dollars(cells[1]), cls.dollars(cells[4]), cls.dollars(cells[5]), cls.dollars(cells[2]))
                    if match[3] == "over":
                        long[name] = (int(match[4].replace(",", "")), price)
                    else:
                        short[name] = price
        if not short or (provider == "codex" and not long):
            raise ValueError("Standard model pricing table missing")
        cls.long_context = {**cls.long_context, **long}
        cls.standard = {**cls.standard, **short}
        return len(short)

    @classmethod
    def estimate(cls, model: str | None, counts: dict[str, int]) -> float | None:
        if not model or not {"input_tokens", "cache_read_tokens", "output_tokens"} <= counts.keys():
            return None
        name = re.sub(r"-(?:\d{8}|\d{4}-\d{2}-\d{2})$", "", model.lower().removesuffix("[1m]"))
        if name.startswith("claude-"):
            name = name.replace(".", "-")
            if "cache_creation_tokens" not in counts:
                return None
        rates = cls.standard.get(name)
        if rates is None:
            return None
        if name in cls.long_context:
            threshold, extended = cls.long_context[name]
            if counts["input_tokens"] > threshold:
                rates = extended
        return rates.estimate(counts)
