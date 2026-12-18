import re
from typing import Any

from agentoon.config import Prompt, Provider
from agentoon.permission_prompt import PermissionPrompt


class PromptFilter:
    def __init__(self, settings: Prompt | None, *, tool_free: bool = False, permission: str | None = None) -> None:
        self.permission = permission
        self.exclude = set(settings.exclude if settings else ())
        self.skip_tools = tool_free and "coordinator_tools" in self.exclude
        self.removed: set[str] = set()

    def apply(self, provider: Provider, data: dict[str, Any]) -> list[str]:
        self.removed.clear()
        if provider == "codex":
            self.codex(data)
        elif self.exclude:
            self.claude(data)
        return sorted(self.removed)

    @staticmethod
    def add_instructions(provider: Provider, data: dict[str, Any], instructions: str) -> None:
        if provider == "claude":
            system = data.get("system") or []
            if isinstance(system, str):
                system = [{"type": "text", "text": system}]
            block = {"type": "text", "text": instructions}
            if block not in system:
                system.append(block)
            data["system"] = system
            return

        items = data["input"]
        if isinstance(items, str):
            items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": items}]}]
            data["input"] = items
        index = 0
        while index < len(items) and items[index].get("role") in {"system", "developer"}:
            index += 1
        message = {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": instructions}]}
        if not index or items[index - 1] != message:
            items.insert(index, message)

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
                if ("skills" in self.exclude and text.startswith("<skills_instructions>")
                        and text.rstrip().endswith("</skills_instructions>")):
                    blocks.remove(block)
                    self.removed.add("skills")
                if ("delegation" in self.exclude and text.startswith("<multi_agent_role>")
                        and text.rstrip().endswith("</multi_agent_role>")):
                    blocks.remove(block)
                    self.removed.add("delegation")
                if text.startswith("<permissions instructions>") and text.rstrip().endswith("</permissions instructions>"):
                    self.permissions(blocks, block, text)
            if not blocks:
                items.remove(item)

    def permissions(self, blocks: list[dict[str, Any]], block: dict[str, Any], text: str) -> None:
        mode = re.search(r"`sandbox_mode` is `([a-z-]+)`", text)
        if mode and self.permission and PermissionPrompt.aliases.get(mode[1], mode[1]) == self.permission:
            facts = [line.strip() for line in text.splitlines() if line.strip().startswith(
                ("The writable root", "Approval policy is currently"))]
            if self.permission == "full-access":
                facts = []
            elif "Network access is restricted" in text:
                facts.append("Network access is restricted.")
            if facts:
                block["text"] = "\n".join(facts)
            else:
                blocks.remove(block)
            self.removed.add("permissions")
        elif "command_history" in self.exclude:
            start, marker, tail = text.partition("\n## Approved command prefixes\n")
            if marker and tail.startswith("The following prefix rules have already been approved:") and "\n#" not in tail:
                roots = [line for line in tail.splitlines() if line.strip().startswith("The writable root")]
                block["text"] = "\n".join([start.rstrip(), *roots, "</permissions instructions>"])
                self.removed.add("command_history")

    def claude(self, data: dict[str, Any]) -> None:
        messages = data.get("messages")
        if "git_status" not in self.exclude or not messages or messages[0].get("role") != "user":
            return
        blocks = messages[0].get("content")
        if not isinstance(blocks, list):
            return
        for index, block in enumerate(blocks[:-1]):
            text = block.get("text", "").strip()
            if block.get("type") != "text" or not text.startswith("<system-reminder>"):
                break
            if "\n# gitStatus\n" in text and text.endswith("</system-reminder>") and text.count("\n# ") == 1:
                blocks.pop(index)
                self.removed.add("git_status")
                break
