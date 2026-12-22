"""relay-119: explicit history markers, not warning style, define submit context."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import test_agent_pane as source


class HistoryContext(unittest.TestCase):
    def setUp(self):
        self.fixture = source.AgentPane()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.core, self.app = self.fixture.core, self.fixture.agents
        self.resource = self.core.resources['r2']
        self.fixture.make_v0()
        self.values = {('message', 'reply'): {'position': 1, 'role': 'assistant',
                       'content': source.text('Retained reply'), 'final': True}}
        self.fixture.feed(source.snapshot(self.values))

    def panel(self):
        return self.app.panel(self.resource)

    def with_conversation(self, rows):
        with patch.object(self.app, 'conversation_rows', return_value=copy.deepcopy(rows)):
            return self.panel()

    def test_timeline_warn_and_error_keep_explicit_history_group_not_essential(self):
        for severity, style in [('warn', 'warn'), ('error', 'error')]:
            with self.subTest(severity=severity):
                values = copy.deepcopy(self.values)
                values['notice', 'record'] = {'position': 2, 'text': 'Native retained notice', 'severity': severity}
                self.fixture.feed(source.snapshot(values))
                row = next(row for row in self.panel()['items'] if row.get('id') == 'e:notice:record')
                self.assertEqual(row['style'], style)
                self.assertEqual(row.get('group'), 'agent-output')
                self.assertFalse(row.get('essential'), row)
                self.assertNotEqual(row.get('compact'), 'omit', 'history warnings retain compact safety')

    def test_live_native_protocol_notice_is_explicit_history_not_a_state_note(self):
        conversation = self.app.conversations['r2']
        conversation.notices = [('2026-12-22T12:00:00Z', {'severity': 'warn',
            'text': 'One native Pi record (1138375 bytes) was omitted. No input was replayed.'})]
        row = next(row for row in self.panel()['items'] if 'One native Pi record' in row.get('text', ''))
        self.assertEqual(row.get('group'), 'agent-output')
        self.assertFalse(row.get('essential'), row)
        self.assertEqual(row['style'], 'warn')

    def test_unclassified_and_explicit_essential_warnings_fail_safe(self):
        for row in [
            {'id': 'unknown', 'style': 'warn', 'text': 'One native Pi record was omitted'},
            {'id': 'unknown-error', 'style': 'error', 'text': 'Retained output'},
            {'id': 'explicit', 'style': 'warn', 'text': 'Explicit context', 'essential': True, 'group': 'agent-output'},
        ]:
            with self.subTest(row=row['id']):
                actual = next(item for item in self.with_conversation([row])['items'] if item.get('id') == row['id'])
                self.assertTrue(actual.get('essential'), actual)
                self.assertNotIn('group', actual)

    def test_current_pre_submit_warning_shapes_remain_required(self):
        cases = {
            'relay202-stale-notice': 'This pane still shows the old agent; finish rebinding before sending.',
            'compose-refusal': 'Not sent: Pi was still starting. No input was replayed.',
            'incompatible': 'Incompatible bridge; controls are unavailable.',
            'updates': 'Conversation updates are not confirmed. Refresh history to reconnect.',
            'inventory': 'Some agent controls are unavailable because their details did not fit.',
        }
        for key, text in cases.items():
            with self.subTest(key=key):
                row = {'id': key, 'type': 'text', 'style': 'warn', 'text': text}
                actual = next(item for item in self.with_conversation([row])['items'] if item.get('id') == key)
                self.assertTrue(actual.get('essential'), actual)
                self.assertNotIn('group', actual)

    def test_relay112_detection_reference_shape_is_not_reclassified(self):
        # ecb20dc3 agent_saved_session.rows(), copied shape only; no detection code imported/merged.
        row = {'id': 'saved-session-change', 'style': 'dim', 'expanded': False,
               'text': 'Saved session changed; this Pi has not loaded saved records',
               'actions': [{'text': 'Restart agent…', 'command': 'agents.restart', 'args': {'resource': 'r2'}}],
               'children': [{'type': 'text', 'style': 'dim',
                             'text': 'New input is fenced until guarded Restart. A bounded observation does not identify a writer.'}]}
        actual = next(item for item in self.with_conversation([row])['items'] if item.get('id') == row['id'])
        self.assertEqual(actual, row)
        self.assertFalse(actual.get('essential'), 'the native fence is not an invented presentation flag')

    def test_relay105_and_202_optional_status_chips_keep_current_metadata(self):
        for key in ['relay105-status', 'relay202-stale-status']:
            with self.subTest(key=key):
                row = {'id': key, 'type': 'text', 'style': 'warn', 'display_hint': 'status',
                       'text': 'Current status', 'group': 'agent-output', 'essential': True}
                actual = next(item for item in self.with_conversation([row])['items'] if item.get('id') == key)
                for field in ('essential', 'compact', 'group'):
                    self.assertNotIn(field, actual)
                self.assertEqual(actual['display_hint'], 'status')

    def test_relay109_startup_remains_visible_nonessential_history(self):
        values = copy.deepcopy(self.values)
        values['startup', 'current'] = {'runtime': {'name': 'Pi'}, 'skills': [], 'commands': [], 'extensions': []}
        self.fixture.feed(source.snapshot(values))
        rows = [row for row in self.panel()['items'] if row.get('id', '').startswith('startup:')]
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row.get('group'), 'agent-output')
            self.assertFalse(row.get('essential'), row)
            self.assertNotIn('adaptive_panel@1', row.get('requires_absent', []))

    def test_relay197_empty_conversation_keeps_its_current_dim_nonessential_note(self):
        row = {'type': 'text', 'style': 'dim', 'text': 'No conversation from this agent yet'}
        actual = next(item for item in self.with_conversation([row])['items'] if item.get('text') == row['text'])
        self.assertEqual(actual['style'], 'dim')
        self.assertFalse(actual.get('essential'), actual)

    def test_composer_and_optional_pinned_queue_keep_current_contracts(self):
        self.app.send_queue.admit(self.resource, 'Queued private fixture', 'auto')
        rows = self.panel()['items']
        composer = next(row for row in rows if row.get('type') == 'composer')
        self.assertTrue(composer.get('essential'))
        queue = next(row for row in rows if row.get('id') == 'send-queue')
        self.assertEqual(queue['pin'], 'bottom')
        self.assertFalse(queue.get('essential'), 'the optional pinned queue must not become a size prerequisite')
        self.assertNotIn('group', queue)

    def test_agent_notice_restart_and_launch_preserve_authored_classification(self):
        for kind in ['restart', 'launch']:
            with self.subTest(kind=kind):
                notice = {'id': kind, 'style': 'warn', 'text': 'Current binding warning', 'essential': True}
                result = self.app.binding_content(self.panel(), {'agent_notice': [notice]})
                self.assertEqual(result['items'][-1], notice)
                self.assertTrue(result['items'][-1]['essential'])


if __name__ == '__main__':
    unittest.main()
