"""Offline links policy: fake workspace, private paths, mocked openers and reaper."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
from agent_fixture import FakeCore
from vqro_ext import VqroError

# links registers commands at import time. Never construct a real SDK connection.
BOOTSTRAP = FakeCore('links')
BOOTSTRAP.run = Mock()
with patch('vqro_ext.Extension', return_value=BOOTSTRAP):
    import links


class LinksUnitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='vqro-links-unit-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / 'src'
        self.folder.mkdir()
        self.file = self.folder / 'a spaced café;$(literal).rs'
        self.file.touch()
        self.core = FakeCore('links')
        self.core.resources['terminal'] = {'id': 'terminal', 'cwd': str(self.root)}
        self.core.vqro = Mock()
        self.core.vqro.call.return_value = {'client': {'focus': {'view': 'editor'}}}
        self.enterContext(patch.object(links, 'ext', self.core))
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root),
                                                'VISUAL': '', 'EDITOR': ''}))
        self.process = self.enterContext(patch.object(subprocess, 'Popen'))
        self.process.return_value.communicate.return_value = (b'', b'')
        self.process.return_value.returncode = 0
        self.thread = self.enterContext(patch.object(links.threading, 'Thread'))
        self.startfile = self.enterContext(patch.object(os, 'startfile', create=True))
        self.configure(opener=['literal opener', '--flag'], editor=['literal editor', '--flag'])

    def configure(self, **value):
        self.core.apply([{'op': 'set', 'key': links.SETTING, 'value': value}], 'fixture')

    def open(self, text, kind='path', **args):
        return links.open_link({'link': {'kind': kind, 'text': text}, **args})

    def assert_no_effect(self):
        self.process.assert_not_called()
        self.startfile.assert_not_called()
        self.core.vqro.call.assert_not_called()

    def test_registration_and_menu_conditions(self):
        self.assertIn('links.open', BOOTSTRAP.handlers)
        self.assertEqual(BOOTSTRAP.value('menu/links.open-url')['when'], {'link_kind': 'url'})
        self.assertEqual(BOOTSTRAP.value('menu/links.open-file')['when'], {'link_kind': 'path'})
        BOOTSTRAP.run.assert_called_once_with()

    def test_url_is_one_literal_argument_without_a_shell(self):
        target = 'https://example.org/café/λ?x=;&y=$(literal)&z=%PATH%'
        result = self.open(target, 'url')
        self.process.assert_called_once_with(['literal opener', '--flag', target],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
        self.assertEqual(result, {'opened': target, 'with': 'literal opener'})
        self.core.vqro.call.assert_not_called()
        self.startfile.assert_not_called()

    def test_context_link_and_explicit_link_precedence(self):
        with patch.object(links, 'opener', return_value={'ok': True}) as opener:
            context = {'link': {'kind': 'url', 'text': 'https://example.org/context'}}
            self.assertEqual(links.open_link({'context': context}), {'ok': True})
            self.open('https://example.org/explicit', 'url', context=context)
        self.assertEqual([call.args[0] for call in opener.call_args_list],
                         ['https://example.org/context', 'https://example.org/explicit'])

    def test_malformed_links_refuse_without_effects(self):
        for link in (None, [], 'url', {}, {'kind': 'other', 'text': 'x'},
                     {'kind': 'url', 'text': ''}, {'kind': 'path', 'text': 1}):
            with self.subTest(link=link), self.assertRaises(VqroError) as error:
                links.open_link({'link': link})
            self.assertEqual(error.exception.kind, 'invalid')
        self.assert_no_effect()

    def test_unknown_opener_refuses_before_any_resolution_or_effect(self):
        for value in ('editor', 'unknown', '', None, False, [], {}):
            with self.subTest(value=value), patch.object(links, 'resolve') as resolve:
                with self.assertRaises(VqroError) as error:
                    self.open(str(self.file), **{'with': value})
                self.assertEqual(error.exception.kind, 'invalid')
                resolve.assert_not_called()
        self.assert_no_effect()

    def test_relative_file_delegates_one_split_with_line_and_literal_argv(self):
        context = {'resource': 'terminal', 'path': [0], 'layout': 'main'}
        link = {'kind': 'path', 'text': str(self.file.relative_to(self.root)), 'line': 12, 'column': 5}
        result = links.open_link({'link': link, 'context': context})
        self.core.vqro.call.assert_called_once_with('command.invoke', {'name': 'panes.split', 'args': {
            'dir': 'right', 'argv': ['literal editor', '--flag', '+12', str(self.file)],
            'cwd': str(self.folder), 'context': context}})
        self.assertEqual(result, {'client': {'focus': {'view': 'editor'}}})
        self.process.assert_not_called()

    def test_nonpositive_or_noninteger_line_is_omitted(self):
        for line in (None, 0, -1, '12', 1.5):
            with self.subTest(line=line):
                links.open_link({'link': {'kind': 'path', 'text': str(self.file), 'line': line}, 'context': {'path': [0]}})
                args = self.core.vqro.call.call_args.args[1]['args']
                self.assertEqual(args['argv'], ['literal editor', '--flag', str(self.file)])

    def test_file_default_requires_pane_without_effect(self):
        with self.assertRaises(VqroError) as error:
            self.open(str(self.file))
        self.assertEqual(error.exception.kind, 'invalid')
        self.assert_no_effect()

    def test_system_file_and_directory_need_no_pane(self):
        for target in (self.file, self.folder):
            with self.subTest(target=target), patch.object(links, 'opener', return_value={'opened': str(target)}) as opener:
                self.assertEqual(self.open(str(target), **{'with': 'system'}), {'opened': str(target)})
                opener.assert_called_once_with(str(target))
        self.core.vqro.call.assert_not_called()

    def test_directory_default_uses_opener_not_editor(self):
        with patch.object(links, 'opener') as opener:
            self.open('src', context={'resource': 'terminal'})
        opener.assert_called_once_with(str(self.folder))
        self.core.vqro.call.assert_not_called()

    def test_missing_path_never_opens_or_changes_workspace(self):
        before = self.core.entries.copy()
        for options in ({}, {'with': 'system'}):
            with self.subTest(options=options), self.assertRaises(VqroError) as error:
                self.open('missing', context={'resource': 'terminal', 'path': [0]}, **options)
            self.assertEqual(error.exception.kind, 'not_found')
        self.assertEqual(self.core.entries, before)
        self.assert_no_effect()

    def test_relative_resolution_prefers_resource_then_layout_then_private_home(self):
        self.core.apply([{'op': 'set', 'key': 'doc/layout/main', 'value': {'cwd': str(self.folder)}}], 'fixture')
        self.assertEqual(links.resolve('a/../file', {'resource': 'terminal'}, {}), str(self.root / 'file'))
        self.assertEqual(links.resolve('file', {}, {'context': {'layout': 'main'}}), str(self.folder / 'file'))
        self.assertEqual(links.resolve('file', {}, {}), str(self.root / 'file'))
        self.assertEqual(links.resolve('~/file', {}, {}), str(self.root / 'file'))
        self.assertEqual(links.resolve(str(self.file), {}, {}), str(self.file))

    def test_invalid_settings_fall_back_to_platform_opener(self):
        for value in (None, [], [''], [3], 'opener'):
            with self.subTest(value=value), patch.object(sys, 'platform', 'linux'):
                self.configure(opener=value)
                self.open('https://example.org', 'url')
                self.assertEqual(self.process.call_args.args[0], ['xdg-open', 'https://example.org'])

    def test_macos_default_opener(self):
        self.configure()
        with patch.object(sys, 'platform', 'darwin'):
            self.open('https://example.org', 'url')
        self.assertEqual(self.process.call_args.args[0], ['open', 'https://example.org'])

    def test_windows_default_uses_literal_startfile_without_process_or_reaper(self):
        self.configure()
        target = 'https://example.org/café&a=%PATH%'
        with patch.object(sys, 'platform', 'win32'):
            self.assertEqual(self.open(target, 'url'), {'opened': target, 'with': 'startfile'})
        self.startfile.assert_called_once_with(target)
        self.process.assert_not_called()
        self.thread.assert_not_called()

    def test_windows_startfile_failure_is_unavailable(self):
        self.configure()
        self.startfile.side_effect = OSError(2, 'no association')
        with patch.object(sys, 'platform', 'win32'), self.assertRaises(VqroError) as error:
            self.open('https://example.org', 'url')
        self.assertEqual(error.exception.kind, 'unavailable')
        self.assertIn('doc/settings/links.opener', str(error.exception))
        self.process.assert_not_called()

    def test_windows_configured_opener_does_not_fall_back_to_startfile(self):
        with patch.object(sys, 'platform', 'win32'):
            self.open('https://example.org', 'url')
        self.assertEqual(self.process.call_args.args[0], ['literal opener', '--flag', 'https://example.org'])
        self.startfile.assert_not_called()

    def test_editor_precedence_and_quoted_environment_are_literal(self):
        with patch.dict(os.environ, {'VISUAL': 'visual --flag', 'EDITOR': 'other'}):
            self.assertEqual(links.editor(), ['literal editor', '--flag'])
            self.configure()
            self.assertEqual(links.editor(), ['visual', '--flag'])
        with patch.dict(os.environ, {'VISUAL': '', 'EDITOR': '"spaced editor" --literal'}):
            self.assertEqual(links.editor(), ['spaced editor', '--literal'])
        self.assertEqual(links.editor(), ['vi'])

    def test_failed_process_start_reports_unavailable_without_reaper_or_retry(self):
        self.process.side_effect = OSError(2, 'missing')
        with self.assertRaises(VqroError) as error:
            self.open('https://example.org', 'url')
        self.assertEqual(error.exception.kind, 'unavailable')
        self.assertIn('doc/settings/links.opener', str(error.exception))
        self.assertEqual(self.process.call_count, 1)
        self.thread.assert_not_called()
        self.startfile.assert_not_called()

    def test_reaper_reports_bounded_last_error_line_after_receipt_without_replay(self):
        self.process.return_value.returncode = 1
        self.process.return_value.communicate.return_value = (b'', b'first\n' + b'x' * 300 + b'\xff\n')
        result = self.open('https://example.org', 'url')
        self.assertEqual(result['opened'], 'https://example.org')
        self.assertEqual(self.core.notices, [])
        self.thread.call_args.kwargs['target']()
        self.process.return_value.communicate.assert_called_once_with()
        self.assertEqual(self.core.notices, [('literal opener could not open https://example.org: ' + 'x' * 200, 'error')])
        self.assertTrue(self.thread.call_args.kwargs['daemon'])
        self.thread.return_value.start.assert_called_once_with()
        self.assertEqual(self.process.call_count, 1)

    def test_reaper_uses_exit_when_stderr_empty_and_success_has_no_notice(self):
        self.process.return_value.returncode = 7
        self.open('https://example.org', 'url')
        self.thread.call_args.kwargs['target']()
        self.assertIn('exit 7', self.core.notices[-1][0])
        self.core.notices.clear()
        self.process.return_value.returncode = 0
        self.open('https://example.org', 'url')
        self.thread.call_args.kwargs['target']()
        self.assertEqual(self.core.notices, [])


if __name__ == '__main__':
    unittest.main()
