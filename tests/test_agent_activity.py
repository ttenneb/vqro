"""Relay-96: native activity belongs to its row, with independently authored styles."""
import copy
import json
import sys
import unittest
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agent_transcript as t


def text(value):
    return [{'type': 'text', 'text': value}]


class NativeActivity(unittest.TestCase):
    def setUp(self):
        self.resource = {'kind': 'agent', 'name': 'Pi', 'data': {'agent': {
            'v': 0, 'lifecycle': 'live', 'state': 'running'}}}
        self.names = t.Names({'r': self.resource}, 'r')
        self.values = {
            ('message', 'u'): {'position': 0, 'role': 'user', 'content': text('go')},
            ('message', 'thought'): {'position': 1, 'role': 'assistant', 'final': True,
                                    'content': [{'type': 'thought', 'text': 'Reason'}]},
            ('tool', 'done'): {'position': 2, 'title': 'read', 'status': 'completed'},
        }

    def rows(self, mode='summary', presentation=False, **kwargs):
        entities = {key: (1, value) for key, value in self.values.items()}
        rows = t.rows(entities, self.names, view=t.view_settings({'thinking': mode, 'tools': mode}),
                      presentation=presentation, **kwargs)
        self.assertFalse(any(row.get('id', '').startswith('working:') for row in rows))
        return rows

    def active(self, rows, expected):
        spinning = [row for row in rows if row.get('spinner')]
        self.assertEqual([row['id'] for row in spinning], [expected] if expected else [])
        if expected:
            self.assertEqual(spinning[0]['style'], 'plain')
            self.assertFalse(spinning[0].get('essential'))
            self.assertNotEqual(spinning[0].get('compact'), 'omit')
        return spinning[0] if spinning else None

    def test_idle_and_finished_native_rows_are_dim(self):
        self.resource['data']['agent']['state'] = 'idle'
        for mode, ids in [('summary', ['thinking:thought', 'g:done']), ('show', ['th:thought', 't:done'])]:
            for presentation in (False, True):
                with self.subTest(mode=mode, presentation=presentation):
                    rows = self.rows(mode, presentation)
                    self.active(rows, None)
                    for identity in ids:
                        self.assertEqual(next(row for row in rows if row.get('id') == identity)['style'], 'dim')
                    self.assertNotIn('Activity', json.dumps(rows))
                    if mode == 'summary':
                        self.assertTrue(next(row for row in rows if row.get('id') == 'g:done')['text'].startswith('Tool Use'))

    def test_native_thinking_tool_writing_and_completion(self):
        for mode in ('summary', 'show'):
            for presentation in (False, True):
                with self.subTest(mode=mode, presentation=presentation):
                    self.setUp()
                    self.values['message', 'thought']['final'] = False
                    thinking = 'thinking:thought' if mode == 'summary' else 'th:thought'
                    tool = 'g:done' if mode == 'summary' else 't:running'
                    self.active(self.rows(mode, presentation), thinking)
                    self.values['message', 'thought']['final'] = True
                    self.values['tool', 'running'] = {'position': 3, 'title': 'bash', 'status': 'running'}
                    rows = self.rows(mode, presentation)
                    self.active(rows, tool)
                    self.assertEqual(next(row for row in rows if row.get('id') == thinking)['style'], 'dim')
                    self.values['tool', 'running']['status'] = 'completed'
                    self.values['message', 'reply'] = {'position': 4, 'role': 'assistant', 'final': False,
                                                      'content': text('Partial reply')}
                    rows = self.rows(mode, presentation)
                    header = self.active(rows, 'turn:u')
                    self.assertIn('Writing', header['text'])
                    self.assertEqual(next(row for row in rows if row.get('id') == tool)['style'], 'dim')
                    # Runtime completion wins over a stale nonfinal item.
                    self.resource['data']['agent']['state'] = 'idle'
                    rows = self.rows(mode, presentation)
                    self.active(rows, None)
                    self.assertNotIn('Writing', json.dumps(rows))

    def test_waiting_is_static_and_only_reported_waits_are_named(self):
        self.resource['data']['agent']['state'] = 'requires_action'
        rows = self.rows()
        self.active(rows, None)
        self.assertIn('Waiting', json.dumps(rows))
        for state in ('idle', 'unknown', 'future'):
            self.resource['data']['agent']['state'] = state
            rows = self.rows()
            self.active(rows, None)
            self.assertNotIn('Waiting', json.dumps(rows))
        self.resource['data']['agent']['state'] = 'running'
        self.resource['data']['agent']['availability'] = {'state': 'blocked'}
        self.assertNotIn('Waiting', json.dumps(self.rows()))
        self.values['request', 'approval'] = {'status': 'pending', 'title': 'Approve'}
        self.active(self.rows(), None)
        self.assertIn('Waiting', json.dumps(self.rows()))

    def test_running_before_first_output_and_hidden_phase_keep_turn_signal(self):
        self.values = {('message', 'u'): self.values['message', 'u']}
        row = self.active(self.rows(), 'turn:u')
        self.assertNotIn('Writing', row['text'])
        self.assertNotIn('Thinking', row['text'])
        self.values['message', 'thought'] = {'position': 1, 'role': 'thought', 'final': False, 'content': text('Reason')}
        self.active(self.rows('hide'), 'turn:u')
        self.resource['data']['agent']['incomplete'] = ['state']
        self.active(self.rows(), None)

    def test_only_latest_turn_and_confirmed_scope_spin(self):
        self.values['message', 'thought']['final'] = False
        self.values['message', 'u2'] = {'position': 3, 'role': 'user', 'content': text('again')}
        self.values['tool', 'new'] = {'position': 4, 'title': 'read', 'status': 'running'}
        rows = self.rows()
        self.active(rows, 'g:new')
        self.assertEqual(next(row for row in rows if row.get('id') == 'thinking:thought')['style'], 'dim')
        self.active(self.rows(turn_active=False), None)
        self.resource['data']['agent']['state'] = 'requires_action'
        self.active(self.rows(turn_active=True), 'g:new')
        self.assertNotIn('Waiting', json.dumps(self.rows(turn_active=True)))

    def test_activity_survives_bounded_large_turn_without_an_extra_row(self):
        for index in range(40):
            self.values['message', f'large{index}'] = {'position': index + 10, 'role': 'assistant',
                                                      'final': True, 'content': text('x' * 20000)}
        self.values['message', 'tail'] = {'position': 100, 'role': 'assistant', 'final': False, 'content': text('Writing now')}
        rows = self.rows(presentation=True)
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.BUDGET)
        self.active(rows, 'turn:u')
        t.enforce_presentation_contract(rows)
        self.active(rows, 'turn:u')

    def test_mixed_content_uses_the_last_observed_native_part(self):
        thought = self.values['message', 'thought']
        thought['final'] = False
        thought['content'] += text('Partial reply')
        self.assertIn('Writing', self.active(self.rows(), 'turn:u')['text'])
        thought['content'].append({'type': 'thought', 'text': 'More reasoning'})
        self.active(self.rows(), 'thinking:thought')

    def test_chunked_thinking_keeps_lazy_controls_and_phase_style(self):
        from test_thinking_chunks import entities
        data = entities('Retained native reasoning ' * 1000)
        self.values = {key: record[1] for key, record in data.items()}
        self.values['message', 'm']['final'] = False
        for mode in ('summary', 'show'):
            rows = self.rows(mode, presentation=True)
            row = self.active(rows, 'thinking:m' if mode == 'summary' else 'th:m')
            t.enforce_presentation_contract(rows)
            self.assertTrue(row['spinner'])
            if mode == 'show':
                self.assertEqual(row['on_toggle']['command'], 'agents.thinking_detail')

    def test_completed_tool_does_not_invent_a_next_phase(self):
        header = self.active(self.rows(), 'turn:u')
        self.assertNotIn('Writing', header['text'])
        self.values['tool', 'done']['status'] = 'running'
        self.resource['data']['agent']['state'] = 'idle'
        self.active(self.rows(), None)

    def test_later_completed_message_does_not_revive_old_nonfinal_thinking(self):
        self.values['message', 'thought']['final'] = False
        self.values['message', 'finished'] = {'position': 3, 'role': 'assistant', 'final': True,
                                              'content': text('Finished this message')}
        rows = self.rows()
        header = self.active(rows, 'turn:u')
        self.assertNotIn('Writing', header['text'])
        self.assertEqual(next(row for row in rows if row.get('id') == 'thinking:thought')['style'], 'dim')

    def test_projection_does_not_mutate_native_entities(self):
        before = copy.deepcopy(self.values)
        self.rows()
        self.assertEqual(self.values, before)


if __name__ == '__main__':
    unittest.main()
