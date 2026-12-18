"""A new agent's startup dialog must not swallow its first prompt.

Claude asks "Adding a new directory ... trust?" for an --add-dir folder it has not worked in. A prompt
typed then sat behind the dialog and every delegated worker waited there forever while its delivery
read as sent. The launch already chose the folder, so that one dialog is answered; any other blocking
dialog raises attention and Agentoon waits for the person to answer it, then sends the prompt.
"""

from __future__ import annotations

import asyncio
import shlex
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from termdeck.agents import agent_cli
from termdeck.session_manager import TerminalSessionManager

ADD_DIR_SCREEN = """\
 Adding a new directory:
 /Users/me/work/sibling
 This directory is part of the repository at /Users/me/work/repo. Trusting it trusts that whole repository,
 including its other worktrees and subdirectories.
 This session hasn't worked here before. Is this a directory you created or one you trust?
 Security guide: https://code.claude.com/docs/en/security
 \u276f No, start without it
   Yes, add it
 To add it, press \u2193 to Yes, then Enter (your text is kept) \u00b7 esc to exit
"""
COMPOSER_SCREEN = "\u2500" * 40 + "\n\u276f \n" + "\u2500" * 40 + "\n  ? for shortcuts\n"
TRUST_SCREEN = " Do you trust the files in this folder?\n \u276f 1. Yes, I trust this folder\n   2. No, exit\n"


def session(command: str) -> SimpleNamespace:
    return SimpleNamespace(record=SimpleNamespace(command=command, session_id="s1", agent_kind="claude",
                                                  agent_session_id=None),
                           running=True, attention_required=False, last_output_monotonic=0.0)


def launch(*dirs: str) -> str:
    return "claude --model opus " + (f"--add-dir {shlex.join(dirs)} " if dirs else "") + "--strict-mcp-config"


class ClaudeStartupDialogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = agent_cli("claude")

    def keys(self, screen: str, command: str) -> tuple[str, ...]:
        with patch.object(type(self.agent), "screen_bottom_text", return_value=screen):
            return self.agent.startup_dialog_keys(session(command))

    def test_launch_added_dirs_reads_every_form(self) -> None:
        self.assertEqual(self.agent.launch_added_dirs("claude --add-dir /a /b/ --model x --add-dir=/c"),
                         ("/a", "/b", "/c"))
        self.assertEqual(self.agent.launch_added_dirs("claude --model x"), ())

    def test_add_dir_dialog_for_a_launch_folder_is_answered_yes(self) -> None:
        self.assertEqual(self.keys(ADD_DIR_SCREEN, launch("/Users/me/work/sibling")), ("\x1b[B", "\r"))

    def test_add_dir_dialog_for_any_other_folder_is_left_to_the_person(self) -> None:
        self.assertEqual(self.keys(ADD_DIR_SCREEN, launch("/Users/me/work")), ())   # a prefix is not the folder
        self.assertEqual(self.keys(ADD_DIR_SCREEN, launch()), ())

    def test_a_wrapped_path_still_matches(self) -> None:
        wrapped = ADD_DIR_SCREEN.replace("/Users/me/work/sibling", "/Users/me/work/\n sibling")
        self.assertEqual(self.keys(wrapped, launch("/Users/me/work/sibling")), ("\x1b[B", "\r"))

    def test_folder_trust_and_composer_are_not_answered(self) -> None:
        self.assertEqual(self.keys(TRUST_SCREEN, launch("/Users/me/work/sibling")), ())
        self.assertEqual(self.keys(COMPOSER_SCREEN, launch("/Users/me/work/sibling")), ())

    def test_add_dir_dialog_blocks_a_prompt(self) -> None:
        with patch.object(type(self.agent), "screen_bottom_text", return_value=ADD_DIR_SCREEN):
            self.assertIn("add a directory", self.agent.prompt_blocked_by(session(launch())))


class StartupAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def run_startup(self, screens: list[str], command: str) -> tuple[list[str], SimpleNamespace]:
        manager = TerminalSessionManager()
        ms = session(command)
        agent = agent_cli("claude")
        writes: list[str] = []
        current = {"index": 0}

        def write(session_id: str, text: str) -> None:
            writes.append(text)
            if text == "\r":
                current["index"] = min(current["index"] + 1, len(screens) - 1)

        manager.write_input = write  # type: ignore[method-assign]
        manager._broadcast_status = lambda ms: None  # type: ignore[method-assign]
        manager._wait_for_paste_to_settle = AsyncMock()  # type: ignore[method-assign]
        with patch.object(type(agent), "screen_bottom_text", side_effect=lambda ms: screens[current["index"]]), \
                patch("termdeck.session_manager.TermdeckConfig.PROMPT_SUBMIT_KEY_DELAY_SECONDS", 0), \
                patch("termdeck.session_manager.TermdeckConfig.PROMPT_AGENT_READY_TIMEOUT_SECONDS", 2):
            await manager._answer_startup_dialogs(ms, agent)
        return writes, ms

    async def test_launch_folder_dialog_is_answered_then_composer_is_left_alone(self) -> None:
        writes, ms = await self.run_startup([ADD_DIR_SCREEN, COMPOSER_SCREEN], launch("/Users/me/work/sibling"))
        self.assertEqual(writes, ["\x1b[B", "\r"])
        self.assertFalse(ms.attention_required)

    async def test_other_dialog_raises_attention_and_types_nothing(self) -> None:
        writes, ms = await self.run_startup([TRUST_SCREEN], launch("/Users/me/work/sibling"))
        self.assertEqual(writes, [])
        self.assertTrue(ms.attention_required)

    async def test_ready_composer_types_nothing(self) -> None:
        writes, ms = await self.run_startup([COMPOSER_SCREEN], launch())
        self.assertEqual(writes, [])
        self.assertFalse(ms.attention_required)


class DeliverWhenUnblockedTests(unittest.IsolatedAsyncioTestCase):
    async def test_waits_for_the_person_then_sends_the_prompt(self) -> None:
        from agentoon.providers import TermDeck

        replies = [{"prompt_submitted": False, "delivery": "failed", "delivery_detail": "dialog"},
                   {"prompt_submitted": True, "delivery": "confirmed", "since": "t2"}]
        calls: list[tuple[str, dict]] = []

        async def call(cls, client, tool, **arguments):
            calls.append((tool, arguments))
            return {"running": True} if tool == "session_status" else replies.pop(0)

        launched = {"session_id": "s1", "prompt_submitted": False, "delivery": "failed",
                    "delivery_detail": "Claude is asking whether to add a directory", "since": "t1"}
        with patch.object(TermDeck, "call", classmethod(call)), \
                patch.object(TermDeck, "UNBLOCK_POLL_SECONDS", 0), \
                patch("agentoon.providers.Progress") as progress:
            result = await TermDeck.deliver_when_unblocked(None, Path("/tmp/task"), launched, "do the work")
        self.assertEqual(result["since"], "t2")
        self.assertEqual([tool for tool, _ in calls], ["session_status", "send_prompt", "session_status", "send_prompt"])
        self.assertTrue(all(args.get("text") == "do the work" for tool, args in calls if tool == "send_prompt"))
        self.assertIn("Waiting for you in terminal s1", progress.return_value.report_progress.call_args_list[0].args[0])

    async def test_a_session_that_ends_fails_loudly(self) -> None:
        from agentoon.providers import TermDeck

        async def call(cls, client, tool, **arguments):
            return {"running": False}

        with patch.object(TermDeck, "call", classmethod(call)), patch.object(TermDeck, "UNBLOCK_POLL_SECONDS", 0), \
                patch("agentoon.providers.Progress"):
            with self.assertRaisesRegex(RuntimeError, "ended before its first prompt"):
                await TermDeck.deliver_when_unblocked(None, Path("/tmp/task"), {"session_id": "s1"}, "x")

    async def test_reads_ride_out_a_server_restart(self) -> None:
        from agentoon.providers import TermDeck

        down = SimpleNamespace(is_error=True, content=[SimpleNamespace(
            text="Error executing tool session_status: cannot reach TermDeck at http://127.0.0.1:8550")])
        up = SimpleNamespace(is_error=False, structured_content={"running": True})
        client = SimpleNamespace(call_tool=AsyncMock(side_effect=[down, down, up]))
        with patch("agentoon.providers.asyncio.sleep", AsyncMock()):
            self.assertEqual(await TermDeck.call(client, "session_status", session_id="s1"), {"running": True})
        spawn = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(
            is_error=True, content=[SimpleNamespace(text="cannot reach TermDeck")])))
        with self.assertRaises(RuntimeError):
            await TermDeck.call(spawn, "spawn_agent")
        self.assertEqual(spawn.call_tool.await_count, 1)


if __name__ == "__main__":
    unittest.main()
