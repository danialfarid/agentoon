from pathlib import Path
from string import Template


class Instructions:
    directory = Path(__file__).with_name("prompts")

    @classmethod
    def read(cls, section: str, **fields: object) -> str:
        content = (cls.directory / f"{section}.md").read_text(encoding="utf-8").strip()
        return Template(content).substitute(fields) if fields else content

    @staticmethod
    def join(*blocks: str) -> str:
        return "\n\n".join(block for block in blocks if block)
