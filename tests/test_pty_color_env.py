import os
import unittest
from unittest.mock import patch

from termdeck.config import TermdeckConfig
from termdeck.pty_process import PtyProcess


class PtyColorEnvironmentTest(unittest.TestCase):
    def test_inherited_color_suppression_is_removed(self) -> None:
        environment = {"NO_COLOR": "1", "FORCE_COLOR": "0", "CLICOLOR": "0", "CLICOLOR_FORCE": "0",
                       "TERM": "dumb", "COLORTERM": ""}
        with patch.dict(os.environ, environment, clear=True):
            child = PtyProcess._build_child_env()
        for key in TermdeckConfig.INHERITED_COLOR_SUPPRESSION_ENV_KEYS:
            self.assertNotIn(key, child)
        self.assertEqual(child["TERM"], "xterm-256color")
        self.assertEqual(child["COLORTERM"], "truecolor")

    def test_explicit_child_color_override_is_preserved(self) -> None:
        with patch.dict(os.environ, {"FORCE_COLOR": "0"}, clear=True):
            child = PtyProcess._build_child_env({"FORCE_COLOR": "1"})
        self.assertEqual(child["FORCE_COLOR"], "1")
