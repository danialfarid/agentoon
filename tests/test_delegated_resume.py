import argparse
import asyncio
import fcntl
import hashlib
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from agentoon.cli import CommandLine
from agentoon.config import Route
from agentoon.providers import TermDeck
from agentoon.runner import Runner
from agentoon.workspace import Step, Workspace


class DelegatedResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(dir='/Volumes/T1/data/trash')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        Workspace.initialize(self.root, legacy_tasks=True)
        package = self.root / 'example'
        package.mkdir()
        (package / 'knowledge.md').write_text('fixture domain')
        parent = self.root / 'tasks' / 'parent'
        parent.mkdir()
        (parent / 'task.md').write_text('parent')
        self.task = parent / 'worker'
        self.task.mkdir()
        (self.task / 'task.md').write_text('goal')
        (self.task / 'agentoon.toml').write_text('kind = "domain"\npackages = ["example"]\n')
        (self.task / '.delegate.json').write_text(json.dumps({'write': True, 'full_access': False}))
        self.project = Workspace(self.root)
        self.route = Route(provider='claude', name='claude-opus-5-5', effort='high')
        self.options = argparse.Namespace(write=True, debug=False)
        self.calls = []
        self.client = MagicMock()
        self.client.__aenter__ = AsyncMock(return_value=self.client)
        self.client.__aexit__ = AsyncMock(return_value=None)
        self.client_patch = patch.object(TermDeck, 'client', return_value=self.client)
        self.client_mock = self.client_patch.start()
        self.addCleanup(self.client_patch.stop)
        self.call_patch = patch.object(TermDeck, 'call', side_effect=self.call)
        self.call_mock = self.call_patch.start()
        self.addCleanup(self.call_patch.stop)
        self.receipt(self.task)

    async def call(self, client: object, tool: str, **kwargs: object) -> dict[str, object]:
        self.calls.append(tool)
        if tool == 'get_session':
            return {'agent_session_id': 'provider-id'}
        if tool == 'close_session':
            return {}
        raise AssertionError(tool)

    def receipt(self, state: Path) -> None:
        relative = str((state / '.plan.json.reply').relative_to(self.task))
        receipt = {'session_id': 'worker-terminal', 'since': '2026-12-17T03:46:20.926Z~35fc8e897145',
                   'route': self.route.model_dump(), 'completion': {'version': 1, 'request': 'a' * 32,
                   'owner': 'parent/worker', 'reply': relative, 'first': True, 'final': False,
                   'write': True, 'termdeck_port': 8550}}
        (state / '.termdeck.json').write_text(json.dumps(receipt))
        text = json.dumps({'answer': 'fixture result'})
        (state / '.plan.json.reply').write_text(text)
        (state / '.plan.json.accepted.json').write_text(json.dumps({'request': 'a' * 32,
                                                                   'sha256': hashlib.sha256(text.encode()).hexdigest()}))

    def resume(self) -> None:
        with redirect_stdout(StringIO()):
            asyncio.run(CommandLine.resume_delegated(self.project, self.task, self.options))

    def test_pending_root_reattaches_without_spawn(self) -> None:
        self.resume()
        self.assertEqual(self.calls, ['get_session', 'close_session'])
        self.assertEqual(self.client_mock.call_args.args[0], 8550)
        self.assertEqual(json.loads((self.task / 'result.json').read_text())['answer'], 'fixture result')
        self.assertFalse((self.task / '.termdeck.json').exists())
        self.assertFalse((self.task / '.run.json').exists())

    def test_pending_turn_reattaches(self) -> None:
        self.resume()
        turn = self.task / '.turns' / 'abc'
        turn.mkdir(parents=True)
        (turn / 'task.md').write_text('follow up')
        self.receipt(turn)
        self.calls.clear()
        self.resume()
        self.assertEqual(self.calls, ['get_session', 'close_session'])
        self.assertTrue((turn / 'result.json').is_file())
        self.assertFalse((turn / '.termdeck.json').exists())
        self.assertFalse((self.task / '.run.json').exists())

    def test_validation_before_termdeck_calls(self) -> None:
        self.options.write = False
        with self.assertRaisesRegex(ValueError, 'original write'):
            self.resume()
        self.options.write = True
        self.options.debug = True
        with self.assertRaisesRegex(ValueError, 'without --debug'):
            self.resume()
        self.options.debug = False
        (self.task / '.termdeck.json').unlink()
        with self.assertRaisesRegex(ValueError, 'No live worker receipt'):
            self.resume()
        for name in ('a', 'b'):
            turn = self.task / '.turns' / name
            turn.mkdir(parents=True)
            self.receipt(turn)
        with self.assertRaisesRegex(ValueError, 'Multiple pending worker turns'):
            self.resume()
        self.assertEqual(self.calls, [])
        self.client_mock.assert_not_called()

    def test_missing_port_and_stopped_worker(self) -> None:
        path = self.task / '.termdeck.json'
        receipt = json.loads(path.read_text())
        receipt['completion']['termdeck_port'] = None
        path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, 'TermDeck port'):
            self.resume()
        self.client_mock.assert_not_called()
        receipt['completion']['termdeck_port'] = 8550
        path.write_text(json.dumps(receipt))
        (self.task / '.plan.json.reply').unlink()
        self.call_mock.side_effect = AsyncMock(return_value={'running': False})
        with self.assertRaisesRegex(RuntimeError, 'Inspect TermDeck session'):
            self.resume()
        self.assertEqual(self.call_mock.await_args.args[1], 'session_status')
        self.assertTrue(path.is_file())

    def test_lock_refuses_second_watcher(self) -> None:
        with (self.task / '.watch.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, 'already waiting'):
                self.resume()
        self.assertEqual(self.calls, [])
        self.client_mock.assert_not_called()

    def test_missing_delegation_settings_and_follow_up_guard(self) -> None:
        (self.task / '.delegate.json').unlink()
        options = argparse.Namespace(root=self.root, action='resume', name='parent/worker', write=True, debug=False)
        with self.assertRaisesRegex(ValueError, 'No saved run settings'):
            CommandLine.execute(options)
        with self.assertRaisesRegex(ValueError, 'still running; reattach with agentoon resume first'):
            self.project.resolve_follow_up(self.task.parent, Step(follow_up='worker', goal='again'))
        self.assertEqual(self.calls, [])

    def test_direct_resume_settings_remain_unchanged(self) -> None:
        (self.task / '.run.json').write_text(json.dumps({'write': True, 'debug': False, 'backend': self.project.backend}))
        runner = Runner(self.project, write=True)
        with patch.object(runner, 'validate_checkpoints') as validate, patch.object(runner, 'solve_steps', new_callable=AsyncMock) as solve:
            asyncio.run(runner.run(self.task, 'resume'))
        validate.assert_called_once_with(self.task, self.task)
        solve.assert_awaited_once_with(self.task, self.task)
