from pathlib import Path

import pytest

from agentoon.knowledge_history import KnowledgeHistory


@pytest.fixture(autouse=True)
def history_outside_user_state(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    # Digests and dreams record versions of the files they change. A test must not add them to the desktop's history.
    folder: list[Path] = []

    def directory() -> Path:
        if not folder:
            folder.append(tmp_path_factory.mktemp("history"))
        return folder[0]

    monkeypatch.setattr(KnowledgeHistory, "directory", staticmethod(directory))
