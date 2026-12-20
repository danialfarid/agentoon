from __future__ import annotations

import logging
import hashlib
import json
import os
import re
import stat
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, ClassVar

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from termdeck.config import TermdeckConfig

from agentoon.activity import Activity
from agentoon.config import ROOT_SPECIALISTS
from agentoon.context_meter import ContextMeter
from agentoon.desktop import core
from agentoon.desktop.pricing import ModelPricing
from agentoon.planner.board import BoardItem
from agentoon.planner_tasks import PlannerTasks
from agentoon.request_tree import RequestTree
from agentoon.storage import ProjectStore
from agentoon.status_log import StatusLog
from agentoon.task_description import DESCRIPTION, TICKET
from agentoon.workspace import GOAL, SESSION, Workspace

if TYPE_CHECKING:
    from termdeck.agents.codex import CodexCli
    from termdeck.server import TermdeckServer


@dataclass(frozen=True)
class Thread:
    provider: str
    id: str


@dataclass(frozen=True)
class Segment:
    path: Path
    limit: int | None
    device: int
    inode: int
    size: int
    mtime: int
    ctime: int

    @classmethod
    def inspect(cls, path: Path, limit: int | None) -> Segment:
        if path.suffix != ".jsonl" or path.is_symlink() or path.resolve() != path:
            raise ValueError("Expected a native JSONL source")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or (limit is not None and not 0 < limit <= info.st_size):
            raise ValueError("Invalid native transcript byte range")
        return cls(path, limit, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def rows(self, start: int = 0) -> Iterator[tuple[int, dict[str, object] | None]]:
        descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            end = self.size if self.limit is None else self.limit
            if (not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (self.device, self.inode)
                    or info.st_size < end):
                raise ValueError("Native source changed while opening")
            stream.seek(start)
            while (offset := stream.tell()) < end:
                raw = stream.readline(end - offset)
                if not raw or not raw.endswith(b"\n"):
                    yield offset, None
                    break
                try:
                    data = json.loads(raw)
                except (ValueError, RecursionError):
                    data = None
                yield offset, data if isinstance(data, dict) else None


@dataclass
class Sample:
    provider: str
    model: str | None
    counts: dict[str, int]
    summary: dict[str, object] | None = None


@dataclass
class Measurements:
    samples: dict[tuple[str | int, ...], Sample] = field(default_factory=dict)
    issues: set[str] = field(default_factory=set)


class Counts:
    input: ClassVar[str] = "input_tokens"
    output: ClassVar[str] = "output_tokens"
    total: ClassVar[str] = "total_tokens"
    read: ClassVar[str] = "cache_read_tokens"
    reasoning: ClassVar[str] = "reasoning_output_tokens"
    creation: ClassVar[str] = "cache_creation_tokens"
    codex_fields: ClassVar[dict[str, str]] = {
        input: input, output: output, total: total, read: "cached_input_tokens"
    }
    claude_fields: ClassVar[dict[str, str]] = {
        "fresh": input, output: output, read: "cache_read_input_tokens", creation: "cache_creation_input_tokens"
    }

    @staticmethod
    def mapping(value: object) -> dict[str, object]:
        return value if isinstance(value, dict) else {}

    @staticmethod
    def name(value: object) -> str | None:
        return value if isinstance(value, str) and value.strip() and value.isprintable() else None

    @classmethod
    def observed(cls, record: object, fields: dict[str, str]) -> dict[str, int]:
        source = cls.mapping(record)
        return {name: value for name, key in fields.items()
                if type(value := source.get(key)) is int and 0 <= value <= 2**53 - 1}

    @classmethod
    def validated(cls, counts: dict[str, int], issues: set[str]) -> dict[str, int]:
        counts = counts.copy()
        if cls.input in counts and cls.read in counts and counts[cls.read] > counts[cls.input]:
            counts.pop(cls.read)
            issues.add("invalid_cache_counts")
        if {cls.input, cls.output, cls.total} <= counts.keys() and counts[cls.input] + counts[cls.output] != counts[cls.total]:
            counts.pop(cls.total)
            issues.add("inconsistent_total")
        return counts

    @classmethod
    def summarize(cls, samples: list[Sample]) -> dict[str, object]:
        saved = [sample.summary for sample in samples if sample.summary]
        if saved:
            live = [sample for sample in samples if not sample.summary]
            return UsageReset.total(saved + ([cls.summarize(live)] if live else []))
        totals: dict[str, int | None] = {}
        coverage: dict[str, int] = {}
        for key in (cls.input, cls.output, cls.total, cls.read, cls.creation, cls.reasoning):
            observed = [sample.counts[key] for sample in samples if key in sample.counts]
            totals[key] = sum(observed) if observed else None
            coverage[key] = len(observed)
        eligible = [sample.counts for sample in samples if cls.input in sample.counts and cls.read in sample.counts]
        denominator = sum(item[cls.input] for item in eligible)
        numerator = sum(item[cls.read] for item in eligible)
        return {**totals, "events": len(samples), "observed_events": coverage, "cache_events": len(eligible),
                "cache_eligible_input_tokens": denominator if eligible else None,
                "cache_eligible_read_tokens": numerator if eligible else None,
                "cache_percent": numerator * 100 / denominator if denominator else None}


class CodexUsage:
    """Follow native same-thread byte pages; after a gap, require per-event proof for the remainder."""

    def __init__(self, agent: CodexCli, thread: Thread) -> None:
        self.agent: AgentCli = agent
        self.thread: Thread = thread
        self.result: Measurements = Measurements()
        self.previous: dict[str, int] | None = None
        self.model: str | None = None
        self.turn: str | None = None
        self.contexts: set[str | None] = set()
        self.baseline_model: str | None = None
        self.seen: set[tuple[tuple[str, int], ...]] = set()
        self.fresh: bool = False
        self.requires_last_usage: bool = False

    def gap(self, issue: str, baseline: dict[str, int] | None = None, *, retain_context: bool = False) -> None:
        self.result.issues.add(issue)
        self.fresh = False
        self.requires_last_usage = True
        self.previous = baseline
        self.baseline_model = None
        if not retain_context:
            self.model = self.turn = None
            self.contexts.clear()

    def parse(self, segments: tuple[Segment, ...]) -> Measurements:
        earlier: Segment | None = None
        for segment in segments:
            entries = segment.rows()
            _, header = next(entries, (0, None))
            meta = Counts.mapping(header.get("payload") if header else None)
            if not header or header.get("type") != "session_meta" or meta.get("id") != self.thread.id:
                self.gap("invalid_thread_header")
                earlier = None
                continue
            base = Counts.mapping(meta.get("history_base"))
            if earlier is not None:
                if not self.continues(earlier, base):
                    self.gap("unexplained_page_boundary")
                self.model = self.turn = None
                self.contexts.clear()
            elif base:
                self.gap("missing_base" if not meta.get("parent_thread_id") else "inherited_baseline")
            elif meta.get("parent_thread_id") or meta.get("forked_from_id"):
                self.gap("unverifiable_fork_boundary")
                return self.result
            else:
                self.fresh = not self.result.issues
            for offset, record in entries:
                if record is None:
                    self.gap("invalid_or_partial_record")
                else:
                    self.record(segment, offset, record)
            earlier = segment
        return self.result

    def continues(self, earlier: Segment, base: dict[str, object]) -> bool:
        match = self.agent.ROLLOUT_UUID_RE.search(earlier.path.name)
        return bool(match and (match.group(2) or match.group(1)) == base.get("thread_id")
                    and type(base.get("end_byte_offset")) is int and earlier.limit == base["end_byte_offset"])

    def record(self, segment: Segment, offset: int, record: dict[str, object]) -> None:
        payload = Counts.mapping(record.get("payload"))
        category = record.get("type")
        event = payload.get("type")
        turn = Counts.name(payload.get("turn_id"))
        if category == "turn_context":
            self.turn, self.model = turn, Counts.name(payload.get("model"))
            self.contexts.add(self.model)
        elif category == "event_msg" and event in ("task_started", "turn_started", "task_complete", "turn_completed"):
            if turn is None or turn != self.turn or event in ("task_complete", "turn_completed"):
                self.model = None
            self.turn = turn
        elif category == "event_msg" and event == "token_count":
            if payload.get("info") is None:
                return
            self.token_count(segment, offset, Counts.mapping(payload.get("info")), turn)

    def token_count(self, segment: Segment, offset: int, info: dict[str, object], turn: str | None) -> None:
        fields = Counts.codex_fields
        current = Counts.observed(info.get("total_token_usage"), fields)
        last = Counts.observed(info.get("last_token_usage"), fields)
        if not current:
            self.gap("missing_cumulative_counts")
            return
        model = self.model if turn is None or turn == self.turn else None
        fingerprint = tuple(sorted(current.items()))
        previous = self.previous
        if fingerprint in self.seen:
            shared = current.keys() & previous.keys() if previous is not None else current.keys()
            if previous is None or all(current[key] >= previous[key] for key in shared):
                self.previous = current
            else:
                self.gap("out_of_order_cumulative_snapshot", previous)
            self.fresh = False
            return
        self.seen.add(fingerprint)
        self.previous = current
        verified: dict[str, int] = {}
        if previous is None:
            if self.fresh and {Counts.input, Counts.output} <= current.keys() and all(
                current[key] == last.get(key) for key in (Counts.input, Counts.output)
            ):
                verified = {key: value for key, value in current.items() if value == last.get(key)}
            else:
                self.gap("unproven_initial_absolute", current)
        else:
            shared = current.keys() & previous.keys()
            delta = {key: current[key] - previous[key] for key in shared}
            if not shared or any(value < 0 for value in delta.values()):
                self.gap("cumulative_reset_or_gap", current,
                         retain_context=model is not None and self.contexts == {model})
                return
            if current.keys() != previous.keys():
                self.result.issues.add("missing_cumulative_components")
                self.requires_last_usage = True
            if any(delta.values()):
                verified = delta
                if self.requires_last_usage:
                    verified = {key: value for key, value in delta.items() if last.get(key) == value}
                    if len(verified) != len(delta):
                        self.result.issues.add("unproven_cumulative_delta")
                    if not any(verified.values()):
                        verified = {}
        self.fresh = False
        if verified:
            model_fields = {Counts.input, Counts.output}
            last_matches = model_fields <= verified.keys() and all(
                verified[key] == last.get(key) for key in model_fields)
            if last_matches:
                usage = Counts.mapping(info["last_token_usage"])
                write = usage.get("cache_write_input_tokens")
                if type(write) is int and write > 0:
                    verified[Counts.creation] = write
                reasoning = usage.get(Counts.reasoning)
                if type(reasoning) is int and 0 <= reasoning <= verified[Counts.output]:
                    verified[Counts.reasoning] = reasoning
            ambiguous = self.contexts - {model}
            changed_tally = any(key in last and last[key] != verified[key]
                                for key in model_fields & verified.keys())
            if (ambiguous and not last_matches) or (changed_tally and self.baseline_model != model):
                model = None
            verified = Counts.validated(verified, self.result.issues)
            identity = ("codex", segment.device, segment.inode, offset)
            self.result.samples[identity] = Sample("codex", model, verified)
            self.baseline_model = model
            self.contexts.clear()


class ClaudeUsage:
    """Claude records may repeat a message across streaming blocks, resumes and copied fork rows."""

    @classmethod
    def parse(cls, thread: Thread, segments: tuple[Segment, ...], start: int = 0,
              prior: Measurements | None = None) -> Measurements:
        result = prior or Measurements()
        for segment in segments:
            for _, record in segment.rows(start):
                if record is None:
                    result.issues.add("invalid_or_partial_record")
                    continue
                if record.get("type") != "assistant" or record.get("isSidechain") is True:
                    continue
                source = record.get("sessionId")
                if source != thread.id:
                    if not isinstance(source, str) or not source:
                        result.issues.add("missing_message_session")
                    continue
                message = Counts.mapping(record.get("message"))
                if record.get("isApiErrorMessage") is True or message.get("model") == "<synthetic>":
                    continue
                identity = Counts.name(message.get("id"))
                if not identity:
                    result.issues.add("missing_message_id")
                    continue
                key = ("claude", identity)
                sample = Sample("claude", Counts.name(message.get("model")),
                                Counts.observed(message.get("usage"), Counts.claude_fields))
                result.samples[key] = cls.combine(result.samples.get(key), sample, result.issues)
        return result

    @classmethod
    def combine(cls, previous: Sample | None, current: Sample, issues: set[str]) -> Sample:
        if previous is None:
            return Sample(current.provider, current.model, current.counts.copy())
        values = previous.counts.copy()
        for key, value in current.counts.items():
            if key not in values:
                values[key] = value
            elif key == Counts.output:
                values[key] = max(values[key], value)
            elif values[key] != value:
                values[key] = -1
                issues.add("conflicting_message_snapshots")
        model = previous.model or current.model
        if previous.model and current.model and previous.model != current.model:
            model = ""
            issues.add("conflicting_message_models")
        return Sample(current.provider, model if previous.model != "" else "", values)

    @classmethod
    def finish(cls, sample: Sample) -> Sample:
        counts = {key: value for key, value in sample.counts.items() if value >= 0}
        components = {"fresh", Counts.read, Counts.creation}
        if components <= counts.keys():
            counts[Counts.input] = sum(counts[key] for key in components)
            if Counts.output in counts:
                counts[Counts.total] = counts[Counts.input] + counts[Counts.output]
        counts.pop("fresh", None)
        return Sample(sample.provider, sample.model or None, counts)


class NativeUsage:
    cache_threads: ClassVar[int] = 512
    cache_samples: ClassVar[int] = 40000
    source_limit: ClassVar[int] = 1024

    def __init__(self) -> None:
        self.cache: OrderedDict[Thread, tuple[tuple[Segment, ...], Measurements]] = OrderedDict()
        self.lock: Lock = Lock()
        self.sample_count: int = 0
        self.checkpoints: Path | None = None
        self.sources: OrderedDict[Path, tuple[Segment, bool]] = OrderedDict()

    @staticmethod
    def stamp(segments: tuple[Segment, ...]) -> list[list[int]]:
        return [[s.device, s.inode, s.limit or 0, s.size, s.mtime, s.ctime] for s in segments]

    def checkpoint_path(self, thread: Thread) -> Path | None:
        if self.checkpoints is None:
            return None
        digest = hashlib.sha256(f"{thread.provider}/{thread.id}".encode()).hexdigest()
        return ProjectStore.checked(self.checkpoints / (digest + ".json"))

    def save_checkpoint(self, thread: Thread, segments: tuple[Segment, ...], result: Measurements,
                        parser: CodexUsage | None) -> None:
        path = self.checkpoint_path(thread)
        if not path or "invalid_or_partial_record" in result.issues:
            return
        data = {"segments": self.stamp(segments), "issues": sorted(result.issues),
                "events": [[key, row.model, row.counts] for key, row in result.samples.items()]}
        if parser:
            data["state"] = {"previous": parser.previous, "model": parser.model, "turn": parser.turn,
                             "contexts": list(parser.contexts), "baseline": parser.baseline_model,
                             "seen": list(parser.seen), "fresh": parser.fresh, "requires": parser.requires_last_usage}
        path.parent.mkdir(mode=0o700, exist_ok=True)
        ProjectStore.write(path, json.dumps(data, separators=(",", ":")))

    def restore(self, thread: Thread, segments: tuple[Segment, ...], parser: CodexUsage | None) -> tuple[int, Measurements] | None:
        path = self.checkpoint_path(thread)
        if not path or not path.exists():
            return None
        try:
            data = json.loads(path.read_bytes())
            old, new = data["segments"], self.stamp(segments)
            if old != new and (old[:-1] != new[:-1] or old[-1][:3] != new[-1][:3] or old[-1][2]
                               or new[-1][3] <= old[-1][3] or new[-1][5] < old[-1][5]):
                return None
            result = Measurements({tuple(key): Sample(thread.provider, model, values)
                                   for key, model, values in data["events"]}, set(data["issues"]))
            if parser:
                state = data["state"]
                parser.seen = {tuple(map(tuple, row)) for row in state["seen"]}
                parser.contexts = set(state["contexts"])
                parser.model, parser.turn = state["model"], state["turn"]
                parser.previous, parser.baseline_model = state["previous"], state["baseline"]
                parser.fresh, parser.requires_last_usage = state["fresh"], state["requires"]
                parser.result = result
            return old[-1][3], result
        except (ValueError, KeyError, TypeError, IndexError):
            logging.getLogger(__name__).warning("Rebuilding invalid usage checkpoint %s", path)
            return None

    def measure(self, thread: Thread, directories: set[Path]) -> Measurements:
        from termdeck.agents import agent_cli
        from termdeck.agents.codex import CodexCli

        agent = agent_cli(thread.provider)
        try:
            paths = {path for cwd in directories if (path := agent.transcript_path(cwd, thread.id)) is not None}
            if len(paths) != 1:
                return Measurements(issues={"missing_native_transcript" if not paths else "ambiguous_native_source"})
            path = paths.pop()
            Segment.inspect(path, None)
            try:
                ranges = agent.transcript_segments(path)
            except AttributeError:
                # Native page lookup expects an object payload in the rollout's first record.
                return Measurements(issues={"invalid_native_header"})
            if not ranges or any(agent.session_id_from_path(source) != thread.id for source, _ in ranges):
                return Measurements(issues={"invalid_native_source"})
            segments = tuple(Segment.inspect(source, limit) for source, limit in ranges)
            with self.lock:
                cached = self.cache.get(thread)
                if cached and cached[0] == segments:
                    self.cache.move_to_end(thread)
                    return cached[1]
            parser = CodexUsage(agent, thread) if isinstance(agent, CodexCli) else None
            resumed = self.restore(thread, segments, parser)
            if resumed:
                offset, result = resumed
                if parser:
                    for position, record in segments[-1].rows(offset):
                        if record is None:
                            parser.gap("invalid_or_partial_record")
                        else:
                            parser.record(segments[-1], position, record)
                else:
                    ClaudeUsage.parse(thread, segments[-1:], offset, result)
            else:
                result = parser.parse(segments) if parser else ClaudeUsage.parse(thread, segments)
            if self.replaced_source(segments):
                result.issues.add("source_replaced_or_truncated")
            if len(result.samples) <= self.cache_samples:
                if not resumed or offset != segments[-1].size:
                    try:
                        self.save_checkpoint(thread, segments, result, parser)
                    except OSError:
                        logging.getLogger(__name__).exception("Could not save usage checkpoint")
                self.remember(thread, segments, result)
            return result
        except (OSError, ValueError, RecursionError):
            return Measurements(issues={"unreadable_native_source"})

    def replaced_source(self, segments: tuple[Segment, ...]) -> bool:
        broken = False
        with self.lock:
            for segment in segments:
                prior, interrupted = self.sources.get(segment.path, (segment, False))
                if segment.ctime >= prior.ctime:
                    interrupted |= ((segment.device, segment.inode) != (prior.device, prior.inode)
                                    or segment.size < prior.size)
                    self.sources[segment.path] = (segment, interrupted)
                    self.sources.move_to_end(segment.path)
                broken |= interrupted
            while len(self.sources) > self.source_limit:
                self.sources.popitem(last=False)
        return broken

    def remember(self, thread: Thread, segments: tuple[Segment, ...], result: Measurements) -> None:
        with self.lock:
            previous = self.cache.pop(thread, None)
            if previous:
                self.sample_count -= len(previous[1].samples)
            self.cache[thread] = segments, result
            self.sample_count += len(result.samples)
            while len(self.cache) > self.cache_threads or self.sample_count > self.cache_samples:
                _, (_, removed) = self.cache.popitem(last=False)
                self.sample_count -= len(removed.samples)


class Bindings:
    providers: ClassVar[frozenset[str]] = frozenset({"claude", "codex"})
    worker_files: ClassVar[tuple[str, ...]] = (".termdeck.json", ".plan.json.agent.json",
                                              ".follow-up.json.agent.json", ".final.agent.json")
    id_pattern: ClassVar[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_-]{1,200}")

    def __init__(self, project: Workspace) -> None:
        self.project: Workspace = project
        self.sources: dict[Thread, set[Path]] = defaultdict(set)
        self.issues: set[str] = set()

    @classmethod
    def identity(cls, value: object) -> str | None:
        return value if isinstance(value, str) and cls.id_pattern.fullmatch(value) else None

    @classmethod
    def thread(cls, provider: object, identity: object) -> Thread | None:
        if isinstance(provider, str) and provider in cls.providers and (name := cls.identity(identity)):
            return Thread(provider, name)
        return None

    def receipt(self, path: Path) -> dict[str, object] | None:
        try:
            if path.is_symlink():
                raise ValueError("Linked task receipt")
            self.project.checked(path.relative_to(self.project.root))
            if not path.exists():
                return None
            if not path.is_file():
                raise ValueError("Not a receipt")
            data = self.project.read(path)
            record = json.loads(data)
            if isinstance(record, dict):
                return record
        except (OSError, ValueError, RecursionError):
            pass
        self.issues.add("invalid_or_linked_receipt")
        return None

    def directories(self, folder: Path) -> Iterator[Path]:
        yield folder
        turns = folder / ".turns"
        try:
            if turns.is_symlink():
                raise ValueError("Linked turn directory")
            self.project.checked(turns.relative_to(self.project.root))
            if turns.is_dir():
                for child in turns.iterdir():
                    if child.is_symlink():
                        self.issues.add("invalid_or_linked_receipt")
                    elif child.is_dir():
                        yield child
        except (OSError, ValueError):
            self.issues.add("invalid_or_linked_receipt")

    def desktop_coordinator(self, task: str, folder: Path, project: str,
                            terminals: dict[str, dict[str, object]]) -> None:
        if find_spec("agentoon.desktop.sessions") is None:
            return
        from agentoon.desktop.sessions import Bindings as SessionBindings, Ticket

        ticket = Ticket(self.project, project, task, folder, "task", True, True, (self.project.root,))
        try:
            path = SessionBindings.path(ticket)
            if path.is_symlink() or path.parent.is_symlink() or path.resolve() != path:
                raise ValueError("Linked desktop receipt")
            binding = SessionBindings.read(ticket)
        except (HTTPException, OSError, ValueError):
            self.issues.add("invalid_desktop_binding")
            return
        if binding is None:
            return
        for generation in (binding.current, *binding.retired):
            thread = Thread(generation.route.provider, generation.agent_session_id)
            sid = generation.session_id
            native = terminals.get(sid)
            if native is not None and (native.get("created_at_est") != generation.created_at_est
                                       or self.native_binding(native, {self.project.root}) != (thread, self.project.root)):
                self.issues.add("mismatched_desktop_binding")
                continue
            self.sources[thread].add(self.project.root)

    def coordinator(self, record: dict[str, object], terminals: dict[str, dict[str, object]]) -> None:
        self.terminal(record, terminals, {self.project.root})

    def collect(self, folder: Path, item: BoardItem, project: str, terminals: dict[str, dict[str, object]]) -> None:
        managed = TaskUsage.managed(item)
        if not managed or self.project.is_request(folder):
            self.desktop_coordinator(item.id, folder, project, terminals)
        if (record := self.receipt(folder / ".coordinator.json")) is not None:
            self.coordinator(record, terminals)
        allowed = {self.project.root}
        if managed and (owner := self.directory(item.extra.get("owner_root"))) is not None:
            allowed.add(owner)
        pending: list[dict[str, object]] = []
        saved: dict[str, set[Thread]] = defaultdict(set)
        bound = bool(self.sources)
        for directory in self.directories(folder):
            for name in self.worker_files:
                if (receipt := self.receipt(directory / name)) is None:
                    continue
                if name == ".termdeck.json":
                    pending.append(receipt)
                    continue
                route = Counts.mapping(receipt.get("route"))
                thread = self.thread(route.get("provider"), receipt.get("agent_session_id"))
                terminal = self.identity(receipt.get("session_id"))
                if thread is None:
                    self.issues.add("invalid_provider_binding")
                    continue
                self.saved(thread, terminal, terminals, allowed)
                if terminal is not None:
                    saved[terminal].add(thread)
                bound = True
        for record in pending:
            terminal = self.identity(record.get("session_id"))
            provider = Counts.mapping(record.get("route")).get("provider")
            if terminal and any(provider is None or provider == thread.provider for thread in saved[terminal]):
                continue
            bound = self.terminal(record, terminals, allowed) or bound
        if (domain := self.receipt(folder / SESSION)) is not None:
            route = Counts.mapping(domain.get("route"))
            thread = self.thread(route.get("provider"), domain.get("session_id"))
            if thread is not None and domain.get("backend") in ("direct", "termdeck"):
                if thread not in self.sources:
                    self.saved(thread, None, terminals, allowed)
                bound = True
            else:
                self.issues.add("invalid_provider_binding")
        if not bound and (TaskUsage.managed(item) or (folder / ".run.json").exists()):
            self.issues.add("unbound_managed_run")

    def terminal(self, record: dict[str, object], terminals: dict[str, dict[str, object]], allowed: set[Path]) -> bool:
        terminal = self.identity(record.get("session_id"))
        if terminal is None:
            self.issues.add("invalid_terminal_binding")
            return False
        native = self.native_binding(terminals.get(terminal, {}), allowed)
        expected = Counts.mapping(record.get("route")).get("provider")
        if native is None or (expected is not None and expected != native[0].provider):
            self.issues.add("unavailable_terminal_binding")
            return False
        thread, cwd = native
        self.sources[thread].add(cwd)
        return True

    @staticmethod
    def directory(value: object) -> Path | None:
        if isinstance(value, str) and value and "\0" not in value:
            path = Path(value)
            if path.is_absolute() and path.resolve() == path:
                return path
        return None

    @classmethod
    def native_binding(cls, record: dict[str, object], allowed: set[Path]) -> tuple[Thread, Path] | None:
        if record.get("fork_parent_agent_session_id") or record.get("imported_transcript_id"):
            return None
        thread = cls.thread(record.get("agent_kind"), record.get("agent_session_id"))
        cwd = cls.directory(record.get("cwd"))
        return (thread, cwd) if thread is not None and cwd is not None and cwd in allowed else None

    def saved(self, thread: Thread, terminal: str | None, terminals: dict[str, dict[str, object]],
              allowed: set[Path]) -> None:
        record = terminals.get(terminal, {}) if terminal else {}
        if self.thread(record.get("agent_kind"), record.get("agent_session_id")) == thread:
            native = self.native_binding(record, allowed)
            if native is None:
                self.issues.add("invalid_saved_native_binding")
                return
            self.sources[thread].add(native[1])
        else:
            # Agentoon launches workers in the project root, including workers assigned to a sibling.
            self.sources[thread].add(self.project.root)


class InventoryWorkspace(Workspace):
    """Task inventory does not interpret legacy terminal bindings; the binding scanner owns them."""

    def read(self, path: Path) -> str:
        if path.name == ".coordinator.json" and self.task_base(path.parent) is not None:
            return '{"session_id": null}'
        return super().read(path)


class UsageReset:
    """A task's usage baseline: the per-model counts at the moment the user reset it."""

    summed: ClassVar[tuple[str, ...]] = (Counts.input, Counts.output, Counts.total, Counts.read, Counts.creation, Counts.reasoning,
                                         "events", "cache_events", "cache_eligible_input_tokens",
                                         "cache_eligible_read_tokens")

    @staticmethod
    def path(project: Workspace, name: str) -> Path:
        digest = hashlib.sha256(json.dumps([str(project.root), name]).encode()).hexdigest()
        return TermdeckConfig.DATA_DIR / "agentoon-usage-resets" / f"{digest}.json"

    @classmethod
    def read(cls, project: Workspace, name: str) -> dict[str, object] | None:
        try:
            saved = json.loads(cls.path(project, name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise HTTPException(409, "The task's usage reset record is unreadable") from None
        return saved if isinstance(saved, dict) and isinstance(saved.get("scopes"), dict) else None

    @classmethod
    def write(cls, project: Workspace, name: str, scopes: dict[str, object]) -> None:
        from datetime import datetime, timezone

        path = cls.path(project, name)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"root": str(project.root), "task": name,
                                         "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                         "scopes": scopes}), encoding="utf-8")
        temporary.replace(path)

    @classmethod
    def minus(cls, row: dict[str, object], before: dict[str, object]) -> dict[str, object]:
        result = dict(row)
        for key in cls.summed:
            if isinstance(row.get(key), int):
                result[key] = max(0, row[key] - (before.get(key) if isinstance(before.get(key), int) else 0))
        observed, prior = row.get("observed_events") or {}, before.get("observed_events") or {}
        result["observed_events"] = {key: max(0, value - int(prior.get(key) or 0)) for key, value in observed.items()}
        if "cost_usd" in row:
            # A baseline saved before costs were recorded cannot tell what was spent since: unknown, not all of it.
            spent, earlier = row.get("cost_usd"), before.get("cost_usd")
            result["cost_usd"] = (max(0.0, spent - earlier) if isinstance(spent, (int, float)) and
                                  isinstance(earlier, (int, float)) else None)
        return cls.percent(result)

    @staticmethod
    def percent(row: dict[str, object]) -> dict[str, object]:
        if not row.get("cache_events"):
            row["cache_eligible_input_tokens"] = row["cache_eligible_read_tokens"] = None
        denominator, numerator = row.get("cache_eligible_input_tokens"), row.get("cache_eligible_read_tokens")
        row["cache_percent"] = numerator * 100 / denominator if denominator and numerator is not None else None
        return row

    @classmethod
    def total(cls, models: list[dict[str, object]]) -> dict[str, object]:
        totals: dict[str, object] = {}
        for key in cls.summed:
            values = [row[key] for row in models if isinstance(row.get(key), int)]
            totals[key] = sum(values) if values else (None if key.startswith("cache_") or key == Counts.reasoning else 0)
        observed: Counter[str] = Counter()
        for row in models:
            observed.update(row.get("observed_events") or {})
        totals["observed_events"] = dict(observed)
        return cls.percent(totals)

    @classmethod
    def since(cls, usage: dict[str, object], saved: dict[str, object], descendants: bool) -> dict[str, object]:
        baseline = saved["scopes"].get(str(descendants).lower()) or []
        roles = []
        context = usage.get("context", {})
        if isinstance(baseline, dict):
            previous = {row["role"]: row for row in baseline["roles"]}
            for row in usage["roles"]:
                delta = cls.minus(row, previous[row["role"]]) if row["role"] in previous else row
                if delta["events"]:
                    roles.append(delta)
            context = dict(Counter(context) - Counter(baseline["context"]))
            baseline = baseline["models"]
        before = {(row.get("provider"), row.get("model")): row for row in baseline if isinstance(row, dict)}
        models = []
        for row in usage["models"]:
            prior = before.get((row["provider"], row["model"]))
            current = cls.minus(row, prior) if prior else row
            if current.get("events"):
                models.append(current)
        return {**usage, "models": models, "totals": cls.total(models), "reset_at": saved.get("at"),
                "roles": roles, "context": context}


class UsageLedger:
    @staticmethod
    def read(directory: Path) -> dict[str, object]:
        path = ProjectStore.checked(directory / "usage.json")
        return json.loads(path.read_bytes()) if path.is_file() else {}

    @staticmethod
    def restore(thread: Thread, entry: dict[str, object]) -> Measurements:
        result = Measurements(issues=set(entry["issues"]))
        for index, model in enumerate(entry["models"]):
            counts = {key: model[key] for key in model["observed_events"] if type(model[key]) is int}
            result.samples[("summary", thread.provider, thread.id, index)] = Sample(
                thread.provider, model["model"], counts, model)
        return result

    @staticmethod
    def summary(thread: Thread, measured: Measurements) -> dict[str, object]:
        groups: dict[str | None, list[Sample]] = defaultdict(list)
        for raw in measured.samples.values():
            sample = ClaudeUsage.finish(raw) if raw.provider == "claude" else raw
            groups[sample.model].append(sample)
        models = []
        for model, samples in groups.items():
            estimates = [ModelPricing.estimate(model, sample.counts) for sample in samples]
            models.append({"model": model, **Counts.summarize(samples),
                           "cost_usd": None if None in estimates else sum(estimates)})
        return {"provider": thread.provider, "id": thread.id, "issues": sorted(measured.issues), "models": models}

    @classmethod
    def update(cls, directory: Path, updates: dict[str, dict[str, object]]) -> None:
        with ProjectStore.lock(directory):
            ledger = cls.read(directory)
            changed = False
            for name, entries in updates.items():
                for key, entry in entries.items():
                    target = ledger.setdefault(name, {})
                    if target.get(key) != entry:
                        target[key] = entry
                        changed = True
            if changed:
                ProjectStore.write(directory / "usage.json", json.dumps(ledger, sort_keys=True, indent=2) + "\n")


class TaskUsage:
    managed_roles: ClassVar[frozenset[str]] = frozenset({"domain", "code", "reader", *ROOT_SPECIALISTS})

    def __init__(self, server: TermdeckServer) -> None:
        self.server: TermdeckServer = server
        self.native: NativeUsage = NativeUsage()

    @classmethod
    def managed(cls, item: BoardItem) -> bool:
        return item.extra["kind"] in cls.managed_roles

    @classmethod
    def scope(cls, items: list[BoardItem], task: str, descendants: bool) -> list[BoardItem]:
        by_id = {item.id: item for item in items}
        if task not in by_id:
            raise HTTPException(404, "Task not found")
        children: dict[str, list[BoardItem]] = defaultdict(list)
        for item in items:
            if item.parent_id is not None:
                children[item.parent_id].append(item)
        relevant: dict[str, BoardItem] = {}
        pending = [by_id[task]]
        while pending:
            item = pending.pop()
            if item.id not in relevant:
                relevant[item.id] = item
                pending.extend(child for child in reversed(children[item.id]) if descendants or cls.managed(child))
        return list(relevant.values())

    def terminals(self, project: str) -> dict[str, dict[str, object]]:
        manager = self.server.manager
        try:
            closed = manager.list_closed_sessions(project, "root")
        except (OSError, ValueError, KeyError, TypeError):
            closed = []
        rows: dict[str, dict[str, object]] = {}
        for record in closed:
            if (record.get("project") == project and (record.get("worktree_id") or "root") == "root"
                    and (identity := Bindings.identity(record.get("session_id")))):
                rows[identity] = dict(record)
        for session in manager._sessions.copy().values():
            record = session.record
            if record.project == project and record.worktree_id == "root":
                rows[record.session_id] = dict(record.to_dict())
        return rows

    def rollup(self, project: Workspace, slug: str, scope: list[BoardItem], *, row_only: bool = False) -> dict[str, object]:
        terminals = self.terminals(slug)
        bindings = Bindings(project)
        roles: dict[Thread, str] = {}
        sample_roles: dict[tuple[str | int, ...], str] = {}
        persisted: dict[Thread, dict[str, object]] = {}
        ledgers: dict[Path, dict[str, object]] = {}
        if project.store:
            self.native.checkpoints = TermdeckConfig.DATA_DIR / "agentoon-usage-cache"
        context: Counter[str] = Counter()
        for item in scope:
            local = Bindings(project)
            local.collect(self.task(project, item.id), item, slug, terminals)
            kind = item.extra["kind"]
            if kind == "task":
                role = "domain" if item.parent_id or item.extra.get("owner") not in {None, "."} else "coordinator"
            else:
                role = {**ROOT_SPECIALISTS, "code": "coder"}.get(kind, kind)
            if project.store and (directory := project.store.paths.get(item.id)):
                if directory not in ledgers:
                    ledgers[directory] = UsageLedger.read(directory)
                entries = ledgers[directory].get(item.id, {})
                if entries:
                    local.issues.discard("unbound_managed_run")
                for entry in entries.values():
                    thread = Thread(entry["provider"], entry["id"])
                    persisted[thread] = entry
                    local.sources.setdefault(thread, set())
            bindings.issues.update(local.issues)
            for thread, directories in local.sources.items():
                bindings.sources[thread].update(directories)
                roles[thread] = role if roles.get(thread, role) == role else "shared"
            try:
                context.update(ContextMeter(project.root, item.id).counts())
            except (OSError, ValueError):
                bindings.issues.add("invalid_context")
        issues = bindings.issues.copy()
        samples: dict[tuple[str | int, ...], Sample] = {}
        threads_with_usage = 0
        for thread, directories in bindings.sources.items():
            measured = self.native.measure(thread, directories) if directories else Measurements()
            if not measured.samples and thread in persisted:
                measured = UsageLedger.restore(thread, persisted[thread])
            issues.update(measured.issues)
            if any(sample.counts for sample in measured.samples.values()):
                threads_with_usage += 1
            else:
                issues.add("no_supported_usage_records")
            for key, sample in measured.samples.items():
                role = roles[thread]
                sample_roles[key] = role if sample_roles.get(key, role) == role else "shared"
                samples[key] = (ClaudeUsage.combine(samples.get(key), sample, issues)
                                if thread.provider == "claude" and not sample.summary else sample)
        groups: dict[tuple[str, str | None], list[Sample]] = defaultdict(list)
        by_role: dict[str, list[Sample]] = defaultdict(list)
        for key, raw in samples.items():
            sample = ClaudeUsage.finish(raw) if raw.provider == "claude" and not raw.summary else raw
            if sample.model is None:
                issues.add("unknown_model")
            expected = {Counts.input, Counts.output, Counts.total, Counts.read}
            if sample.provider == "claude":
                expected.add(Counts.creation)
            if expected - sample.counts.keys():
                issues.add("missing_usage_components")
            if sample.counts:
                groups[(sample.provider, sample.model)].append(sample)
                by_role[sample_roles[key]].append(sample)
        results = [sample for group in groups.values() for sample in group]
        coverage = ("partial" if issues else "complete") if results else (
            "unavailable" if issues or bindings.sources else "empty")
        def cost(model: str | None, group: list[Sample]) -> float | None:
            estimates = [sample.summary["cost_usd"] if sample.summary else ModelPricing.estimate(model, sample.counts)
                         for sample in group]
            return None if None in estimates else sum(value for value in estimates if value is not None)

        if row_only:
            models = []
            for (provider, model), group in groups.items():
                models.append({"provider": provider, "model": model, "cost_usd": cost(model, group), **self.row_counts(group)})
            complete = coverage == "complete" and all(row["cost_usd"] is not None for row in models)
            total = sum(row["cost_usd"] for row in models) if complete else None
            return {"id": scope[0].id, "coverage": coverage, "cost_usd": total, "models": models,
                    **self.row_counts(results)}
        return {"coverage": coverage, "issues": sorted(issues), "threads": len(bindings.sources),
                "threads_with_usage": threads_with_usage, "tasks": len(scope),
                "totals": Counts.summarize(results), "context": dict(context),
                "roles": [{"role": role, **Counts.summarize(group)} for role, group in sorted(by_role.items())],
                "models": [{"provider": provider, "model": model, "cost_usd": cost(model, group), **Counts.summarize(group)}
                           for (provider, model), group in sorted(groups.items(),
                                                                  key=lambda pair: (pair[0][0], pair[0][1] or ""))]}

    @staticmethod
    def task(project: Workspace, name: str) -> Path:
        try:
            folder = project.task(name)
            if project.task_name(folder) != name:
                raise ValueError("Noncanonical task")
            if project.record(folder):
                return folder
            sources = [project.checked((folder / key).relative_to(project.root)) for key in (GOAL, project.ticket_file(folder).name, DESCRIPTION)]
        except ValueError:
            raise HTTPException(422, "Use an exact canonical task ID") from None
        if not any(source.is_file() for source in sources):
            raise HTTPException(404, "Task not found")
        return folder

    @staticmethod
    def param(request: Request, key: str, default: str | None = None) -> str:
        values = request.query_params.getlist(key)
        if not values and default is not None:
            return default
        if len(values) != 1 or not values[0]:
            raise HTTPException(400, f"Supply one {key} parameter")
        return values[0]

    @staticmethod
    def respond(payload: dict[str, object]) -> JSONResponse:
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @staticmethod
    def inventory(project: Workspace) -> list[BoardItem]:
        try:
            return PlannerTasks(InventoryWorkspace(project.root, termdeck_port=project.termdeck_port)).items()
        except (FileNotFoundError, PermissionError, ValueError, KeyError):
            raise HTTPException(409, "Could not read the selected project's task inventory") from None

    def status(self, request: Request) -> JSONResponse:
        slug, name = self.param(request, "project"), self.param(request, "task")
        project = core.workspace(self.server, slug)
        folder = self.task(project, name)
        try:
            entries = Activity(project.runtime(folder)).history(StatusLog(project, name))
        except (OSError, ValueError):
            raise HTTPException(409, "Could not read the project status log") from None
        return self.respond({"project": slug, "task": name, "entries": entries})

    @staticmethod
    def row_counts(samples: list[Sample]) -> dict[str, int]:
        incoming = sum(sample.counts.get(Counts.input, 0) for sample in samples)
        outgoing = sum(sample.counts.get(Counts.output, 0) for sample in samples)
        return {"input_tokens": incoming, "cached_input_tokens": sum(sample.counts.get(Counts.read, 0) for sample in samples),
                "output_tokens": outgoing, "total_tokens": incoming + outgoing}

    @staticmethod
    def usage_row(project: Workspace, folder: Path, parent: str | None = None) -> BoardItem:
        kind, packages = project.task_ownership(folder)
        owner = project.task_owner(folder)
        extra = {"kind": kind, "owner": str(owner.relative_to(project.root))}
        if kind in TaskUsage.managed_roles:
            try:
                extra["owner_root"] = str(project.source_root(packages[0]) if packages else owner)
            except (OSError, ValueError):
                extra["owner_root"] = str(project.root)
        return BoardItem(id=project.task_name(folder), title=folder.name, status="in_progress",
                         parent_id=parent, extra=extra)

    @classmethod
    def usage_scope(cls, project: Workspace, name: str, descendants: bool) -> list[BoardItem]:
        start = cls.task(project, name)
        try:
            tree = RequestTree(project)
            if start not in tree.requests.values():
                raise HTTPException(404, "Task not found")
            parent = project.requester(start)
            rows = [cls.usage_row(project, start, project.task_name(parent) if parent else None)]
            seen = {start}
            pending = [start]
            while pending:
                folder = pending.pop()
                for child in tree.children.get(folder, []):
                    if child in seen:
                        raise ValueError("Circular request relationship")
                    seen.add(child)
                    row = cls.usage_row(project, child, project.task_name(folder))
                    if descendants or cls.managed(row):
                        rows.append(row)
                        pending.append(child)
            return rows
        except (FileNotFoundError, PermissionError, ValueError, KeyError):
            raise HTTPException(409, "Could not read the selected project's request tree") from None

    def request_usage(self, request: Request) -> JSONResponse:
        slug, name = self.param(request, "project"), self.param(request, "id")
        project = core.workspace(self.server, slug)
        row = self.usage_row(project, self.task(project, name))
        return self.respond(self.rollup(project, slug, [row], row_only=True))

    def usage(self, request: Request) -> JSONResponse:
        slug, name = self.param(request, "project"), self.param(request, "task")
        raw = self.param(request, "descendants", "false")
        if raw not in ("true", "false", "1", "0"):
            raise HTTPException(422, "descendants must be true or false")
        descendants = raw in ("true", "1")
        project = core.workspace(self.server, slug)
        tickets = getattr(request.app.state, "agentoon_tickets", None)
        rows = tickets.recent_rows(slug, project.root) if tickets else None
        if rows and any(row.id == name for row in rows):
            scope = self.scope(rows, name, descendants)
        else:
            scope = self.usage_scope(project, name, descendants)
        usage = self.rollup(project, slug, scope)
        if (saved := UsageReset.read(project, name)) is not None:
            usage = UsageReset.since(usage, saved, descendants)
        return self.respond({"project": slug, "task": name, "descendants": descendants, **usage})

    def reset(self, request: Request) -> JSONResponse:
        """Start this task's usage at zero: later reads subtract what was counted now (nothing is deleted)."""
        policy = getattr(self.server, "access_control", None)
        if getattr(request.state, "termdeck_read_only", False) or (policy and policy.read_only):
            raise HTTPException(403, "This desktop is read-only.")
        slug, name = self.param(request, "project"), self.param(request, "task")
        project = core.workspace(self.server, slug)
        self.task(project, name)
        items = self.inventory(project)
        scopes = {}
        for flag in (False, True):
            usage = self.rollup(project, slug, self.scope(items, name, flag))
            scopes[str(flag).lower()] = {key: usage[key] for key in ("models", "roles", "context")}
        UsageReset.write(project, name, scopes)
        return self.respond({"project": slug, "task": name, "reset": True})

    def insights(self, request: Request) -> JSONResponse:
        slug = self.param(request, "project")
        project = core.workspace(self.server, slug)
        items = self.inventory(project)
        states = Counter({"in_progress": 0, "backlog": 0, "blocked": 0, "done": 0})
        managed = Counter({role: 0 for role in sorted(self.managed_roles)})
        for item in items:
            if self.managed(item):
                managed[item.extra["kind"]] += 1
            else:
                states[item.status] += 1
        return self.respond({"project": slug, "tickets": dict(states), "managed_runs": dict(managed),
                             "usage": self.rollup(project, slug, items)})


def install(app: FastAPI, server: TermdeckServer) -> None:
    routes = TaskUsage(server)
    app.state.agentoon_usage = routes
    app.add_api_route("/api/at/status", routes.status, methods=["GET"])
    app.add_api_route("/api/at/request-usage", routes.request_usage, methods=["GET"])
    app.add_api_route("/api/at/usage", routes.usage, methods=["GET"])
    app.add_api_route("/api/at/usage/reset", routes.reset, methods=["POST"])
    app.add_api_route("/api/at/insights", routes.insights, methods=["GET"])
