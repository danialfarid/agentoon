import re
from dataclasses import dataclass
from pathlib import Path

from agentoon.config import DESCRIPTION_LIMIT

SCOPE_LIMIT = 40
TITLE_LIMIT = 96
CHILD_TITLE_LIMIT = 28
TASK_PATH = re.compile(r"\btasks/")


@dataclass(frozen=True)
class TaskLabel:
    scope: str
    purpose: str
    role: str = ""

    @staticmethod
    def request_title(message: str) -> str:
        text = " ".join(message.split())
        subject = re.sub(r"^read[ -]only\b[ ,:;/.-]*", "", text, flags=re.IGNORECASE)
        if subject != text:
            subject = re.sub(r"^(?:plan(?:ning)?|source inspection)(?: only)?[ ,;.]*", "", subject, flags=re.IGNORECASE)
            subject = re.sub(r"^\(?no (?:writes?|changes|parsing|edits|imports|filing)\b[^.]*\.\s*", "", subject, flags=re.IGNORECASE)
            subject = subject[:1].upper() + subject[1:]
        title = subject or text
        if len(title) > DESCRIPTION_LIMIT:
            title = title[:DESCRIPTION_LIMIT - 1].rsplit(" ", 1)[0].rstrip(" ,:;") + "…"
        return title

    @staticmethod
    def display_package(name: str) -> str:
        if name.startswith("@"):
            return name[1:2].upper() + name[2:]
        return name

    @staticmethod
    def validate_child(name: str, description: str | None) -> None:
        words = sum(not word.isdigit() for word in name.split("-"))
        if words < 2 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", name):
            raise ValueError("Name a new child with a lowercase action slug, e.g. verify-acceptance-times")
        terms = [word for word in (description or "").split() if any(c.isalnum() for c in word)]
        if (not description or not description.isprintable() or TASK_PATH.search(description)
                or len(terms) < 2 or not any(c.isalpha() for c in description)):
            raise ValueError("Describe the action and subject on one line (up to 120 characters)")

    @staticmethod
    def matches_scope(scope: str, text: str) -> bool:
        return text.casefold() in {scope.casefold(), scope.rsplit("/", 1)[-1].casefold()}

    @classmethod
    def for_task(cls, root: Path, task: Path, packages: list[str], description: str) -> "TaskLabel":
        project = root.name or task.name
        scope = ", ".join(project if package == "." else package for package in packages) or project
        scope = " ".join(scope.split())
        purpose = "" if TASK_PATH.search(description) else description
        if not purpose:
            words = re.sub("[-_]+", " ", task.name)
            purpose = words[:1].upper() + words[1:]

        prefix, separator, action = purpose.partition(" · ")
        if separator and action and (not packages or packages == ["."]):
            scope, purpose = prefix, action
        for delimiter in (" · ", ": ", " — ", " - "):
            prefix, _, action = purpose.partition(delimiter)
            if action and cls.matches_scope(scope, prefix):
                purpose = action
                break
        return cls(scope, purpose)

    @property
    def description(self) -> str:
        return f"{self.role} · {self.scope} · {self.purpose}" if self.role else self.purpose

    def launch_title(self, kind: str) -> str:
        prefix = {"task": "t.", "domain": "d.", "code": "c.", "reader": "r.", "ops": "o.", "ux": "u.", "browser": "b."}.get(kind, "t.")
        action = re.sub(r"^(?:[tdcroub]\.\s*)+", "", self.purpose, flags=re.IGNORECASE).strip()
        title = f"{prefix} {action}"
        if len(title) <= CHILD_TITLE_LIMIT:
            return title
        short = title[:CHILD_TITLE_LIMIT - 1].rsplit(" ", 1)[0]
        return (short if len(short) > len(prefix) + 1 else title[:CHILD_TITLE_LIMIT - 1]) + "…"

    @property
    def title(self) -> str:
        scope = self.scope if len(self.scope) <= SCOPE_LIMIT else "…" + self.scope[1 - SCOPE_LIMIT:]
        if self.role:
            title = self.purpose
            if len(title) <= CHILD_TITLE_LIMIT:
                return title
            short = title[:CHILD_TITLE_LIMIT].rsplit(" ", 1)[0]
            return (short if len(short) > 3 else title[:CHILD_TITLE_LIMIT - 1]) + "…"
        elif self.matches_scope(self.scope, self.purpose):
            return scope
        else:
            title = f"{scope} · {self.purpose}"
        return title if len(title) <= TITLE_LIMIT else title[:TITLE_LIMIT - 1].rstrip() + "…"
