"""Log reader/commands against private files and a fake core; no polling thread."""
import copy
import importlib
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import vqro_ext as sdk
from agent_fixture import FakeCore


class LogsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vqro-logs-unit-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ext = FakeCore('logs')
        self.ext.info = {'state_dir': str(self.root)}
        self.ext.entries['extension/sample'] = {'version': 1, 'value': {}}
        self.ext.run = Mock()
        sys.modules.pop('logs', None)
        start = Mock()
        class PollerThread(threading.Thread):
            def start(poller):
                start()
        def logs_extension(*args, **kwargs):
            # Extension is constructed after logs imports threading, before its
            # poller is created. Replace only that module's binding; never the
            # process-global Thread.start used by other tests' workers.
            module = sys.modules['logs']
            module.threading = types.SimpleNamespace(**{**vars(threading), 'Thread': PollerThread})
            return self.ext
        with patch.object(sdk, 'Extension', side_effect=logs_extension):
            self.mod = importlib.import_module('logs')
        self.assertEqual(Path(self.mod.__file__).resolve(), (EXT / 'logs.py').resolve())
        start.assert_called_once()
        self.ext.run.assert_called_once()

    def log(self, data, suffix=''):
        path = self.root / ('ext-sample.log' + suffix)
        path.write_bytes(data)
        return path

    def test_startup_contributes_generic_tail_and_fallback_only(self):
        self.assertEqual(self.ext.value('view/logs.tail')['fallback'], 'logs.rows')
        self.assertEqual(self.ext.value('view/logs.rows')['kind'], 'panel')
        self.assertEqual(set(self.ext.handlers), {'logs.open', 'logs.show', 'logs.refresh'})
        self.assertEqual(self.mod.state['name'], 'sample')
        self.assertFalse(self.ext.calls)

    def test_tail_missing_and_unreadable_files_are_empty(self):
        self.assertEqual(self.mod.tail('sample'), [])
        with patch('builtins.open', side_effect=PermissionError('private refusal')):
            self.assertEqual(self.mod.tail('sample'), [])

    def test_tail_combines_rotation_before_current(self):
        self.log(b'old one\nold two\n', '.1')
        self.log(b'new one\n')
        self.assertEqual(self.mod.tail('sample'), ['old one', 'old two', 'new one'])

    def test_tail_rotation_still_works_without_current(self):
        self.log(b'rotated only\n', '.1')
        self.assertEqual(self.mod.tail('sample'), ['rotated only'])

    def test_tail_is_bounded_by_bytes_lines_and_characters(self):
        self.log(b'x' * (self.mod.READ_BYTES * 2))
        lines = self.mod.tail('sample')
        self.assertEqual(len(lines), 1)
        self.assertLessEqual(len(lines[0]), self.mod.LINE_CHARS)
        data = ''.join(f'line {n}\n' for n in range(self.mod.MAX_LINES + 20)).encode()
        self.log(data)
        lines = self.mod.tail('sample')
        self.assertEqual(len(lines), self.mod.MAX_LINES)
        self.assertEqual((lines[0], lines[-1]), ('line 20', f'line {self.mod.MAX_LINES + 19}'))

    def test_full_current_tail_does_not_read_rotation(self):
        path = self.log(b'current\n' * self.mod.MAX_LINES)
        real_open = open
        calls = []
        def read(path, *args, **kwargs):
            calls.append(path)
            return real_open(path, *args, **kwargs)
        with patch('builtins.open', side_effect=read):
            self.mod.tail('sample')
        self.assertEqual(calls, [str(path)])

    def test_external_bytes_are_utf8_replaced_ansi_stripped_and_tabs_expanded(self):
        self.log(b'\x1b[31mERROR\x1b[0m\tbad\xff\x1b]0;title\x07\n')
        self.assertEqual(self.mod.tail('sample'), ['ERROR    bad\ufffd'])

    def test_styles_prioritize_errors_and_are_semantic(self):
        for line, expected in [('plain', None), ('Retrying soon', 'warn'), ('ERROR and warn', 'error'),
                               ('Traceback', 'error'), ('degraded', 'warn'), ('TIMEOUT', 'warn')]:
            with self.subTest(line=line):
                self.assertEqual(self.mod.style(line), expected)

    def test_content_follows_and_keeps_blank_rows_focusable(self):
        self.log(b'warn one\n\nerror two\n')
        panel = self.mod.content()
        self.assertTrue(panel['follow'])
        rows = panel['items'][1:]
        self.assertEqual([r['text'] for r in rows], ['warn one', ' ', 'error two'])
        self.assertEqual([r.get('style') for r in rows], ['warn', None, 'error'])
        self.assertTrue(all(r['focusable'] for r in rows))
        self.assertEqual(panel['toolbar'][0]['options'], [{'label': 'sample', 'value': 'sample'}])

    def test_content_has_honest_empty_missing_directory_and_unselected_states(self):
        self.assertIn('No log lines yet', self.mod.content()['items'][1]['text'])
        self.mod.state['name'] = None
        self.assertEqual(self.mod.content()['items'][0]['text'], 'Choose an extension.')
        self.ext.info.clear()
        self.assertIsNone(self.mod.log_path('sample'))
        self.assertIn('no state directory', self.mod.content()['items'][0]['text'])

    def test_open_and_switch_admit_only_declared_names_before_reading(self):
        before = copy.deepcopy(self.mod.state)
        with patch.object(self.mod, 'tail', side_effect=AssertionError('must not read')):
            for command, args in [('logs.open', {'name': '../other'}), ('logs.show', {'value': 'unknown'})]:
                with self.subTest(command=command), self.assertRaises(sdk.VqroError):
                    self.ext.handlers[command](args)
        self.assertEqual(self.mod.state, before)

    def test_open_popup_and_show_use_monotonic_active_deadline(self):
        self.ext.entries['extension/other'] = {'value': {}}
        with patch.object(self.mod.time, 'monotonic', return_value=10):
            result = self.ext.handlers['logs.open']({'value': 'sample'})
            self.assertEqual(result['client']['popup']['view'], 'logs.tail')
            self.assertEqual(self.mod.state['until'], 10 + self.mod.ACTIVE_SECONDS)
            self.ext.handlers['logs.show']({'name': 'other'})
        self.assertEqual(self.mod.state['name'], 'other')
        self.assertEqual(self.ext.live['logs.rows']['title'], 'Log: other')

    def test_publish_unchanged_stamp_is_noop_but_force_rereads(self):
        self.log(b'one\n')
        self.mod.publish()
        with patch.object(self.ext, 'publish') as publish:
            self.mod.publish()
            publish.assert_not_called()
            self.mod.publish(force=True)
            publish.assert_called_once()

    def test_refresh_reloads_even_when_file_stamp_is_unchanged(self):
        with patch.object(self.mod, 'publish') as publish, patch.object(self.mod.time, 'monotonic', return_value=50):
            self.ext.handlers['logs.refresh']({})
        publish.assert_called_once_with(force=True)
        self.assertEqual(self.mod.state['until'], 50 + self.mod.ACTIVE_SECONDS)

    def test_entry_loss_reselects_declared_name_without_stale_file(self):
        self.ext.entries['extension/other'] = {'value': {}}
        self.ext.entries.pop('extension/sample')
        self.mod.publish(force=True)
        self.assertEqual(self.mod.state['name'], 'other')
        self.ext.entries.pop('extension/other')
        self.mod.publish(force=True)
        self.assertIsNone(self.mod.state['name'])

    def test_only_extension_changes_or_missed_events_force_publication(self):
        with patch.object(self.mod, 'publish') as publish:
            self.ext.listener('entries', {'changes': [{'key': 'doc/unrelated'}]})
            self.ext.listener('resource', {})
            publish.assert_not_called()
            self.ext.listener('entries', {'changes': [{'key': 'extension/sample'}]})
            self.ext.listener('missed', {})
        self.assertEqual(publish.call_count, 2)
        self.assertTrue(all(call.kwargs == {'force': True} for call in publish.call_args_list))

    def test_activity_comes_from_deadline_or_visible_layout_not_other_entries(self):
        self.mod.state['until'] = 10
        with patch.object(self.mod.time, 'monotonic', return_value=9):
            self.assertTrue(self.mod.active())
        with patch.object(self.mod.time, 'monotonic', return_value=11):
            self.assertFalse(self.mod.active())
            self.ext.entries['doc/unrelated'] = {'value': {'view': 'logs.tail'}}
            self.assertFalse(self.mod.active())
            self.ext.entries['layout/main'] = {'value': {'view': 'logs.rows'}}
            self.assertTrue(self.mod.active())


if __name__ == '__main__':
    unittest.main()
