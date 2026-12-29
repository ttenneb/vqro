"""Relay-51: thinking is independent of Activity, with shared per-turn order."""
import copy
import json
import sys
import unittest
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agent_transcript as t
import test_agent_pane as source


def fixture():
    return {
        ('message', 'u'): {'position': 0, 'role': 'user', 'content': source.text('go')},
        ('message', 'a'): {'position': 1, 'role': 'assistant', 'content': [{'type': 'thought', 'text': 'FIRST'}]},
        ('tool', 't1'): {'position': 2, 'title': 'read', 'status': 'completed', 'started_ms': 1000},
        ('message', 'b'): {'position': 3, 'role': 'assistant', 'content': [{'type': 'thought', 'text': 'BETWEEN'}]},
        ('tool', 't2'): {'position': 4, 'title': 'bash', 'status': 'completed', 'started_ms': 1000},
        ('message', 'c'): {'position': 5, 'role': 'thought', 'content': source.text('SEPARATE')},
        ('message', 'reply'): {'position': 6, 'role': 'assistant', 'content': [
            {'type': 'thought', 'text': 'REPLY THOUGHT'}, *source.text('ANSWER')]},
    }


class ThinkingTurns(unittest.TestCase):
    def setUp(self):
        self.values = fixture()
        self.names = t.Names({'r2': {'kind': 'agent', 'name': 'Pi'}}, 'r2')

    def entities(self):
        return {key: (1, value) for key, value in self.values.items()}

    def rows(self, **settings):
        return t.rows(self.entities(), self.names, view=t.view_settings(settings))

    def test_thinking_is_one_block_not_activity_and_reply_has_no_duplicate(self):
        rows = self.rows(thinking='summary')
        thinking = [row for row in rows if row.get('id', '').startswith('thinking:')]
        self.assertEqual(len(thinking), 1)
        block = thinking[0]
        self.assertFalse(block['expanded'])
        self.assertEqual(block['actions'][0]['command'], 'agents.thinking')
        activity = next(row for row in rows if row.get('id') == 'g:t1')
        for word in ('FIRST', 'BETWEEN', 'SEPARATE', 'REPLY THOUGHT'):
            self.assertNotIn(word, json.dumps(activity))
            self.assertIn(word, json.dumps(block))
        self.assertLess(rows.index(block), rows.index(activity))
        self.assertFalse(any('REPLY THOUGHT' in row.get('text', '') for row in rows if row is not block))
        self.assertIn('ANSWER', json.dumps(rows))

    def test_tables_share_sequence_even_without_or_with_equal_times(self):
        turns, numbers = t.thinking_turns(self.entities())
        self.assertEqual(list(turns), ['a'])
        self.assertEqual([numbers[k] for k in [('message', 'a'), ('tool', 't1'), ('message', 'b'),
                                              ('tool', 't2'), ('message', 'c'), ('message', 'reply')]], list(range(1, 7)))
        thought = t.thinking_table(turns['a'], 'Thinking')
        self.assertEqual([c['label'] for c in thought['columns']], ['Step', 'Time', 'Thinking'])
        self.assertEqual([row['columns'][0] for row in thought['items']], ['1', '3', '5', '6'])
        tools = t.tools_table(t.tool_runs(self.entities())['t1'], 'Activity')
        self.assertEqual(tools['columns'][0]['label'], 'Step')
        self.assertEqual([row['columns'][0] for row in tools['items']], ['2', '4'])
        self.assertTrue(all('Time' in [c['label'] for c in panel['columns']] for panel in (tools, thought)))
        self.assertNotIn('BETWEEN', json.dumps(tools))

    def test_comparable_reported_clock_times_and_separate_tool_duration(self):
        at = 1_763_600_000_000
        self.values['message', 'a']['at_ms'] = at
        self.values['tool', 't1'].update(started_ms=at, duration_ms=2500)
        self.values['tool', 't2'].pop('started_ms')
        turns, _ = t.thinking_turns(self.entities())
        thinking = t.thinking_table(turns['a'], 'Thinking')
        tools = t.tools_table(t.tool_runs(self.entities())['t1'], 'Activity')
        labels = [c['label'] for c in tools['columns']]
        self.assertEqual(tools['items'][0]['columns'][labels.index('Time')], thinking['items'][0]['columns'][1])
        self.assertEqual(tools['items'][0]['columns'][labels.index('Duration')], '2.5s')
        self.assertEqual(tools['items'][1]['columns'][labels.index('Time')], '')
        self.assertEqual(thinking['items'][1]['columns'][1], '')

    def test_view_modes_and_first_position_with_tools_shown_or_hidden(self):
        for tools in ('show', 'summary', 'hide'):
            for thinking in ('show', 'summary', 'hide'):
                with self.subTest(tools=tools, thinking=thinking):
                    rows = self.rows(tools=tools, thinking=thinking)
                    blocks = [r for r in rows if r.get('id') == 'thinking:a']
                    self.assertEqual(len(blocks), int(thinking == 'summary'))
                    if blocks:
                        self.assertFalse(blocks[0]['expanded'])
                    elif thinking == 'show':
                        self.assertEqual(sum(r.get('id', '').startswith('th:') for r in rows), 4)
                    else:
                        self.assertFalse(any('REPLY THOUGHT' in row.get('text', '') for row in rows))
                        expected = 4 + (sum(kind == 'tool' for kind, _ in self.values) if tools == 'hide' else 0)
                        hidden = [b['text'] for row in rows for b in row.get('badges', []) if b.get('text', '').endswith(' hidden')]
                        self.assertEqual(sum(int(text.split()[0]) for text in hidden), expected)

    def test_step_truncation_full_copy_and_literal_details(self):
        text = '**literal** ' + 'x' * 1000 + '\nsecond line'
        self.values['message', 'a']['content'][0]['text'] = text
        turns, _ = t.thinking_turns(self.entities())
        row = t.thinking_table(turns['a'], 'Thinking')['items'][0]
        self.assertIn('…', row['columns'][2])
        self.assertNotIn('\n', row['columns'][2])
        self.assertEqual(row['copy'], text)
        self.assertIn('second line', json.dumps(row['children']))
        self.assertNotIn('markdown', json.dumps(row))

    def test_new_user_resets_sequence_and_read_does_not_mutate(self):
        self.values['message', 'u2'] = {'position': 7, 'role': 'user', 'content': source.text('again')}
        self.values['message', 'd'] = {'position': 8, 'role': 'thought', 'content': source.text('NEXT')}
        before = copy.deepcopy(self.values)
        turns, numbers = t.thinking_turns(self.entities())
        self.assertEqual(list(turns), ['a', 'd'])
        self.assertEqual(numbers['message', 'd'], 1)
        self.rows()
        self.assertEqual(self.values, before)

    def test_recursive_budget_bounds_large_thinking_groups_and_tables(self):
        self.values = {('message', str(i)): {'position': i, 'role': 'thought',
                       'content': source.text(('line ' + str(i) + '\n') * 1000)} for i in range(70)}
        for mode in ('show', 'summary', 'hide'):
            rows = self.rows(thinking=mode)
            self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.BUDGET)
            if mode != 'hide':
                self.assertIn('line 69', json.dumps(rows))
                self.assertIn('omitted', json.dumps(rows))
        turns, _ = t.thinking_turns(self.entities())
        popup = t.thinking_table(turns['0'], 'Thinking')
        self.assertLess(len(json.dumps(popup, ensure_ascii=False).encode()), t.TABLE_BYTES + 2048)
        self.assertIn('pane limit', json.dumps(popup))

    def test_first_thinking_after_a_tool_anchors_outside_activity(self):
        self.values.pop(('message', 'a'))
        rows = self.rows(thinking='summary')
        self.assertLess(next(i for i, row in enumerate(rows) if row.get('id') == 'thinking:b'),
                        next(i for i, row in enumerate(rows) if row.get('id') == 'g:t1'))
        self.assertEqual([eid for eid, _ in t.tool_runs(self.entities())['t1']], ['t1', 't2'])

    def test_popup_command_live_refresh_and_empty_retained_turn(self):
        fixture = source.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        fixture.feed(source.snapshot(self.values))
        core, app = fixture.core, fixture.agents
        reply = core.handlers['agents.thinking']({'resource': 'r2', 'run': 'a', 'row': 'th:b'})
        self.assertEqual(reply['client']['popup']['view'], 'agents-thinking-r2')
        self.assertEqual(reply['client']['popup']['reveal'], 'th:b')
        tools = core.handlers['agents.tools']({'resource': 'r2', 'run': 't1', 'row': 't:t2'})
        self.assertEqual(tools['client']['popup']['reveal'], 't:t2')
        for command, run in (('agents.tools', 't1'), ('agents.thinking', 'a')):
            with self.assertRaises(Exception):
                core.handlers[command]({'resource': 'r2', 'run': run, 'row': []})
        self.assertIn('view/agents-thinking-r2', core.entries)
        panel = app.thinking_panel(core.resources['r2'], 'a')
        self.assertEqual([r['columns'][0] for r in panel['items']], ['1', '3', '5', '6'])
        self.assertIn('no longer', json.dumps(app.thinking_panel(core.resources['r2'], 'missing')))
        updated = copy.deepcopy(self.values)
        updated['message', 'later'] = {'position': 7, 'role': 'thought', 'content': source.text('LIVE UPDATE')}
        fixture.feed(source.snapshot(updated))
        self.assertIn('LIVE UPDATE', json.dumps(core.live['agents-thinking-r2']))
        updated.pop(('message', 'b'))
        updated.pop(('tool', 't2'))
        fixture.feed(source.snapshot(updated))
        stale = core.handlers['agents.thinking']({'resource': 'r2', 'run': 'a', 'row': 'th:b'})
        self.assertNotIn('reveal', stale['client']['popup'])
        stale = core.handlers['agents.tools']({'resource': 'r2', 'run': 't1', 'row': 't:t2'})
        self.assertNotIn('reveal', stale['client']['popup'])
        with self.assertRaises(Exception):
            core.handlers['agents.thinking']({'resource': 'r2'})
        app.publish_gone('r2')
        self.assertNotIn('r2', app.open_thinking)
        self.assertNotIn('r2', app.published_thinking)


if __name__ == '__main__':
    unittest.main()
