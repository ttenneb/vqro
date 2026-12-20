"""History coverage is retained information, not required pre-submit visibility."""
import pathlib
import sys
import unittest
from unittest import mock

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / 'extensions')]
import agent_display
import agent_transcript
import test_agent_pane as source
from test_agent_display import panel as display_panel


class HistoryContext(unittest.TestCase):
    def setUp(self):
        self.fixture = source.AgentPane(); self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.make_v0()
        self.app, self.core = self.fixture.agents, self.fixture.core
        self.resource = self.core.resources['r2']
        self.fixture.feed(source.snapshot(source.CONVERSATION, coverage='tail'))

    def test_scrolling_past_coverage_does_not_hide_required_submit_context(self):
        panel = self.app.panel(self.resource)
        info = [row for row in panel['items'] if row.get('id') == 'send-history-gap'
                or 'recent history' in row.get('text', '')]
        self.assertGreaterEqual(len(info), 2)
        self.assertTrue(all(not row.get('essential') and row.get('style') not in ('warn', 'error') for row in info))
        required = [row for row in panel['items'] if row.get('essential')]
        self.assertEqual([row['type'] for row in required], ['composer'],
                         'only the composer need remain painted in this warning-free source')

    def test_actual_target_warning_remains_required(self):
        self.resource['data']['failure'] = {'message': 'Target failed'}
        panel = self.app.panel(self.resource)
        warning = next(row for row in panel['items'] if row.get('text', '').startswith('Agent error:'))
        self.assertTrue(warning['essential'])
        self.assertEqual(warning['style'], 'error')

    def test_history_loss_counters_are_not_submit_requirements(self):
        self.app.conversations['r2'].view.window.update(dropped=3, state_dropped=2, unshown=1)
        rows = self.app.conversation_rows(self.resource, presentation=True)
        counters = [row for row in rows if any(text in row.get('text', '') for text in
                    ('older history not shown:', 'Control details not shown:', 'scope/attribution envelopes'))]
        self.assertEqual(len(counters), 3)
        for row in counters:
            self.assertFalse(row.get('essential'))
            self.assertEqual(row['group'], agent_transcript.COVERAGE_GROUP)
            self.assertTrue(agent_display.necessary(row))

    def test_empty_history_refresh_guidance_is_informational(self):
        self.fixture.feed(source.snapshot({}, coverage='tail'))
        row = next(row for row in self.app.panel(self.resource)['items']
                   if row.get('text', '').startswith('No conversation messages'))
        self.assertFalse(row.get('essential'))
        self.assertEqual(row['style'], 'dim')
        self.assertEqual(row['command'], 'agents.refresh_history')

    def test_scope_only_transcript_notes_are_not_submit_requirements(self):
        names = agent_transcript.Names(self.core.resources, 'r2')
        for coverage in ('tail', 'state_only'):
            rows = agent_transcript.rows({}, names, coverage=coverage, presentation=True)
            self.assertTrue(rows)
            self.assertFalse(any(row.get('essential') for row in rows))

    def test_readonly_tool_paging_is_not_submit_context(self):
        values = {('tool', 't' + str(index)): {'position': index, 'title': 'bash', 'status': 'completed',
                  'content': source.text('output\n' * 400)} for index in range(12)}
        self.fixture.feed(source.snapshot(values))
        pager = next(row for row in self.app.panel(self.resource)['items'] if row.get('id', '').startswith('pager:'))
        self.assertFalse(pager.get('essential'))

    def test_display_gap_is_retained_without_becoming_input_context(self):
        fitted = agent_display.fit('example', display_panel('output ' * 10000), 5000)
        gap = next(row for row in fitted['items'] if row.get('id') == 'display-window-gap')
        self.assertFalse(gap.get('essential'))
        self.assertTrue(agent_display.necessary(gap), 'publication retention is separate from submit visibility')

    def test_panel_budget_disclosure_is_not_a_send_warning(self):
        rows = [{'type': 'text', 'text': 'Coverage'}, {'type': 'text', 'text': 'x' * (2 * 1024 * 1024)}]
        with mock.patch.object(self.app, 'conversation_rows', return_value=rows):
            panel = self.app.panel(self.resource)
        gap = next(row for row in panel['items'] if row.get('text', '').startswith('Bounded agent panel:'))
        self.assertFalse(gap.get('essential'))
        self.assertEqual(gap['style'], 'dim')


if __name__ == '__main__':
    unittest.main()
