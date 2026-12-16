from pathlib import Path
import time

from agentoon.activity import Activity
from agentoon.workspace import GOAL, Workspace


class Progress:
    filename = ".progress"
    description = "Report one short milestone for the current task, up to 160 characters."

    def __init__(self, task: Path) -> None:
        self.task = task

    def report_progress(self, message: str) -> str:
        text = self.validate(message)
        Activity(self.task).preserve_legacy()
        Workspace.save(self.task / self.filename, text + "\n")
        return "ok"

    def report_milestone(self, message: str) -> str:
        text = self.validate(message)
        Activity(self.task).milestone(text, time.time())
        Workspace.save(self.task / self.filename, text + "\n")
        return "ok"

    def validate(self, message: str) -> str:
        text = message.strip()
        if not text or not text.isprintable() or len(text) > 160:
            raise ValueError(self.description)
        if not (self.task / GOAL).is_file() or self.task.resolve() != self.task:
            raise ValueError("Expected an existing Agentoon task")
        if (self.task / self.filename).is_symlink():
            raise ValueError("Symlinked progress file")
        return text
