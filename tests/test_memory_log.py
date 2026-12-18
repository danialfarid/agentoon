from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from agentoon.workspace import Workspace


def test_parallel_scope_memory_creation(tmp_path: Path) -> None:
    with ThreadPoolExecutor(max_workers=16) as executor:
        list(executor.map(Workspace.create_memory, [tmp_path] * 64))
    assert (tmp_path / ".oo" / "memory.md").read_bytes() == b""
    assert (tmp_path / ".oo" / "knowledge.md").read_bytes() == b""


def test_creation_preserves_legacy_and_detects_conflicts(tmp_path: Path) -> None:
    (tmp_path / "mem-st.md").write_text("old", encoding="utf-8")
    Workspace.create_memory(tmp_path)
    assert not (tmp_path / "memory.md").exists()
    assert (tmp_path / "mem-st.md").read_text(encoding="utf-8") == "old"
    (tmp_path / "memory.md").touch()
    with pytest.raises(ValueError, match="conflicting memory files"):
        Workspace.create_memory(tmp_path)


def test_creation_rejects_dangling_current_symlink(tmp_path: Path) -> None:
    (tmp_path / "memory.md").symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="Symlinked memory file"):
        Workspace.create_memory(tmp_path)


def test_creation_rejects_dangling_legacy_symlink(tmp_path: Path) -> None:
    (tmp_path / "mem-st.md").symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="Symlinked memory file"):
        Workspace.create_memory(tmp_path)


def make_workspace(tmp_path: Path) -> Workspace:
    Workspace.initialize(tmp_path, legacy_tasks=True)
    return Workspace(tmp_path)


def test_parallel_appends_preserve_all_and_identical(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    with ThreadPoolExecutor(max_workers=16) as executor:
        list(executor.map(lambda number: workspace.append_memory(tmp_path, f"note-{number}"), range(100)))
    workspace.append_memory(tmp_path, "same")
    workspace.append_memory(tmp_path, "same")
    text = (tmp_path / ".oo" / "memory.md").read_text()
    assert all(text.count(f"\nnote-{number}\n") == 1 for number in range(100))
    assert text.count("\nsame\n") == 2


def test_append_single_checked_write_without_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    workspace = make_workspace(tmp_path)
    (tmp_path / ".oo" / "memory.md").write_text("missing newline", encoding="utf-8")
    original = os.write
    writes: list[bytes] = []
    def write(descriptor: int, data: bytes) -> int:
        writes.append(data)
        return original(descriptor, data)
    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(workspace, "read", lambda path: pytest.fail("read during append"))
    with monkeypatch.context() as guarded:
        guarded.setattr(Path, "read_bytes", lambda path: pytest.fail("raw read during append"))
        guarded.setattr(Path, "read_text", lambda path, *args, **kwargs: pytest.fail("text read during append"))
        workspace.append_memory(tmp_path, "é")
    assert writes == ["\né\n".encode()]
    assert (tmp_path / ".oo" / "memory.md").read_text() == "missing newline\né\n"


def test_short_write_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    workspace = make_workspace(tmp_path)
    monkeypatch.setattr(os, "write", lambda fd, data: len(data) - 1)
    with pytest.raises(OSError, match="Short memory append"):
        workspace.append_memory(tmp_path, "note")


def test_generations_preserve_tail_and_check_raw(tmp_path: Path) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "café and more")
    log = workspace.memory_log(tmp_path)
    first = log.snapshot()
    workspace.append_memory(tmp_path, "late")
    log.publish(first, "brief")
    assert workspace.read(tmp_path / ".oo" / "memory.md") == "brief\nlate"
    second = log.snapshot()
    log.publish(second, "", "durable")
    assert workspace.read(tmp_path / ".oo" / "memory.md") == ""
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == "durable\n"
    workspace.append_memory(tmp_path, "new")
    assert log.snapshot().text == "new"
    (tmp_path / ".oo" / "memory.md").write_text("corrupt", encoding="utf-8")
    with pytest.raises(MemoryConflict):
        log.snapshot()


def test_competing_and_stale_publishers(tmp_path: Path) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "notes")
    log = workspace.memory_log(tmp_path)
    first = log.snapshot()
    second = log.snapshot()
    log.publish(first, "winner")
    with pytest.raises(MemoryConflict):
        log.publish(second, "loser", "must not install")
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == ""
    stale = log.snapshot()
    (tmp_path / ".oo" / "knowledge.md").write_text("manual")
    with pytest.raises(MemoryConflict):
        log.publish(stale, "bad")
    assert log.snapshot().text == "winner"


def test_pending_recovery_and_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "notes")
    log = workspace.memory_log(tmp_path)
    captured = log.snapshot()
    real_recover = log.recover
    monkeypatch.setattr(log, "recover", lambda: (_ for _ in ()).throw(RuntimeError("interrupted")))
    with pytest.raises(RuntimeError, match="interrupted"):
        log.publish(captured, "summary", "knowledge")
    assert log.snapshot().text == "notes"
    workspace.append_memory(tmp_path, "late before installation")
    (tmp_path / ".oo" / "knowledge.md").write_text("manual")
    with pytest.raises(MemoryConflict):
        real_recover()
    (tmp_path / ".oo" / "knowledge.md").write_text("")
    real_recover()
    real_recover()
    assert log.snapshot().text == "summary\nlate before installation"
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == "knowledge\n"


def test_interrupted_reply_recovery_and_normal_duplicates(tmp_path: Path) -> None:
    import hashlib
    import json
    from agentoon.runner import Runner
    workspace = make_workspace(tmp_path)
    runner = Runner(workspace)
    reply = tmp_path / ".reply"
    note = "identical"
    expected = [{"folder": ".", "note": note,
                 "hash": hashlib.sha256(b"\nidentical\n").hexdigest()}]
    checkpoint = reply.with_suffix(".memory")
    checkpoint.write_text(json.dumps({"batches": expected, "done": 0, "boundary": 0}))
    workspace.append_memory(tmp_path, note)
    runner.record_memory(reply, [(tmp_path, note)])
    assert (tmp_path / ".oo" / "memory.md").read_text().count(note) == 1
    checkpoint.unlink()
    runner.record_memory(reply, [(tmp_path, note)])
    assert (tmp_path / ".oo" / "memory.md").read_text().count(note) == 2


def test_mocked_compact_digest_late_and_context_stats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import json
    from agentoon.digestion import Digester
    from agentoon.memory_git import MemoryGit
    from agentoon.memory_stats import MemoryStats
    from agentoon.providers import Providers
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "long original note for compaction")
    digester = Digester(workspace)
    calls: list[list[str]] = []
    async def provider(*args: object, **kwargs: object) -> str:
        if not calls:
            calls.append(["compact"])
            workspace.append_memory(tmp_path, "late compact")
            return json.dumps({"remaining": "short"})
        calls.append(["digest"])
        workspace.append_memory(tmp_path, "late digest")
        return json.dumps({"remaining": "", "knowledge": "confirmed"})
    commits: list[list[str]] = []
    monkeypatch.setattr(Providers, "direct", provider)
    monkeypatch.setattr(MemoryGit, "commit", lambda path, changed, name: commits.append(changed))
    history = MemoryStats(workspace, tmp_path)
    captured = workspace.memory_log(tmp_path).snapshot()
    assert asyncio.run(digester.compact(tmp_path, captured.text, history, captured))
    assert workspace.read(tmp_path / ".oo" / "memory.md") == "short\nlate compact"
    assert asyncio.run(digester.process(tmp_path))
    assert workspace.read(tmp_path / ".oo" / "memory.md") == "late digest"
    assert workspace.notes([tmp_path], ("memory.md",)).endswith("late digest")
    assert MemoryStats(workspace, tmp_path).summary()["characters"] == len("late digest")
    assert commits == [["knowledge.md"]]


def test_parallel_competing_publishers(tmp_path: Path) -> None:
    import threading
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "captured")
    log = workspace.memory_log(tmp_path)
    captured = log.snapshot()
    barrier = threading.Barrier(2)
    def publish(value: str) -> str:
        barrier.wait()
        try:
            log.publish(captured, value)
            return value
        except MemoryConflict:
            return "stale"
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(publish, ["first", "second"]))
    assert results.count("stale") == 1
    assert log.snapshot().text == next(value for value in results if value != "stale")


def test_changed_prefix_rejected_before_publication(tmp_path: Path) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "captured")
    log = workspace.memory_log(tmp_path)
    captured = log.snapshot()
    (tmp_path / ".oo" / "memory.md").write_text("changed")
    with pytest.raises(MemoryConflict):
        log.publish(captured, "summary", "knowledge")
    assert not log.generations()
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == ""


def test_archive_review_preserves_concurrent_owner_append(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from agentoon.archive import TaskArchive
    workspace = make_workspace(tmp_path)
    task = tmp_path / "tasks" / "example"
    task.mkdir()
    Workspace.create_memory(task)
    (task / "task.md").write_text("goal")
    owner = tmp_path / "owner"
    owner.mkdir()
    Workspace.create_memory(owner)
    review = TaskArchive(workspace)
    scopes = {task: {"memory.md": "task lesson", "knowledge.md": ""}}
    monkeypatch.setattr(workspace, "top_task", lambda path: task)
    monkeypatch.setattr(workspace, "task_name", lambda path: "example")
    monkeypatch.setattr(workspace, "task", lambda name: task)
    monkeypatch.setattr(review, "snapshot", lambda path: scopes)
    monkeypatch.setattr(review, "revisions", lambda paths: {})
    monkeypatch.setattr(review, "domains", lambda: {"owner": owner})
    async def extract(*args: object) -> dict[Path, list[str]]:
        return {owner: ["lesson"]}
    async def select(*args: object) -> list[str]:
        workspace.append_memory(owner, "concurrent")
        return ["- lesson"]
    monkeypatch.setattr(review, "extract", extract)
    monkeypatch.setattr(review, "select", select)
    asyncio.run(review.review(task, approved=True))
    assert workspace.read(owner / "memory.md") == "concurrent\n\n- lesson"
    assert (tmp_path / "tasks" / "archive" / "example").is_dir()


def test_corrupted_summary_is_not_silently_used(tmp_path: Path) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "long note")
    log = workspace.memory_log(tmp_path)
    log.publish(log.snapshot(), "summary")
    (tmp_path / ".memory-log" / "1" / "summary").write_text("tampered")
    with pytest.raises(MemoryConflict, match="summary changed"):
        log.snapshot()


def test_legacy_paths_context_and_stats(tmp_path: Path) -> None:
    from agentoon.memory_stats import MemoryStats
    workspace = make_workspace(tmp_path)
    (tmp_path / ".oo" / "memory.md").rename(tmp_path / "mem-st.md")
    (tmp_path / ".oo" / "knowledge.md").rename(tmp_path / "mem-lt.md")
    workspace.append_memory(tmp_path, "old source")
    log = workspace.memory_log(tmp_path)
    log.publish(log.snapshot(), "legacy summary")
    workspace.append_memory(tmp_path, "new")
    assert workspace.notes([tmp_path], ("memory.md",)) == "[mem-st.md]\nlegacy summary\nnew"
    assert MemoryStats(workspace, tmp_path).summary()["characters"] == len("legacy summary\nnew")
    assert not (tmp_path / ".oo" / "memory.md").exists()


def test_replay_with_intervening_batches(tmp_path: Path) -> None:
    import hashlib
    import json
    from agentoon.runner import Runner
    workspace = make_workspace(tmp_path)
    runner = Runner(workspace)
    reply = tmp_path / ".reply"
    checkpoint = reply.with_suffix(".memory")
    expected = [{"folder": ".", "note": "reply", "hash": hashlib.sha256(b"\nreply\n").hexdigest()}]
    checkpoint.write_text(json.dumps({"batches": expected, "done": 0, "boundary": 0}))
    workspace.append_memory(tmp_path, "unrelated")
    workspace.append_memory(tmp_path, "reply")
    workspace.append_memory(tmp_path, "later")
    runner.record_memory(reply, [(tmp_path, "reply")])
    assert (tmp_path / ".oo" / "memory.md").read_text().count("reply") == 1


def test_interrupted_install_is_invisible_until_recovered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "original")
    log = workspace.memory_log(tmp_path)
    original_mark = log.mark_installed
    monkeypatch.setattr(log, "mark_installed", lambda path: (_ for _ in ()).throw(
        RuntimeError("interrupted after installation")))
    with pytest.raises(RuntimeError, match="interrupted"):
        log.publish(log.snapshot(), "summary", "new knowledge")
    workspace.append_memory(tmp_path, "late after installation")
    assert log.snapshot().text == "original\n\nlate after installation"
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == "new knowledge\n"
    monkeypatch.setattr(log, "mark_installed", original_mark)
    log.recover()
    assert log.snapshot().text == "summary\nlate after installation"
    log.recover()
    assert log.snapshot().text.count("late after installation") == 1


def test_missing_pending_knowledge_does_not_expose_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "original")
    log = workspace.memory_log(tmp_path)
    real_recover = log.recover
    monkeypatch.setattr(log, "recover", lambda: None)
    log.publish(log.snapshot(), "summary", "new knowledge")
    (tmp_path / ".memory-log" / "1" / "knowledge.pending").unlink()
    assert log.snapshot().text == "original"
    with pytest.raises(MemoryConflict, match="Pending knowledge"):
        real_recover()


@pytest.mark.parametrize("operation", ["digest", "compact"])
def test_skip_is_bound_to_operation_and_consumed_offset(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    import asyncio
    import json
    from agentoon.digestion import Digester
    from agentoon.memory_stats import MemoryStats
    from agentoon.providers import Providers
    workspace = make_workspace(tmp_path)
    text = "same long unconsumed note"
    workspace.append_memory(tmp_path, text)
    log = workspace.memory_log(tmp_path)
    log.publish(log.snapshot(), "", operation=operation)
    workspace.append_memory(tmp_path, text)
    digester = Digester(workspace)
    marker = digester.marker(tmp_path, (tmp_path / ".oo" / "memory.md").stat().st_mtime)
    marker.write_text(digester.fingerprint(text))
    history = MemoryStats(workspace, tmp_path)
    history.record("compact", len(text), len(text), digester.fingerprint(text))
    calls: list[str] = []
    async def provider(*args: object, **kwargs: object) -> str:
        calls.append(operation)
        return json.dumps({"remaining": "short", "knowledge": ""} if operation == "digest"
                          else {"remaining": "short"})
    monkeypatch.setattr(Providers, "direct", provider)
    if operation == "digest":
        assert asyncio.run(digester.process(tmp_path))
        marker.write_text("stale")
        assert asyncio.run(digester.process(tmp_path))
    else:
        assert asyncio.run(digester.compact(tmp_path, text, history))
        assert asyncio.run(digester.compact(tmp_path, "short", history))
    assert calls == [operation]
    snapshot = log.snapshot()
    assert snapshot.operation == operation
    assert snapshot.consumed_offset == snapshot.offset


@pytest.mark.parametrize("part", ["root", "generation", "state.json", "summary", "installed", "knowledge.pending"])
def test_sidecar_symlinks_rejected_without_touching_outside(tmp_path: Path, part: str) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "original")
    log = workspace.memory_log(tmp_path)
    captured = log.snapshot()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_text("untouched")
    if part == "root":
        (tmp_path / ".memory-log").symlink_to(outside, target_is_directory=True)
    else:
        log.publish(captured, "summary", operation="digest")
        generation = tmp_path / ".memory-log" / "1"
        if part == "generation":
            for child in generation.iterdir():
                child.unlink()
            generation.rmdir()
            generation.symlink_to(outside, target_is_directory=True)
        else:
            path = generation / part
            path.unlink(missing_ok=True)
            path.symlink_to(outside / "missing")
    with pytest.raises(MemoryConflict):
        log.snapshot()
    with pytest.raises(MemoryConflict):
        log.publish(captured, "replacement", "knowledge", operation="digest")
    assert sentinel.read_text() == "untouched"
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == ""
    assert (tmp_path / ".oo" / "memory.md").read_text().strip() == "original"


def test_damaged_pending_or_summary_cannot_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentoon.memory_log import MemoryConflict
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "original")
    log = workspace.memory_log(tmp_path)
    recover = log.recover
    monkeypatch.setattr(log, "recover", lambda: None)
    log.publish(log.snapshot(), "summary", "new knowledge", operation="digest")
    directory = tmp_path / ".memory-log" / "1"
    pending = directory / "knowledge.pending"
    pending.write_text("tampered")
    with pytest.raises(MemoryConflict, match="Pending knowledge changed"):
        recover()
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == ""
    pending.write_text("new knowledge\n")
    (directory / "summary").write_text("tampered")
    with pytest.raises(MemoryConflict, match="summary changed"):
        recover()
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == ""
    assert pending.read_text() == "new knowledge\n"


def test_digest_marker_symlink_rejected(tmp_path: Path) -> None:
    from agentoon.digestion import Digester
    workspace = make_workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / ".agentoon").mkdir()
    (tmp_path / ".agentoon" / "digests").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="Symlinked"):
        Digester(workspace).marker(tmp_path, 0)
    assert not list(outside.iterdir())


def test_legacy_generation_without_operation_never_skips(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import json
    from agentoon.digestion import Digester
    from agentoon.providers import Providers
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "long original")
    log = workspace.memory_log(tmp_path)
    log.publish(log.snapshot(), "retained", operation="digest")
    state = tmp_path / ".memory-log" / "1" / "state.json"
    metadata = json.loads(state.read_text())
    del metadata["operation"]
    state.write_text(json.dumps(metadata))
    digester = Digester(workspace)
    marker = digester.marker(tmp_path, 0)
    marker.write_text(digester.fingerprint("retained"))
    calls: list[int] = []
    async def provider(*args: object, **kwargs: object) -> str:
        calls.append(1)
        return json.dumps({"remaining": "retained", "knowledge": ""})
    monkeypatch.setattr(Providers, "direct", provider)
    assert asyncio.run(digester.process(tmp_path))
    assert calls == [1]


def test_concurrent_recovery_helpers_single_use_pending(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    workspace = make_workspace(tmp_path)
    workspace.append_memory(tmp_path, "original")
    log = workspace.memory_log(tmp_path)
    recover = log.recover
    monkeypatch.setattr(log, "recover", lambda: None)
    log.publish(log.snapshot(), "summary", "knowledge", operation="digest")
    workspace.append_memory(tmp_path, "late")
    pending = tmp_path / ".memory-log" / "1" / "knowledge.pending"
    barrier = threading.Barrier(2)
    original_read = Path.read_bytes
    def read_bytes(path: Path) -> bytes:
        data = original_read(path)
        if path == pending:
            barrier.wait(timeout=5)
        return data
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: recover(), range(2)))
    assert (tmp_path / ".oo" / "knowledge.md").read_text() == "knowledge\n"
    assert log.snapshot().text == "summary\nlate"
