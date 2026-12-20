import asyncio
import shlex
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from agentoon.code_tools import CodeTools
from agentoon.completion import Completion
from agentoon.config import Choice, Config, Route, Tools
from agentoon.labels import TaskLabel
from agentoon.providers import Providers, TermDeck
from agentoon.runner import Runner
from agentoon.workspace import Context, Workspace


class LookupToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix='lookup-')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / 'project'
        self.root.mkdir()
        Workspace.initialize(self.root)
        config = self.root / 'agentoon.toml'
        config.write_text(config.read_text().replace('[tools]', '[tools]\nsibling_sources = ["sibling", "linked"]'))
        self.sibling = self.base / 'sibling'
        self.sibling.mkdir()
        (self.sibling / 'sentinel').write_text('sibling evidence', encoding='utf-8')
        (self.base / 'linked').symlink_to(self.sibling, target_is_directory=True)
        self.task = self.root / 'tasks' / 'lookup'
        self.task.mkdir(parents=True)
        (self.task / 'task.md').write_text('inspect', encoding='utf-8')
        self.workspace = Workspace(self.root)

    def context(self, kind: str, package: str = '.') -> Context:
        return Context(kind=kind, choice=Choice(), packages=[package], memory='', goal='inspect')

    def test_legacy_setting_only_is_discarded(self) -> None:
        for value in (True, False, None):
            source = {} if value is None else {'serena': value}
            original = source.copy()
            tools = Tools.model_validate(source)
            self.assertEqual(source, original)
            self.assertEqual(tools, Tools())
            self.assertEqual(Config.model_validate({**self.workspace.config.model_dump(), 'tools': source}).tools, Tools())
            self.assertEqual(CodeTools(self.root, tools, False, False).arguments('codex'), [])
        with self.assertRaises(ValidationError):
            Tools.model_validate({'serena': True, 'unexpected': True})

    def test_native_permissions_and_sibling_validation(self) -> None:
        for kind in ('domain', 'code'):
            for package in ('.', '@sibling'):
                runner = Runner(self.workspace, write=kind == 'domain', debug=kind == 'domain')
                context = self.context(kind, package)
                tools = runner.code_tools(context, self.task)
                self.assertFalse(tools.mcp_only)
                if kind == 'domain':
                    self.assertNotIn('mcp-debugger', tools.servers)
                    self.assertNotIn('--write', tools.servers['agentoon_ops']['args'])
                if package.startswith('@'):
                    self.assertIn(str(self.sibling), runner.context_prefix(self.task, context))
                    self.assertEqual((self.sibling / 'sentinel').read_text(), 'sibling evidence')
                for provider in ('codex', 'claude'):
                    route = Route(provider=provider, name='local-model', effort='high')
                    args = Providers.command(route, False, tools)
                    self.assertNotIn('serena', ' '.join(args).lower())
                    if provider == 'codex':
                        self.assertIn('read-only', args)
                        self.assertNotIn('shell_tool', args)
                        self.assertIn('approval_policy="never"', args)
                        self.assertNotIn('--add-dir', args)
                    else:
                        self.assertIn('dontAsk', args)
                        self.assertIn('Read,Grep,Glob', args)
                        self.assertEqual('--add-dir' in args, package.startswith('@'))
                        if package.startswith('@'):
                            self.assertEqual(args[args.index('--add-dir') + 1], str(self.sibling.resolve()))
        for name in ('@unlisted', '@linked'):
            with self.assertRaises(ValueError):
                Runner(self.workspace).code_tools(self.context('domain', name), self.task)

    def test_restricted_and_writable_tools(self) -> None:
        runner = Runner(self.workspace, write=True, debug=True)
        runner.project.config.tools.debugger = [sys.executable]
        for kind in ('task', 'ops', 'reader'):
            tools = runner.code_tools(self.context(kind), self.task)
            self.assertTrue(tools.mcp_only)
            self.assertNotIn('shell_tool', Providers.arguments(Route(provider='codex', name='x', effort='high'), False, tools))
            claude = Providers.arguments(Route(provider='claude', name='x', effort='high'), False, tools)
            self.assertEqual(claude[claude.index('--tools') + 1], '')
        tools = runner.code_tools(self.context('code', '@sibling'), self.task)
        self.assertIn('mcp-debugger', tools.servers)
        for provider in ('codex', 'claude'):
            args = Providers.command(Route(provider=provider, name='x', effort='high'), True, tools)
            self.assertEqual(args[args.index('--add-dir') + 1], str(self.sibling))
            self.assertNotIn('approval_policy="never"', args)
            if provider == 'claude':
                self.assertIn('Read,Grep,Glob,Edit,Write,Bash', args)

    def test_termdeck_actual_spawn_arguments(self) -> None:
        @asynccontextmanager
        async def client(*args, **kwargs):
            yield object()

        async def stop(*args, **kwargs):
            raise RuntimeError('captured spawn')

        for provider in ('codex', 'claude'):
            for package in ('.', '@sibling'):
                deck = Mock(port=1234, full_access=True)
                runner = Runner(self.workspace, write=True, debug=True, deck=deck)
                context = self.context('domain', package)
                binding = Completion(version=1, request='a' * 32, owner='lookup', reply='.plan.json.reply',
                                     first=True, final=False, write=False)
                tools = runner.code_tools(context, self.task, binding)
                self.assertNotIn('mcp-debugger', tools.servers)
                self.assertNotIn('--write', tools.servers['agentoon_ops']['args'])
                route = Route(provider=provider, name='local-model', effort='high')
                spawn = AsyncMock(return_value={'session_id': 's', 'since': 'now'})
                with patch.object(TermDeck, 'client', client), patch.object(TermDeck, 'call', spawn), \
                        patch.object(TermDeck, 'interactive_result', stop):
                    with self.assertRaisesRegex(RuntimeError, 'captured spawn'):
                        asyncio.run(TermDeck.run(self.root, self.task, route, 'inspect', False,
                                    self.task / '.plan.json.reply', tools, label=TaskLabel('test', 'inspect'),
                                    kind='domain', completion=binding))
                kwargs = spawn.await_args.kwargs
                self.assertEqual(kwargs['cwd'], str(self.root))
                self.assertEqual(kwargs['permission'], 'read-only' if provider == 'codex' else 'dont-ask')
                args = shlex.split(kwargs['additional_args'])
                self.assertNotIn('--ignore-user-config', args)
                self.assertIn('--completion', ' '.join(args))
                if provider == 'codex':
                    self.assertIn('approval_policy="never"', args)
                    self.assertIn('mcp_servers.agentoon_ops.tools.finish_work.approval_mode="approve"', args)
                    self.assertNotIn('--add-dir', args)
                else:
                    self.assertIn('Read,Grep,Glob', args)
                    self.assertEqual('--add-dir' in args, package.startswith('@'))
                    if package.startswith('@'):
                        self.assertEqual(args[args.index('--add-dir') + 1], str(self.sibling.resolve()))
                (self.task / '.termdeck.json').unlink()


if __name__ == '__main__':
    unittest.main()
