"""Light UI-polish controls: producers and mocked teardown; no workers or real signals."""
import copy
import signal
import unittest

from agents import Agents, COMPOSER_COMMAND_HELP
from agent_transcript import TablePager
from agent_view_settings import PROFILE_DEFAULTS
from test_relay132_ui import QueueUI


class AgentText(unittest.TestCase):
    def test_command_help_wraps_without_gaining_an_action_or_changing_copy(self):
        fixture = QueueUI()
        fixture.setUp()  # Agents.__new__ with an in-memory FakeCore; no conversation worker.
        fixture.agents.conversations = {}
        fixture.agents.has_settings = lambda resource: False
        fixture.agents.can_stop = lambda resource: False
        rows = fixture.agents.gear_panel(fixture.resource)['items']
        row = next(row for row in rows if row.get('text') == COMPOSER_COMMAND_HELP)
        self.assertEqual(row, {'type': 'text', 'style': 'dim', 'wrap': True, 'text': COMPOSER_COMMAND_HELP})
        self.assertIn('/command-name', row['text'])
        self.assertNotIn('command', row)

    def test_senders_all_is_display_only_and_keeps_exact_options_and_args(self):
        settings = dict(PROFILE_DEFAULTS, system='show', hidden_senders=[], summary=[])
        before = copy.deepcopy(settings)
        seen = {'alice': 'Alice', 'bob': 'Bob'}
        row = next(row for row in Agents.view_rows(None, 'r2', settings, seen)
                   if row.get('args', {}).get('set') == 'sender')
        self.assertEqual(row['text'], 'Senders: All')
        self.assertEqual(row['command'], 'agents.view')
        self.assertEqual(row['args'], {'resource': 'r2', 'set': 'sender'})
        self.assertEqual(row['options'], [{'label': 'shown: Alice', 'value': 'alice'},
                                          {'label': 'shown: Bob', 'value': 'bob'}])
        self.assertEqual(settings, before)
        settings['hidden_senders'] = ['alice']
        hidden = next(row for row in Agents.view_rows(None, 'r2', settings, seen)
                      if row.get('args', {}).get('set') == 'sender')
        self.assertEqual(hidden['text'], 'Senders: 1 hidden')
        self.assertEqual(hidden['options'][0], {'label': 'hidden: Alice', 'value': 'alice'})


class PagerLabels(unittest.TestCase):
    def test_compact_labels_keep_full_fallback_and_exact_actions(self):
        row = TablePager('r2', 'agents-r2').footer('feedback', 0, 1, 5, 'items', True, True)
        self.assertEqual(row['text'], '1–2 of 5 items')
        self.assertEqual([chip['text'] for chip in row['chips']], ['‹ Prev', '· 1–2 of 5 items ·', 'Next ›'])
        self.assertEqual([chip['short'] for chip in row['chips']], ['‹', '1–2/5', '›'])
        for index, direction in ((0, 'prev'), (2, 'next')):
            chip = row['chips'][index]
            self.assertEqual(chip['command'], 'agents.table_page')
            self.assertEqual(chip['args'], {'resource': 'r2', 'group': 'feedback',
                                           'direction': direction, 'view': 'agents-r2'})
        self.assertEqual([entry['args']['direction'] for entry in row['menu']], ['prev', 'next', 'latest'])
        self.assertFalse(any('short' in entry for entry in row['menu']))

    def test_disabled_edges_remain_inert_in_both_label_forms(self):
        row = TablePager('r2').footer('local', 3, 4, 5, 'messages', False, False)
        self.assertEqual([chip['short'] for chip in row['chips']], ['‹', '4–5/5', '›'])
        for chip in (row['chips'][0], row['chips'][2]):
            self.assertEqual(chip['style'], 'dim')
            self.assertNotIn('command', chip)
            self.assertNotIn('args', chip)
        self.assertEqual(row['menu'], [])


class CaptureFixtureControls(unittest.TestCase):
    def test_fixture_uses_real_shared_producer_rows_and_separate_draft_views(self):
        from fixtures.ui_polish_probe import panels
        values = panels()
        for width in (80, 40):
            meta = values[f'view/polish-meta-{width}']['items']
            self.assertEqual(meta[0]['text'], 'Senders: All')
            self.assertEqual(meta[-1]['text'], COMPOSER_COMMAND_HELP)
            self.assertTrue(meta[-1]['wrap'])
            self.assertEqual(meta[1]['type'], 'text', 'header children deliberately have no indentation')
            pager = meta[1]['children'][-1]
            self.assertEqual([row['short'] for row in pager['chips']], ['‹', '1–2/5', '›'])
            self.assertNotIn('command', pager['chips'][0])
            self.assertEqual(pager['chips'][-1]['args']['direction'], 'next')
            for name in ('above', 'below', 'small'):
                items = values[f'view/polish-{name}-{width}']['items']
                self.assertEqual(items[-1]['prefill'], 'keep')
                self.assertEqual(items[-1]['args']['scope'], 'MUST-NOT-SEND')
                self.assertTrue(any(row.get('essential') and row.get('id') == 'required' for row in items))

    def test_scene_uses_explicit_fixture_views_and_preserves_isolation_from_backends(self):
        from unittest import mock
        from e2e_ui_polish import PolishProof
        proof = object.__new__(PolishProof)
        proof.set_entries = mock.Mock()
        for width in (80, 40):
            view = proof.scene('above', width)
            layout = proof.set_entries.call_args.args[0]['layout/main']
            self.assertEqual(view, f'polish-above-{width}')
            self.assertEqual(layout['tabs'][0]['node'], {'view': view})
            self.assertTrue(layout['tabs'][0]['expanded'])
            self.assertEqual(layout['tabs'][0]['size'], {'cells': 20})


class OwnedBunStop(unittest.TestCase):
    def exercise(self, mode):
        from unittest import mock
        import e2e_ui_polish as harness
        member = {'pid': 42, 'birth': '1', 'state': 'S', 'group': 42, 'exe': '/bun'}
        captured = {'group': 42, 'home': '/private-ui', 'witnesses': [member]}
        state = {'gone': False, 'clock': 0.0}
        log, signals = [], []

        def members(group):
            self.assertEqual(group, 42)
            return [] if state['gone'] else [dict(member, birth='2' if mode == 'reused' else '1')]

        def send(group, sig):
            self.assertEqual(group, 42)
            signals.append(sig)
            if mode == 'term' or mode == 'kill' and sig == harness.signal.SIGKILL:
                state['gone'] = True

        def sleep(seconds):
            state['clock'] += seconds

        error = None
        with mock.patch.object(harness, 'ui_group_members', side_effect=members), \
             mock.patch.object(harness, 'ui_process_environment', return_value={b'HOME': b'/private-ui'}), \
             mock.patch.object(harness.os, 'getpgrp', return_value=99), \
             mock.patch.object(harness.os, 'killpg', side_effect=send), \
             mock.patch.object(harness.time, 'monotonic', side_effect=lambda: state['clock']), \
             mock.patch.object(harness.time, 'sleep', side_effect=sleep):
            try:
                harness.stop_owned_bun_group(captured, log, grace=.01, forced=.02)
            except AssertionError as failure:
                error = str(failure)
        return log[0]['owned_bun_stop'], signals, error

    def test_term_exit_is_proved_without_kill(self):
        report, signals, error = self.exercise('term')
        self.assertIsNone(error)
        self.assertEqual(signals, [signal.SIGTERM])
        self.assertFalse(report['kill_needed'])
        self.assertTrue(report['exit_proved'])

    def test_slow_exit_escalates_and_discloses_kill(self):
        report, signals, error = self.exercise('kill')
        self.assertIsNone(error)
        self.assertEqual(signals, [signal.SIGTERM, signal.SIGKILL])
        self.assertTrue(report['kill_needed'] and report['kill_sent'] and report['exit_proved'])

    def test_surviving_kill_remains_a_failure(self):
        report, signals, error = self.exercise('survivor')
        self.assertIn('survived bounded SIGKILL', error)
        self.assertEqual(signals, [signal.SIGTERM, signal.SIGKILL])
        self.assertTrue(report['kill_needed'])
        self.assertFalse(report['exit_proved'])

    def test_reused_group_never_receives_a_signal(self):
        report, signals, error = self.exercise('reused')
        self.assertIn('reused or unwitnessed', error)
        self.assertEqual(signals, [])
        self.assertFalse(report['exit_proved'])


if __name__ == '__main__':
    unittest.main()
