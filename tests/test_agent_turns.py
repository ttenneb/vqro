"""Human-approved relay-59: one header, top summaries, inline shown steps, first-line replies."""
import copy
import json
import sys
import unittest
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agent_transcript as t


def text(value, markdown=False):
    return [{'type': 'text', 'text': value, **({'format': 'markdown'} if markdown else {})}]

def fixture():
    at = 1763600000000
    return {
        ('message', 'u'): {'position': 0, 'role': 'user', 'content': text('go')},
        ('message', 'thought'): {'position': 1, 'role': 'assistant', 'at_ms': at, 'content': [{'type': 'thought', 'text': 'FIRST THINKING'}]},
        ('tool', 'a'): {'position': 2, 'title': 'read', 'status': 'completed'},
        ('message', 'one'): {'position': 3, 'role': 'assistant', 'at_ms': at + 60000, 'final': True,
                           'content': [{'type': 'thought', 'text': 'SECOND THINKING'}, *text('First reply\nrest of first')]},
        ('tool', 'b'): {'position': 4, 'title': 'bash', 'status': 'completed'},
        ('message', 'two'): {'position': 5, 'role': 'assistant', 'at_ms': at + 120000, 'content': text('Second reply\nrest of second')},
        ('tool', 'c'): {'position': 6, 'title': 'read', 'status': 'completed'},
        ('message', 'three'): {'position': 7, 'role': 'assistant', 'at_ms': at + 180000, 'content': text('Final reply\nfinal body')},
    }

class TurnProjection(unittest.TestCase):
    def setUp(self):
        self.values = fixture()
        self.names = t.Names({'r': {'kind': 'agent', 'name': 'Pi'}}, 'r')

    def entities(self): return {key: (1, value) for key, value in self.values.items()}
    def rows(self, **view): return t.rows(self.entities(), self.names, view=t.view_settings(view))

    def test_activity_stays_at_bottom_through_native_phases(self):
        resource = self.names.resources['r']
        resource['data'] = {'agent': {'v': 0, 'lifecycle': 'live', 'state': 'running'}}
        for phase in ('thinking', 'tool', 'writing'):
            with self.subTest(phase=phase):
                self.values = {('message', 'u'): {'position': 0, 'role': 'user', 'content': text('go')}}
                if phase == 'thinking':
                    self.values['message', 'a'] = {'position': 1, 'role': 'assistant', 'final': False, 'content': [{'type': 'thought', 'text': 'reason'}]}
                elif phase == 'tool':
                    self.values['message', 'a'] = {'position': 1, 'role': 'assistant', 'final': True, 'content': []}
                    self.values['tool', 'a'] = {'position': 2, 'title': 'read', 'status': 'running'}
                else:
                    self.values['message', 'a'] = {'position': 1, 'role': 'assistant', 'final': False, 'content': text('Partial reply')}
                rows = self.rows(thinking='summary', tools='summary')
                spinning = [r for r in rows if r.get('spinner') or any(b.get('spinner') for b in r.get('badges', []))]
                self.assertEqual(len(spinning), 1)
                self.assertEqual(spinning[0]['id'], 'working:u')
                self.assertIs(spinning[0], rows[-1])
                self.assertEqual(spinning[0]['style'], 'dim')
                self.assertFalse(next(r for r in rows if r.get('id') == 'turn:u').get('spinner'))
                self.assertNotIn('writing…', json.dumps(rows, ensure_ascii=False))
                if phase == 'thinking':
                    self.assertFalse(any(r.get('id') == 'm:a' for r in rows), 'no empty reply placeholder')
        resource['data']['agent']['state'] = 'idle'
        rows = self.rows()
        self.assertFalse(any(r.get('spinner') or any(b.get('spinner') for b in r.get('badges', [])) for r in rows))
        self.assertNotIn('Working', json.dumps(rows))
        self.assertEqual(next(r for r in rows if r.get('id') == 'm:a')['text'], 'Partial reply')

    def test_activity_before_first_message_stops_for_native_and_legacy_waits(self):
        resource = self.names.resources['r']
        for state in ('running',):
            resource['data'] = {'agent': {'v': 0, 'lifecycle': 'live', 'state': state}}
            self.values = {('message', 'u'): {'position': 0, 'role': 'user', 'content': text('go')}}
            headers = [r for r in self.rows() if r.get('id', '').startswith('turn:')]
            self.assertEqual(len(headers), 1)
            self.assertFalse(headers[0].get('spinner'))
            self.assertEqual(self.rows()[-1]['id'], 'working:u')
            self.assertTrue(self.rows()[-1]['spinner'])
        for state in ('idle', 'requires_action', 'unknown', 'future'):
            resource['data']['agent']['state'] = state
            self.assertFalse(any(row.get('spinner') for row in self.rows()))
        resource['data']['agent'].update(state='running', incomplete=['state'])
        self.assertFalse(any(row.get('spinner') for row in self.rows()))
        resource.pop('data')
        for state in ('working', 'blocked', 'queued'):
            resource['status'] = {'state': state}
            self.assertEqual(any(row.get('spinner') for row in self.rows()), state == 'working')
        resource['status']['state'] = 'idle'
        self.assertFalse(any(row.get('spinner') for row in self.rows()))

    def test_activity_is_absent_during_availability_and_operation_request_waits(self):
        facts = {'v': 0, 'lifecycle': 'live', 'state': 'running'}
        self.names.resources['r']['data'] = {'agent': facts}
        facts['availability'] = {'state': 'blocked', 'reason': 'auth'}
        self.assertFalse(any(row.get('spinner') for row in self.rows()))
        facts['availability']['state'] = 'available'
        self.assertTrue(any(row.get('spinner') for row in self.rows()))
        self.values['request', 'dialog'] = {'status': 'pending', 'operation': 'login', 'title': 'Sign in'}
        self.assertFalse(any(row.get('spinner') for row in self.rows()))
        self.assertIn('Waiting', json.dumps(self.rows()))
        self.values['request', 'dialog']['status'] = 'answered'
        self.assertTrue(any(row.get('spinner') for row in self.rows()))

    def test_native_status_overrides_stale_final_and_old_turns_never_spin(self):
        self.names.resources['r']['data'] = {'agent': {'v': 0, 'lifecycle': 'live', 'state': 'running'}}
        self.values['message', 'one']['final'] = False
        self.values['message', 'u2'] = {'position': 8, 'role': 'user', 'content': text('again')}
        self.values['tool', 'next'] = {'position': 9, 'title': 'read', 'status': 'running'}
        headers = [r for r in self.rows() if r.get('id', '').startswith('turn:')]
        self.assertNotIn('Working', json.dumps(headers))
        self.assertEqual([row['id'] for row in self.rows() if row.get('spinner')], ['working:u2'])
        self.names.resources['r']['data']['agent']['lifecycle'] = 'ended'
        self.assertFalse(any(row.get('spinner') for row in self.rows()))

    def test_turn_activity_identity_and_other_rows_stay_stable_as_output_grows(self):
        self.names.resources['r']['data'] = {'agent': {'v': 0, 'lifecycle': 'live', 'state': 'running'}}
        before = self.rows()
        self.values['message', 'new'] = {'position': 8, 'role': 'assistant', 'content': text('New output')}
        # Unpositioned notices/state must not displace the final Working row.
        self.values['notice', 'extra'] = {'title': 'Reported state'}
        after = self.rows()
        self.assertEqual([row['id'] for row in before if row.get('spinner')], ['working:u'])
        self.assertEqual([row['id'] for row in after if row.get('spinner')], ['working:u'])
        self.assertEqual(after[-1]['id'], 'working:u')
        self.assertEqual(next(r for r in before if r.get('id') == 'turn:u'),
                         next(r for r in after if r.get('id') == 'turn:u'))
        self.names.resources['r']['data']['agent']['state'] = 'idle'
        ended = self.rows()
        normalized = [row for row in copy.deepcopy(after) if row.get('id') != 'working:u']
        self.assertEqual(normalized, ended)

    def test_turn_activity_survives_the_transcript_byte_budget(self):
        self.names.resources['r']['data'] = {'agent': {'v': 0, 'lifecycle': 'live', 'state': 'running'}}
        self.values.update({('message', f'large{i}'): {'position': i + 10, 'role': 'assistant',
                           'content': text('x' * 20000)} for i in range(40)})
        rows = self.rows()
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.BUDGET)
        self.assertEqual([row['id'] for row in rows if row.get('spinner')], ['working:u'])
        self.assertEqual(rows[-1]['id'], 'working:u')

    def test_one_header_and_one_top_summary_per_user_turn(self):
        rows = self.rows(thinking='summary', tools='summary')
        headers = [row for row in rows if row.get('id', '').startswith('turn:')]
        self.assertEqual(len(headers), 1)
        self.assertEqual(headers[0]['text'], 'Pi · ' + t.when(self.values['message', 'one']['at_ms']))
        thought = next(row for row in rows if row.get('id') == 'thinking:thought')
        groups = [row for row in rows if row.get('id', '').startswith('g:')]
        self.assertEqual(len(groups), 1)
        self.assertEqual([r['id'] for r in groups[0]['children'] if r.get('id', '').startswith('t:')], ['t:a', 't:b', 't:c'])
        first = next(row for row in rows if row.get('id') == 'm:one')
        self.assertLess(rows.index(thought), rows.index(first))
        self.assertLess(rows.index(groups[0]), rows.index(first))
        self.assertFalse(thought['expanded'])
        self.assertFalse(groups[0]['expanded'])
        self.values['message', 'u2'] = {'position': 8, 'role': 'user', 'content': text('again')}
        self.values['message', 'next'] = {'position': 9, 'role': 'assistant', 'content': text('Next reply')}
        self.assertEqual(sum(row.get('id', '').startswith('turn:') for row in self.rows()), 2)

    def test_inline_disclosures_keep_the_whole_source_body(self):
        row = next(row for row in self.rows() if row.get('id') == 'm:one')
        self.assertEqual(row['text'], 'First reply\nrest of first')
        self.assertTrue(row['expanded'])
        self.assertEqual(row['copy'], t.text_of(self.values['message', 'one']))
        self.assertEqual(row['type'], 'text')
        self.assertNotIn('children', row)
        self.values['message', 'two']['content'] = text('Single line')
        row = next(row for row in self.rows() if row.get('id') == 'm:two')
        self.assertEqual(row['text'], 'Single line')
        self.assertEqual((row['fold'], row['fold_style']), (1, 'inline'), 'even a one-line message keeps a disclosure affordance')

    def test_mixed_show_steps_stay_inline_and_summary_kind_stays_at_top(self):
        rows = self.rows(thinking='show', tools='show')
        ids = [row.get('id') for row in rows]
        expected = ['th:thought', 't:a', 'th:one', 'm:one', 't:b', 'm:two', 't:c', 'm:three']
        positions = [ids.index(eid) for eid in expected]
        self.assertEqual(positions, sorted(positions))
        self.assertFalse(any(str(eid).startswith(('g:', 'thinking:')) for eid in ids))
        rows = self.rows(thinking='summary', tools='show')
        ids = [row.get('id') for row in rows]
        self.assertLess(ids.index('thinking:thought'), ids.index('t:a'))
        self.assertLess(ids.index('t:a'), ids.index('m:one'))
        rows = self.rows(thinking='show', tools='summary')
        ids = [row.get('id') for row in rows]
        self.assertLess(ids.index('g:a'), ids.index('th:thought'))
        self.assertLess(ids.index('th:one'), ids.index('m:one'))

    def test_header_time_never_borrows_thinking_tool_or_later_reply_clock(self):
        self.values['message', 'one'].pop('at_ms')
        self.values['tool', 'a']['seen_ms'] = 1763601000000
        header = next(row for row in self.rows() if row.get('id', '').startswith('turn:'))
        self.assertEqual(header['text'], 'Pi')

    def test_streaming_grows_in_place_and_history_rules_stay_intact(self):
        initial = {key: value for key, value in self.values.items() if value['position'] <= 3}
        original = self.values
        self.values = copy.deepcopy(initial)
        self.values['message', 'one']['final'] = False
        before = self.rows(thinking='summary')
        self.values = original
        after = self.rows(thinking='summary')
        self.assertEqual([r['id'] for r in before if r.get('id', '').startswith('turn:')],
                         [r['id'] for r in after if r.get('id', '').startswith('turn:')])
        self.assertEqual(sum(r.get('id') == 'g:a' for r in after), 1)
        self.values['message', 'one'].update(historical=True, history_label='restored')
        header = next(r for r in self.rows() if r.get('id', '').startswith('turn:'))
        self.assertNotIn('restored', header['text'])
        self.assertNotIn('restored', next(r for r in self.rows(history_label='hidden') if r.get('id', '').startswith('turn:'))['text'])
        self.assertEqual(next(r for r in self.rows() if r.get('id') == 'm:one')['style'], 'plain')

    def test_step_names_whole_turn_tables_and_links(self):
        turns, runs, available = t.table_context(self.entities(), 'r')
        self.assertEqual(list(runs), ['a'])
        activity = t.tools_table(runs['a'], 'Activity', resource='r', available=available)
        thinking = t.thinking_table(turns['thought'], 'Thinking', resource='r', available=available)
        self.assertEqual(activity['columns'][0]['label'], 'Step')
        self.assertEqual(thinking['columns'][0]['label'], 'Step')
        self.assertIn('Step 2', [a['text'] for a in thinking['items'][0]['actions']])
        self.assertTrue(all(action['text'].startswith('Step ') for row in activity['items'] for action in row.get('actions', [])))
        tool_ids = {row.get('id') for row in activity['items']}
        self.assertTrue(all(action['args']['row'] in tool_ids for row in thinking['items']
                            for action in row.get('actions', []) if action['command'] == 'agents.tools'))

    def test_inline_fold_is_whole_reply_optional_and_expanded_by_default(self):
        self.values['message', 'one']['content'] = text('First line\n\n**whole body**', markdown=True)
        row = next(r for r in self.rows() if r.get('id') == 'm:one')
        self.assertEqual((row['type'], row['fold'], row['fold_style'], row['expanded']), ('text', 1, 'inline', True))
        self.assertEqual(row['text'], 'First line\n\n**whole body**')
        self.assertEqual(row['copy'], row['text'])
        self.assertNotIn('children', row)
        self.assertNotIn('requires', row, 'fold is an optional hint, not a mandatory client capability')
        self.assertNotIn('fallback', row, 'old clients ignore fold and show this same whole text')

    def test_whole_reply_preserves_whitespace_block_paragraph_boundaries(self):
        for markdown in (False, True):
            for middle in ('', '\n', '  \n  '):
                with self.subTest(markdown=markdown, middle=middle):
                    self.values['message', 'one']['content'] = [*text('before', markdown=markdown), *text(middle, markdown=markdown), *text('after', markdown=markdown)]
                    row = next(r for r in self.rows() if r.get('id') == 'm:one')
                    self.assertEqual(row['text'], 'before\n' + middle + '\nafter')
                    self.assertEqual(row['text'], row['copy'])

    def test_non_text_and_mixed_formats_keep_existing_rendering(self):
        self.values['message', 'one']['content'] = [*text('before'), {'type': 'image', 'mime': 'image/png'}, *text('after', markdown=True)]
        row = next(r for r in self.rows() if r.get('id') == 'm:one')
        self.assertEqual(row['type'], 'item')
        self.assertEqual([r['text'] for r in row['children']], ['before', '[image: image/png]', 'after'])
        self.assertEqual(row['children'][-1]['format'], 'markdown')

    def test_context_sensitive_markdown_and_truncated_previews_keep_full_body(self):
        for body in ('**Opening\nstill bold**', '| a | b |\n|---|---|\n| x | y |', 'x' * 900 + '\nrest'):
            with self.subTest(body=body[:20]):
                self.values['message', 'one']['content'] = text(body, markdown=True)
                row = next(r for r in self.rows() if r.get('id') == 'm:one')
                self.assertEqual(row['copy'], body)
                self.assertEqual((row['format'], row['text']), ('markdown', body))
                self.assertNotIn('children', row)

    def test_recursive_budget_and_markdown_structures_remain_whole(self):
        code = '```python\nprint(1)\n```'
        self.values['message', 'one']['content'] = [{'type': 'thought', 'text': 'SECOND THINKING'}, *text(code, markdown=True)]
        row = next(r for r in self.rows() if r.get('id') == 'm:one')
        self.assertEqual((row['format'], row['text']), ('markdown', code))
        self.values.update({('message', f'large{i}'): {'position': i + 10, 'role': 'assistant', 'content': text('first\n' + 'x' * 20000)} for i in range(40)})
        self.assertLessEqual(len(json.dumps(self.rows(), ensure_ascii=False).encode()), t.BUDGET)
        hidden = [b['text'] for row in self.rows(thinking='hide', tools='hide') for b in row.get('badges', [])
                  if b.get('text', '').endswith(' hidden')]
        self.assertEqual(sum(int(text.split()[0]) for text in hidden), 5, 'the two thoughts and three tools remain disclosed')

if __name__ == '__main__': unittest.main()
