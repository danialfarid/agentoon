import os
import shutil
import subprocess
import sys
from pathlib import Path


class MemoryGit:
    @staticmethod
    def run(folder: Path, *arguments: str) -> str:
        result = subprocess.run(
            ["git", "--literal-pathspecs", *arguments],
            cwd=folder, env={**os.environ, "LC_ALL": "C"},
            stdin=subprocess.DEVNULL, capture_output=True, check=True,
        )
        return os.fsdecode(result.stdout)

    @classmethod
    def commit(cls, durable: Path, names: list[str], scope: str) -> None:
        folder = durable.parent
        if durable.name not in names or not shutil.which("git"):
            return
        try:
            status = cls.run(folder, "status", "--porcelain=v1", "-z", "--no-renames",
                             "--untracked-files=all", "--ignored=matching", "--", *names)
            changed = []
            untracked = []
            for entry in status.split("\0"):
                if not entry:
                    continue
                name = Path(entry[3:]).name
                if name not in names or entry[:2] not in {"??", " M", " A"}:
                    print(f"Saved notes in {folder}. Git commit skipped due to ignored, staged or conflicting paths.",
                          file=sys.stderr)
                    return
                changed.append(name)
                if entry[:2] == "??":
                    untracked.append(name)
            if durable.name not in changed:
                return
            if untracked:
                cls.run(folder, "add", "--intent-to-add", "--", *untracked)
            cls.run(folder, "commit", "--only", "-m", f"Agentoon: digest knowledge for {scope}", "--", *changed)
        except subprocess.CalledProcessError as error:
            detail = os.fsdecode(error.stderr or error.stdout).strip()
            if error.cmd[2] == "status" and "not a git repository" in detail:
                return
            if "index.lock" in detail and "File exists" in detail:
                print(f"Saved notes in {folder}. Git index locked, notes remain uncommitted.", file=sys.stderr)
                return
            print(f"Saved notes in {folder}. Git {error.cmd[2]} failed ({error.returncode}): {detail}", file=sys.stderr)
