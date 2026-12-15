import re
from typing import Any

from agentoon.config import Prompt, Provider


class PromptFilter:
    git_start = ("<system-reminder>\nAs you answer the user's questions, you can use the following context:\n"
                 "# gitStatus\nThis is the git status at the start of the conversation.")
    git_end = ("Claude Code attached this context automatically; it isn't part of the user's message. "
               "It describes the user's own account and workspace, so they don't need it reported back.\n"
               "</system-reminder>")
    catalog = re.compile(
        r"(?m)^# Environment\n - The most recent Claude models are [^\n]+\n"
        r" - Claude Code is available as a CLI [^\n]+\n - Fast mode for Claude Code [^\n]+\n+"
    )

    def __init__(self, settings: Prompt | None, *, tool_free: bool = False) -> None:
        self.exclude = set(settings.exclude if settings else ())
        self.skip_tools = tool_free and "coordinator_tools" in self.exclude
        self.removed: set[str] = set()

    def apply(self, provider: Provider, data: dict[str, Any]) -> list[str]:
        self.removed.clear()
        if self.exclude:
            if provider == "codex":
                self.codex(data)
            else:
                self.claude(data)
        return sorted(self.removed)

    @staticmethod
    def prepend_context(provider: Provider, data: dict[str, Any], context: str) -> None:
        if provider == "claude":
            messages = data["messages"]
            block = {"type": "text", "text": context}
            if not messages or messages[0]["role"] != "user":
                messages.insert(0, {"role": "user", "content": [block]})
                return
            content = messages[0]["content"]
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
                messages[0]["content"] = content
            if not content or content[0] != block:
                content.insert(0, block)
            return

        items = data["input"]
        if isinstance(items, str):
            items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": items}]}]
            data["input"] = items
        index = 0
        while index < len(items) and items[index].get("role") in {"system", "developer"}:
            index += 1
        message = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": context}]}
        if index == len(items) or items[index] != message:
            items.insert(index, message)

    def codex(self, data: dict[str, Any]) -> None:
        items = data.get("input")
        if not isinstance(items, list):
            return
        if self.skip_tools and ("tools" in data or "tool_choice" in data):
            data.pop("tools", None)
            data.pop("tool_choice", None)
            self.removed.add("coordinator_tools")
        for item in items.copy():
            if item.get("role") != "developer":
                break
            if self.skip_tools and item.get("type") == "additional_tools":
                items.remove(item)
                self.removed.add("coordinator_tools")
                continue
            if item.get("type") == "additional_tools" and "delegation" in self.exclude:
                tools = item["tools"]
                for tool in tools.copy():
                    if tool.get("type") == "namespace" and tool.get("name") == "collaboration":
                        tools.remove(tool)
                        self.removed.add("delegation")
                    elif tool.get("name") == "functions" and isinstance(tool.get("tools"), list):
                        for child in tool["tools"].copy():
                            if child.get("name") == "list_agent_models":
                                tool["tools"].remove(child)
                                self.removed.add("delegation")
                if not tools:
                    items.remove(item)
            if item.get("type") != "message" or not isinstance(item.get("content"), list):
                continue
            blocks = item["content"]
            for block in blocks.copy():
                if block.get("type") != "input_text":
                    continue
                text = block["text"]
                if (self.skip_tools and text.startswith("<tools>\nDeferred tool namespaces:")
                        and text.rstrip().endswith("</tools>")):
                    blocks.remove(block)
                    self.removed.add("coordinator_tools")
                if ("skills" in self.exclude and text.startswith("<skills_instructions>\n## Skills\n")
                        and text.rstrip().endswith("</skills_instructions>")):
                    blocks.remove(block)
                    self.removed.add("skills")
                if ("delegation" in self.exclude and text.startswith("<multi_agent_role>You are `/root`")
                        and text.rstrip().endswith("</multi_agent_role>")):
                    blocks.remove(block)
                    self.removed.add("delegation")
                if "command_history" in self.exclude and text.startswith("<permissions instructions>"):
                    start, marker, tail = text.partition("\n## Approved command prefixes\n")
                    if (marker and tail.startswith("The following prefix rules have already been approved:")
                            and tail.rstrip().endswith("</permissions instructions>") and "\n#" not in tail):
                        block["text"] = start.rstrip() + "\n</permissions instructions>"
                        self.removed.add("command_history")
            if not blocks:
                items.remove(item)

    def claude(self, data: dict[str, Any]) -> None:
        system = data.get("system")
        if "model_catalog" in self.exclude and isinstance(system, list):
            for block in system:
                if block.get("type") == "text":
                    text, count = self.catalog.subn("", block["text"])
                    if count:
                        block["text"] = text
                        self.removed.add("model_catalog")
        messages = data.get("messages")
        if "git_status" not in self.exclude or not messages or messages[0].get("role") != "user":
            return
        blocks = messages[0].get("content")
        if not isinstance(blocks, list) or len(blocks) < 2:
            return
        for index, block in enumerate(blocks[:-1]):
            text = block.get("text", "").strip()
            if block.get("type") != "text" or not text.startswith("<system-reminder>"):
                break
            if (text.startswith(self.git_start) and text.endswith(self.git_end)
                    and "\n# " not in text[len(self.git_start):]):
                blocks.pop(index)
                self.removed.add("git_status")
                break
