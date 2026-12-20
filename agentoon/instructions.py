import hashlib
import json
import shutil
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
        base = ".oo" if (root / ".oo/settings.toml").is_file() else ".agentoon"
        path = root / base / "prompts" / filename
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
        claude = Path.home() / ".claude"
        settings = claude / "settings.json"
        manifest = claude / "plugins/installed_plugins.json"
        plugin = "frontend-design@claude-plugins-official"
        if settings.is_file() and manifest.is_file() and json.loads(settings.read_text()).get("enabledPlugins", {}).get(plugin):
            for entry in json.loads(manifest.read_text())["plugins"].get(plugin, []):
                if entry["scope"] == "user":
                    skill = Path(entry["installPath"]) / "skills/frontend-design/SKILL.md"
                    if skill.is_file():
                        paths.append(str(skill))
                        break
        for name in ("frontend-design", "web-design-guidelines"):
            for home in (".agents", ".codex", ".claude"):
                path = Path.home() / home / "skills" / name / "SKILL.md"
                if path.is_file():
                    paths.append(str(path))
                    break
        return "Available UI skills (read on demand)\n" + "\n".join(dict.fromkeys(paths)) if paths else ""

    @staticmethod
    def browser_tools(root: Path) -> str:
        candidates = [root / "node_modules/.bin/playwright", *sorted(root.glob(".venv*/bin/playwright"))]
        if command := shutil.which("playwright"):
            candidates.append(Path(command))
        paths = [str(path) for path in candidates if path.is_file()]
        return "Local Playwright commands\n" + "\n".join(dict.fromkeys(paths)) if paths else ""

    @staticmethod
    def join(*blocks: str) -> str:
        return "\n\n".join(block for block in blocks if block)
