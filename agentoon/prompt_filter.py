import re
from typing import Any

from agentoon.config import Prompt, Provider
from agentoon.permission_prompt import PermissionPrompt


class PromptFilter:
    SKILLS = "The following skills are available for use with the Skill tool:\n\n"

    def __init__(self, settings: Prompt | None, *, tool_free: bool = False, permission: str | None = None) -> None:
        self.permission = permission
        self.exclude = set(settings.exclude if settings else ())
        self.skip_tools = tool_free and "coordinator_tools" in self.exclude
        self.removed: set[str] = set()
        self.hidden_namespaces: dict[str, str] = {}
        self.hidden_functions: dict[str, str] = {"list_agent_models": "delegation"} if "delegation" in self.exclude else {}

    def use_request_tools(self, role: str) -> None:
        self.hidden_namespaces["message_user"] = "native_messaging"
        self.hidden_functions["request_user_input_async"] = "native_messaging"
        self.hidden_functions["send_message_to_user_async"] = "native_messaging"
        if role != "browser":
            self.hidden_namespaces["mcp__cua_repl"] = "browser"

    def apply(self, provider: Provider, data: dict[str, Any]) -> list[str]:
        self.removed.clear()
        if provider == "codex":
            self.codex(data)
        else:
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
            if item.get("type") == "additional_tools" and (self.hidden_functions or self.hidden_namespaces):
                tools = item["tools"]
                for tool in tools.copy():
                    name = tool.get("name")
                    if tool.get("type") == "namespace" and name == "collaboration" and "delegation" in self.exclude:
                        tools.remove(tool)
                        self.removed.add("delegation")
                    elif name in self.hidden_namespaces:
                        tools.remove(tool)
                        self.removed.add(self.hidden_namespaces[name])
                    elif name == "functions" and isinstance(tool.get("tools"), list) and tool["tools"]:
                        for child in tool["tools"].copy():
                            if reason := self.hidden_functions.get(child.get("name", "")):
                                tool["tools"].remove(child)
                                self.removed.add(reason)
                        if not tool["tools"]:
                            tools.remove(tool)
                if not tools:
                    items.remove(item)
            if item.get("type") != "message" or not isinstance(item.get("content"), list):
                continue
            blocks = item["content"]
            for block in blocks.copy():
                if block.get("type") != "input_text":
                    continue
                text = block["text"]
                if text.startswith("<tools>\nDeferred tool namespaces:") and text.rstrip().endswith("</tools>"):
                    if self.skip_tools:
                        blocks.remove(block)
                        self.removed.add("coordinator_tools")
                    elif self.hidden_namespaces:
                        lines = text.splitlines(keepends=True)
                        for line in lines[2:-1]:
                            name = line.strip().removeprefix("- ").partition(":")[0]
                            if name in self.hidden_namespaces:
                                lines.remove(line)
                                self.removed.add(self.hidden_namespaces[name])
                        if len(lines) == 3:
                            blocks.remove(block)
                        else:
                            block["text"] = "".join(lines)
                    continue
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

    def compact_skills(self, messages: list[dict[str, Any]]) -> None:
        # Claude Code lists every installed skill with its whole description. Agents keep the names with one
        # short line each and load a skill through the Skill tool when the task calls for it.
        def compact(text: str) -> str:
            head, marker, rest = text.partition(self.SKILLS)
            listing, gap, tail = rest.partition("\n\n")
            entries = re.split(r"\n(?=- )", listing)
            if not marker or not all(entry.startswith("- ") for entry in entries):
                return text
            lines = []
            for entry in entries:
                name, _, description = entry[2:].partition(": ")
                short = re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n| — ", description.strip(), maxsplit=1)[0]
                if len(short) > 90:
                    short = short[:90].rsplit(" ", 1)[0] + "…"
                lines.append(f"- {name}: {short}" if short else f"- {name}")
            self.removed.add("skill_descriptions")
            return head + marker + "\n".join(lines) + gap + tail

        # The listing is a text block in the request that carries it first and a plain string in later ones.
        for message in messages:
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = compact(content)
            for block in content if isinstance(content, list) else ():
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    block["text"] = compact(block["text"])

    def claude(self, data: dict[str, Any]) -> None:
        messages = data.get("messages")
        if not messages:
            return
        self.compact_skills(messages)
        if "git_status" not in self.exclude or messages[0].get("role") != "user":
            return
        blocks = messages[0].get("content")
        if not isinstance(blocks, list):
            return
        for index, block in enumerate(blocks[:-1]):
            text = block.get("text", "").strip()
            if block.get("type") != "text" or not text.startswith("<system-reminder>"):
                break
            head, marker, tail = text.partition("\n# gitStatus\n")
            if marker and text.endswith("</system-reminder>"):
                later = tail.find("\n# ")
                kept = head + (tail[later:] if later >= 0 else "\n</system-reminder>")
                if "\n# " in kept:
                    block["text"] = kept
                else:
                    blocks.pop(index)
                self.removed.add("git_status")
                break
