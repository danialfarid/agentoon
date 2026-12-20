from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentoon.dream_snapshot import Note


class DreamGroups:
    def __init__(self, domains: set[str], notes: dict[str, Note]) -> None:
        self.notes = notes
        self.branches: dict[str, str] = {}
        self.aliases: dict[str, set[str]] = {}
        for name in domains - {"."}:
            path = Path(name)
            branch = next((str(parent) for parent in reversed(path.parents)
                           if len(parent.parts) >= 2 and str(parent) in domains), name)
            self.branches[name] = branch
            for alias in (name, path.name.removeprefix("@")):
                self.aliases.setdefault(alias.casefold(), set()).add(branch)

    def named_branch(self, keys: list[str]) -> str | None:
        matches: set[str] = set()
        for key in keys:
            if note := self.notes.get(key):
                for token in re.findall(r"@?[\w-]+(?:/[\w-]+)*", note.title.casefold()):
                    matches.update(self.aliases.get(token, ()))
        return next(iter(matches)) if len(matches) == 1 else None

    def partition(self, units: dict[str, str]) -> list[list[str]]:
        trees: dict[str, list[str]] = {}
        first_tree: dict[str, str] = {}
        for key, name in units.items():
            note = self.notes.get(key)
            if note and note.status != "domain":
                origin = note.origin or key
            else:
                origin = first_tree.get(name, "domain:" + name)
            first_tree.setdefault(name, origin)
            trees.setdefault(origin, []).append(key)

        by_branch: dict[str, list[str]] = {}
        by_tree: dict[str, set[str]] = {}
        for origin, keys in trees.items():
            branches = {self.branches[units[key]] for key in keys if units[key] != "."}
            if not branches and (branch := self.named_branch(keys)):
                branches.add(branch)
            by_tree[origin] = branches
            for branch in branches:
                by_branch.setdefault(branch, []).append(origin)

        membership: dict[str, str] = {}
        for origin in trees:
            pending = [origin]
            while pending:
                tree = pending.pop()
                if tree not in by_tree:
                    continue
                for key in trees[tree]:
                    membership[key] = origin
                for branch in by_tree.pop(tree):
                    pending.extend(by_branch.pop(branch, []))

        groups: dict[str, list[str]] = {}
        for key in units:
            groups.setdefault(membership[key], []).append(key)
        return list(groups.values())
