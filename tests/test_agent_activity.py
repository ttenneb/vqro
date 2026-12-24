"""Relay-133/141: one named bottom activity; phase labels keep stable palette styles."""
import copy
import json
import sys
import unittest
from unittest.mock import patch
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
        return t.rows(entities, self.names, view=t.view_settings({'thinking': mode, 'tools': mode}),
                      presentation=presentation, **kwargs)

    def active(self, rows, boundary='u', label='Working'):
        spinning = [row for row in rows if row.get('spinner')]
        expected = ['working:' + boundary] if boundary else []
        self.assertEqual([row['id'] for row in spinning], expected)
        if boundary:
            working = spinning[0]
            self.assertIs(rows[-1], working, 'only the final output row owns general activity')
            self.assertEqual(working['text'], label)
            self.assertEqual(working['style'], 'dim')
            self.assertFalse(working.get('essential'), 'activity is never required input safety context')
            self.assertNotIn('pin', working, 'preserve the approved selectable, unpinned tail')
        for row in rows:
            if not row.get('id', '').startswith('working:'):
                self.assertFalse(row.get('spinner'), 'phase/agent/message headings never own activity')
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
                    self.active(self.rows(mode, presentation), label='Thinking')
                    self.values['message', 'thought']['final'] = True
                    self.values['tool', 'running'] = {'position': 3, 'title': 'bash', 'status': 'running'}
                    self.active(self.rows(mode, presentation), label='Tool Use · bash')
                    self.values['tool', 'running']['status'] = 'completed'
                    self.values['message', 'reply'] = {'position': 4, 'role': 'assistant', 'final': False,
                                                      'content': text('Partial reply')}
                    rows = self.rows(mode, presentation)
                    self.active(rows, label='Writing')
                    self.assertNotIn('Writing', next(row for row in rows if row.get('id') == 'turn:u')['text'])
                    # Runtime completion wins over a stale nonfinal item.
                    self.resource['data']['agent']['state'] = 'idle'
                    self.active(self.rows(mode, presentation), None)

    def test_phase_label_palette_is_independent_of_activity_publications(self):
        for mode, ids in [('summary', ['thinking:thought', 'g:done']), ('show', ['th:thought', 't:done'])]:
            for presentation in (False, True):
                self.setUp()
                self.values['message', 'thought']['final'] = False
                styles = []
                for state in ('running', 'idle', 'running'):
                    self.resource['data']['agent']['state'] = state
                    rows = self.rows(mode, presentation)
                    self.active(rows, 'u' if state == 'running' else None, label='Thinking')
                    styles.append([(row.get('style'), row.get('column_styles'))
                                   for identity in ids for row in rows if row.get('id') == identity])
                self.assertEqual(len(styles[0]), 2)
                self.assertEqual(styles[0], styles[1])
                self.assertEqual(styles[1], styles[2])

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

    def test_running_before_first_output_and_hidden_phase_keep_bottom_signal(self):
        self.values = {('message', 'u'): self.values['message', 'u']}
        self.active(self.rows())
        self.values['message', 'thought'] = {'position': 1, 'role': 'thought', 'final': False, 'content': text('Reason')}
        self.active(self.rows('hide'), label='Thinking')
        self.resource['data']['agent']['incomplete'] = ['state']
        self.active(self.rows(), None)

    def test_only_latest_turn_and_confirmed_scope_spin(self):
        self.values['message', 'thought']['final'] = False
        self.values['message', 'u2'] = {'position': 3, 'role': 'user', 'content': text('again')}
        self.values['tool', 'new'] = {'position': 4, 'title': 'read', 'status': 'running'}
        self.active(self.rows(), 'u2', label='Tool Use · read')
        self.active(self.rows(turn_active=False), None)
        self.resource['data']['agent']['state'] = 'requires_action'
        self.active(self.rows(turn_active=True), 'u2', label='Tool Use · read')
        self.assertNotIn('Waiting', json.dumps(self.rows(turn_active=True)))

    def test_working_tail_exact_bytes_are_reserved_before_fitting(self):
        for presentation in (False, True):
            with self.subTest(presentation=presentation):
                with patch.object(t, 'budget_row', wraps=t.budget_row) as bounded:
                    rows = self.rows(presentation=presentation)
                working = self.active(rows)
                tail_bytes = len(json.dumps([working], ensure_ascii=False).encode()) + 2
                expected = t.BUDGET - 1024 - len(json.dumps([]).encode()) - tail_bytes
                budgets = [call.args[1] for call in bounded.call_args_list
                           if set(call.args[0]) == {'children'}]
                self.assertTrue(budgets)
                self.assertTrue(all(value == expected for value in budgets))
                self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.BUDGET)
                if presentation:
                    self.assertEqual(working['group'], 'agent-output')
                    self.assertEqual(working['compact'], 'omit')

    def test_bottom_activity_survives_bounded_large_turn(self):
        for index in range(40):
            self.values['message', f'large{index}'] = {'position': index + 10, 'role': 'assistant',
                                                      'final': True, 'content': text('x' * 20000)}
        self.values['message', 'tail'] = {'position': 100, 'role': 'assistant', 'final': False, 'content': text('Writing now')}
        rows = self.rows(presentation=True)
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.BUDGET)
        self.active(rows, label='Writing')
        t.enforce_presentation_contract(rows)
        self.active(rows, label='Writing')

    def test_mixed_native_parts_never_move_activity_to_a_phase(self):
        thought = self.values['message', 'thought']
        thought['final'] = False
        thought['content'] += text('Partial reply')
        self.active(self.rows(), label='Writing')
        thought['content'].append({'type': 'thought', 'text': 'More reasoning'})
        self.active(self.rows(), label='Thinking')

    def test_chunked_thinking_keeps_lazy_controls_and_stable_phase_style(self):
        from test_thinking_chunks import entities
        data = entities('Retained native reasoning ' * 1000)
        self.values = {key: record[1] for key, record in data.items()}
        self.values['message', 'm']['final'] = False
        for mode in ('summary', 'show'):
            rows = self.rows(mode, presentation=True)
            self.active(rows, 'partial', label='Thinking')
            row = next(row for row in rows if row.get('id') == ('thinking:m' if mode == 'summary' else 'th:m'))
            t.enforce_presentation_contract(rows)
            self.assertFalse(row.get('spinner'))
            self.assertEqual(row['style'], 'dim')
            if mode == 'show':
                self.assertEqual(row['on_toggle']['command'], 'agents.thinking_detail')

    def test_completed_tool_does_not_invent_a_phase(self):
        self.active(self.rows())
        self.values['tool', 'done']['status'] = 'running'
        self.resource['data']['agent']['state'] = 'idle'
        self.active(self.rows(), None)

    def test_later_completed_message_does_not_revive_a_phase_spinner(self):
        self.values['message', 'thought']['final'] = False
        self.values['message', 'finished'] = {'position': 3, 'role': 'assistant', 'final': True,
                                              'content': text('Finished this message')}
        rows = self.rows()
        self.active(rows)
        self.assertEqual(next(row for row in rows if row.get('id') == 'thinking:thought')['style'], 'dim')

    def test_latest_running_tool_wins_over_streaming_reply_in_every_mode(self):
        for mode in ('show', 'summary', 'hide'):
            for presentation in (False, True):
                self.setUp()
                # Insertion order disagrees with native position order.
                self.values['tool', 'latest'] = {'position': 4, 'title': 'bash', 'status': 'running'}
                self.values['tool', 'earlier'] = {'position': 3, 'title': 'read', 'status': 'running'}
                self.values['message', 'reply'] = {'position': 5, 'role': 'assistant', 'final': False, 'content': text('Reply')}
                self.active(self.rows(mode, presentation), label='Tool Use · bash')
                self.values['tool', 'latest']['status'] = 'completed'
                self.active(self.rows(mode, presentation), label='Tool Use · read')
                self.values['tool', 'earlier']['status'] = 'completed'
                self.active(self.rows(mode, presentation), label='Writing')

    def test_unknown_and_missing_tool_names_do_not_invent_activity(self):
        self.values['message', 'empty'] = {'position': 4, 'role': 'assistant', 'final': False, 'content': []}
        self.active(self.rows())
        self.values['tool', 'unnamed'] = {'position': 5, 'status': 'running', 'input': {'command': 'secret argument'}}
        working = self.active(self.rows(), label='Tool Use')
        self.assertNotIn('secret', working['text'])

    def test_typed_current_compaction_is_lower_priority_and_historical_text_is_not_state(self):
        value = {'display_hint': 'status', 'text': 'Compacting…', 'native': {'kind': 'compaction', 'type': 'compaction_start'}}
        self.values['notice', 'native-compaction'] = value
        self.active(self.rows(), label='Compacting…')
        self.values['message', 'thought']['final'] = False
        self.active(self.rows(), label='Thinking')
        self.values['message', 'thought']['final'] = True
        value['native']['type'] = 'compaction_end'
        self.active(self.rows())
        value['native']['type'] = 'auto_compaction_start'
        value['historical'] = True
        self.active(self.rows())
        value.pop('historical'); value.pop('native')
        self.active(self.rows())
        self.resource['data']['agent']['state'] = 'idle'
        self.active(self.rows(), None)

    def test_named_tail_reserves_exact_bytes_and_bounds_native_name_without_arguments(self):
        self.values['tool', 'running'] = {'position': 3, 'title': 'bash\n\t' + '界' * 400,
                                           'status': 'running', 'input': {'command': 'not a display name'}}
        for presentation in (False, True):
            with patch.object(t, 'budget_row', wraps=t.budget_row) as bounded:
                rows = self.rows(presentation=presentation)
            working = next(row for row in rows if row.get('spinner'))
            self.active(rows, label=working['text'])  # placement/style invariant; label content checked below
            self.assertTrue(working['text'].startswith('Tool Use · bash '))
            self.assertNotIn('\n', working['text']); self.assertNotIn('\t', working['text'])
            self.assertNotIn('not a display name', working['text'])
            self.assertLessEqual(len(working['text'].encode()), len('Tool Use · '.encode()) + t.ACTIVITY_NAME_BYTES)
            reserved = len(json.dumps([working], ensure_ascii=False).encode()) + 2
            expected = t.BUDGET - 1024 - len(json.dumps([]).encode()) - reserved
            allocations = [call.args[1] for call in bounded.call_args_list if set(call.args[0]) == {'children'}]
            self.assertTrue(allocations); self.assertTrue(all(value == expected for value in allocations))
            self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.BUDGET)

    def test_projection_does_not_mutate_native_entities(self):
        before = copy.deepcopy(self.values)
        self.rows()
        self.assertEqual(self.values, before)


if __name__ == '__main__':
    unittest.main()
