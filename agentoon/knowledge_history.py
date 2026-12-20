import logging
import os
from pathlib import Path


class KnowledgeHistory:
    """Versions of knowledge files and notes in the desktop's file history, which lives outside the project."""

    @staticmethod
    def directory() -> Path:
        # A process the desktop started shares its state folder. A dream started from a shell uses the default one.
        if os.environ.get("AGENTOON_DESKTOP_PORT") and os.environ.get("TERMDECK_DATA_DIR"):
            return Path(os.environ["TERMDECK_DATA_DIR"]).expanduser()
        from agentoon.desktop.core import Desktop

        return Path.home().resolve() / Desktop.STATE_DIRECTORY

    @classmethod
    def record(cls, root: Path, path: Path, before: str, after: str, source: str) -> None:
        if path.is_file():
            cls.write(root, path, before, after, source)

    @classmethod
    def record_notes(cls, project: object, folder: Path, before: str, after: str, source: str) -> None:
        """Notes before and after a model shortened them, which the memory itself does not keep."""
        try:
            # A request kept in its parent's store has no memory file. Its history sits where that file would be.
            path = project.memory_path(folder, "memory.md")  # type: ignore[attr-defined]
        except Exception:
            logging.getLogger(__name__).exception("Could not record the notes history of %s", folder)
            return
        cls.write(project.root, path, before, after, source)  # type: ignore[attr-defined]

    @classmethod
    def write(cls, root: Path, path: Path, before: str, after: str, source: str) -> None:
        # The text is already stored. A history that cannot be written must not fail the dream.
        if before == after:
            return
        try:
            from termdeck.workspace_file_history import WorkspaceFileHistoryService

            state = cls.directory()
            history = WorkspaceFileHistoryService(state / "file-history", state / "file-history.sqlite3")
            name = path.relative_to(root).as_posix()
            history.observe_file(str(root), name, before)
            history.record_snapshot(str(root), name, after, source)
        except Exception:
            logging.getLogger(__name__).exception("Could not record the history of %s", path)
