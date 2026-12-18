import hashlib
import re
from pathlib import Path
from string import Template
from tempfile import NamedTemporaryFile


class Instructions:
    directory = Path(__file__).with_name("prompts")

    @classmethod
    def sections(cls) -> list[str]:
        return sorted(p.stem for p in cls.directory.glob("*.md")
                      if p.stem not in {"README", "coding-standards", "worker", "renew"})

    @staticmethod
    def path(root: Path, filename: str) -> Path:
        path = root / ".agentoon" / "prompts" / filename
        if (path.resolve() != path or path.is_symlink()
                or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
            raise ValueError("Expected a project prompt file without links")
        return path

    @staticmethod
    def write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as temporary:
            temporary.write(content)
        Path(temporary.name).replace(path)

    @classmethod
    def source(cls, section: str, root: Path | None = None) -> str:
        filename = f"{section}.md"
        path = cls.path(root, filename) if root else None
        return (path if path and path.exists() else cls.directory / filename).read_text(encoding="utf-8")

    @staticmethod
    def render(content: str) -> str:
        text = re.sub(r"<!--.*?-->", "", content, flags=re.S).strip()
        if "<!--" in text or "-->" in text:
            raise ValueError("Close all Markdown comments")
        return text

    @classmethod
    def read(cls, section: str, *, root: Path | None = None, **fields: object) -> str:
        content = cls.render(cls.source(section, root))
        return Template(content).substitute(fields)

    @classmethod
    def snapshot(cls, root: Path, section: str) -> dict[str, object]:
        if section not in cls.sections():
            raise ValueError("Unknown prompt section")
        content = cls.source(section, root)
        return {"section": section, "content": content, "default": cls.source(section),
                "custom": cls.path(root, section + ".md").exists(),
                "revision": hashlib.sha256(content.encode()).hexdigest()}

    @classmethod
    def save(cls, root: Path, section: str, revision: str, content: str | None) -> dict[str, object]:
        if cls.snapshot(root, section)["revision"] != revision:
            raise ValueError("The prompt changed. Reload before saving.")
        path = cls.path(root, section + ".md")
        if content is None:
            path.unlink(missing_ok=True)
        else:
            text = Template(cls.render(content))
            required = set(Template(cls.render(cls.source(section))).get_identifiers())
            if not text.is_valid() or set(text.get_identifiers()) != required:
                raise ValueError("Keep the original template variables. Escape a literal dollar sign as $$.")
            cls.write(path, content)
        return cls.snapshot(root, section)

    @staticmethod
    def design_skills() -> str:
        paths: list[str] = []
        for name in ("frontend-design", "web-design-guidelines"):
            for home in (".agents", ".codex", ".claude"):
                path = Path.home() / home / "skills" / name / "SKILL.md"
                if path.is_file():
                    paths.append(str(path))
                    break
        return "Available UI skills (read on demand)\n" + "\n".join(paths) if paths else ""

    @staticmethod
    def join(*blocks: str) -> str:
        return "\n\n".join(block for block in blocks if block)
