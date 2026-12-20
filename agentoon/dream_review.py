from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import TypeAdapter

from agentoon.dream_tools import Review
from agentoon.storage import ProjectStore

if TYPE_CHECKING:
    from agentoon.workspace import Workspace


class DreamReview:
    records = TypeAdapter(dict[str, Review])

    def __init__(self, project: Workspace) -> None:
        self.path = project.checked(Path(".agentoon/dreams/review.json"))

    def read(self) -> dict[str, Review]:
        if not self.path.exists():
            return {}
        return self.records.validate_json(ProjectStore.checked(self.path).read_bytes())

    def save(self, records: dict[str, Review]) -> None:
        ProjectStore.write(self.path, self.records.dump_json(records).decode())

    def publish(self, additions: list[Review], consumed: dict[str, Review]) -> None:
        if not additions and not consumed:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with ProjectStore.lock(self.path.parent):
            records = self.read()
            for item in additions:
                key = hashlib.sha256(item.model_dump_json().encode()).hexdigest()
                records.setdefault(key, item)
            for key, item in consumed.items():
                if item.answer and records.get(key) == item:
                    del records[key]
            self.save(records)

    def sync_alerts(self, alerts: dict[str, str]) -> None:
        if not alerts and not self.path.exists():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with ProjectStore.lock(self.path.parent):
            records = self.read()
            updated = {key: item for key, item in records.items() if item.to != "oversize"}
            for domain, message in alerts.items():
                item = Review(domain=domain, to="oversize", text=message)
                key = hashlib.sha256(item.model_dump_json().encode()).hexdigest()
                updated[key] = records.get(key, item)
            if updated != records:
                self.save(updated)

    @staticmethod
    def number(key: str) -> int:
        return -int(key[:12], 16) - 1

    def public(self) -> list[dict[str, object]]:
        return [dict(number=self.number(key), revision=key, task_id=item.domain,
                     task_title={"oversize": "Domain exceeds dream budget", "suggestion": "Dream suggestion"}.get(item.to, "Dream clarification"),
                     question=item.text, options={"oversize": ["Acknowledge"], "suggestion": ["Dismiss"]}.get(item.to, []),
                     recommendation="", blocking=False, status="open", can_answer=True, error="")
                for key, item in self.read().items() if item.to != "expert" and not item.answer]

    def pending(self, domain: str) -> str:
        lines = [f"{key[:12]} — {item.text}" for key, item in self.read().items()
                 if item.domain == domain and item.to == "expert" and not item.answer]
        if not lines:
            return ""
        return "If already known, clarify via answer_dream(id, text). No investigation needed.\n" + "\n".join(lines)

    def answer(self, identifier: str, text: str, *, expert: str | None = None) -> None:
        if not text.strip() or not self.path.exists():
            raise ValueError("Missing answer or question")
        with ProjectStore.lock(self.path.parent):
            records = self.read()
            matches = [item for key, item in records.items()
                       if (key[:12] if expert is not None else key) == identifier and not item.answer
                       and (item.domain == expert and item.to == "expert" if expert is not None else item.to != "expert")]
            if len(matches) != 1:
                raise ValueError("Question changed or outside this expert's domain")
            matches[0].answer = text.strip()
            self.save(records)
