"""History coverage is retained information, not required pre-submit visibility."""
import json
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

    def working_panel(self):
        self.resource['data']['agent']['state'] = 'running'
        self.core.entries['doc/agents/view/r2'] = {'version': 1, 'value': {
            'values': {'tools': 'show', 'thinking': 'hide'}}}
        self.fixture.feed(source.snapshot({
            ('message', 'u'): {'position': 0, 'role': 'user', 'final': True, 'content': source.text('Inspect')},
            ('tool', 'running'): {'position': 1, 'title': 'bash', 'status': 'running',
                                 'content': source.text('Native progress\n' * 80)},
        }))
        return self.app.panel(self.resource)

    def test_working_activity_is_not_required_submit_context(self):
        panel = self.working_panel()
        expected = pathlib.Path(__file__).parent / 'fixtures/client/agent-working.json'
        self.assertEqual(panel, json.loads(expected.read_text()))
        active = next(row for row in panel['items'] if row.get('spinner'))
        self.assertEqual(active['id'], 'working:u')
        self.assertEqual(active['style'], 'dim')
        self.assertFalse(active.get('essential'))
        self.assertEqual(active.get('compact'), 'omit')
        self.assertNotIn('pin', active)
        self.assertEqual([row['id'] for row in panel['items'] if row.get('spinner')], ['working:u'])
        required = [row for row in panel['items'] if agent_transcript.contract_safety(row)]
        self.assertEqual([row['type'] for row in required], ['composer'],
                         'working output must not become must-see-before-sending context')

    def test_scrolling_past_coverage_does_not_hide_required_submit_context(self):
        self.app.conversations['r2'].view.window['dropped'] = 1
        panel = self.app.panel(self.resource)
        info = [row for row in panel['items'] if row.get('id') == agent_transcript.HISTORY_GAP['id']]
        self.assertEqual(len(info), 1)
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
        counters = [row for row in rows if row.get('id') == agent_transcript.HISTORY_GAP['id']]
        self.assertEqual(len(counters), 1)
        for row in counters:
            self.assertFalse(row.get('essential'))
            self.assertEqual(row['group'], agent_transcript.COVERAGE_GROUP)
            self.assertTrue(agent_display.necessary(row))

    def test_empty_history_refresh_guidance_is_informational(self):
        self.fixture.feed(source.snapshot({}, coverage='tail'))
        rows = self.app.panel(self.resource)['items']
        self.assertFalse(any(row.get('id') == agent_transcript.HISTORY_GAP['id'] for row in rows))
        self.assertIn('agents.refresh_history', self.core.handlers)

    def test_scope_only_transcript_notes_are_not_submit_requirements(self):
        names = agent_transcript.Names(self.core.resources, 'r2')
        for coverage in ('tail', 'state_only'):
            rows = agent_transcript.rows({}, names, coverage=coverage, presentation=True)
            self.assertEqual(rows, [], 'unknown scope is not proof of an actual gap')

    def test_readonly_tool_paging_is_not_submit_context(self):
        values = {('tool', 't' + str(index)): {'position': index, 'title': 'bash', 'status': 'completed',
                  'content': source.text('output\n' * 600)} for index in range(24)}
        self.fixture.feed(source.snapshot(values))
        panel = self.app.panel(self.resource)
        pager = next(row for row in source.all_rows(panel['items']) if row.get('id', '').startswith('pager:'))
        self.assertFalse(any(row.get('id', '').startswith('pager:') for row in panel['items']))
        self.assertFalse(pager.get('essential'))

    def test_display_gap_is_retained_without_becoming_input_context(self):
        fitted = agent_display.fit('example', display_panel('output ' * 10000), 5000)
        gap = next(row for row in fitted['items'] if row.get('id') == agent_display.GAP['id'])
        self.assertFalse(gap.get('essential'))
        self.assertTrue(agent_display.necessary(gap), 'publication retention is separate from submit visibility')

    def test_panel_budget_disclosure_is_not_a_send_warning(self):
        rows = [{'type': 'text', 'text': 'Coverage'}, {'type': 'text', 'text': 'x' * (2 * 1024 * 1024)}]
        with mock.patch.object(self.app, 'conversation_rows', return_value=rows):
            panel = self.app.panel(self.resource)
        gap = next(row for row in panel['items'] if row.get('id') == agent_transcript.HISTORY_GAP['id'])
        self.assertFalse(gap.get('essential'))
        self.assertEqual(gap['style'], 'dim')


if __name__ == '__main__':
    unittest.main()
