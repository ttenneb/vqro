"""Relay-52: exact short durations, labelled timing provenance and cross-table link data."""
import json
import sys
import unittest
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agent_transcript as t
import test_agent_thinking as thinking


class ActivityColumns(unittest.TestCase):
    def test_short_native_duration_is_exact_integer_milliseconds(self):
        for ms in (0, 1, 12, 49, 500, 999):
            self.assertEqual(t.tool_time({'duration_ms': ms}), f'{ms} ms')
        self.assertEqual(t.tool_time({'duration_ms': 1000}), '1.0s')
        self.assertIsNone(t.tool_time({'seen_ms': 1000}))

    def test_time_provenance_never_mixes_native_start_finished_and_seen(self):
        at = 1_763_600_000_000
        cases = [({'started_ms': at, 'seen_ms': at + 1000}, t.when(at), 'dim'),
                 ({'seen_ms': at}, t.when(at) + ' seen', 'dim'),
                 ({'historical': True, 'at_ms': at, 'native': {'timestamp': at, 'toolCallId': 'r'}}, t.when(at) + ' finished', 'dim'),
                 ({'at_ms': at, 'seen_ms': at + 1000, 'native': {'timestamp': at, 'toolCallId': 'r'}}, t.when(at) + ' finished', 'dim'),
                 ({'started_ms': at, 'at_ms': at + 1000, 'native': {'timestamp': at + 1000, 'toolCallId': 'r'}}, t.when(at), 'dim'),
                 ({'ended_ms': at, 'seen_ms': at + 1000}, t.when(at) + ' finished', 'dim'),
                 ({'historical': True, 'at_ms': at}, '', 'dim'),
                 ({'at_ms': at}, '', 'dim'),
                 ({'historical': True, 'seen_ms': at}, '', 'dim'),
                 ({}, '', 'dim')]
        for fields, expected, style in cases:
            with self.subTest(fields=fields):
                table = t.tools_table([('t', {'title': 'read', **fields})], 'Activity')
                index = next(i for i, col in enumerate(table['columns']) if col['label'] == 'Time')
                self.assertEqual(table['items'][0]['columns'][index], expected)
                self.assertEqual(table['items'][0]['column_styles'][index], style)
                inline = t.group_row([('t', {'title': 'read', **fields})])
                index = inline['children'][0]['columns'].index('Time')
                self.assertEqual(inline['children'][1]['columns'][index], expected)

    def test_read_default_app_action_requires_a_known_native_input_path(self):
        row = t.tool_row('r', {'title': 'read', 'input': {'path': 'receipt.json'}}, '/private')
        action = next(a for a in row['actions'] if a['text'] == 'open')
        self.assertEqual(action, {'text': 'open', 'command': 'links.open',
                                 'args': {'link': {'kind': 'path', 'text': '/private/receipt.json'}, 'with': 'system'}})
        self.assertTrue(any(m.get('args') == action['args'] for m in row['menu']))
        for value in ({'title': 'read'}, {'title': 'read', 'content': [{'type': 'text', 'text': '/guessed/path'}]}):
            self.assertFalse(any(a.get('args', {}).get('with') == 'system' for a in t.tool_row('r', value).get('actions', [])))
        relative = t.tool_row('r', {'title': 'read', 'input': {'path': 'relative'}})
        self.assertFalse(any(a['text'] == 'open' for a in relative.get('actions', [])))

    def test_step_actions_open_the_other_popup_and_preserve_keyboard_menus(self):
        entities = {key: (1, value) for key, value in thinking.fixture().items()}
        turns, runs, available = t.table_context(entities, 'r2')
        thought = t.thinking_table(turns['a'], 'Thinking', resource='r2', available=available)
        activity = t.tools_table(runs['t1'], 'Activity', resource='r2', available=available)
        for panel, expected_command, target_row, run in ((thought, 'agents.tools', 't:t1', 't1'),
                                                        (activity, 'agents.thinking', 'th:a', 'a')):
            row = panel['items'][0]
            self.assertNotIn('Link',[c['label'] for c in panel['columns']])
            action = next(a for a in row['actions'] if a['text'].startswith('Step '))
            self.assertNotIn('column_actions',row)
            self.assertEqual(action['command'], expected_command)
            self.assertEqual(action['args'], {'resource': 'r2', 'selected_resource': 'r2', 'run': run, 'row': target_row})
            self.assertIn(action, row['actions'])
            self.assertTrue(any(m['command']==action['command'] and m.get('args')==action['args'] for m in row['menu']))
            self.assertNotIn('column_actions', panel.get('requires', []))
        names = t.Names({'r2': {'kind': 'agent'}}, 'r2')
        rows = t.rows(entities, names, view=t.view_settings({'thinking': 'summary'}))
        group = next(r for r in rows if r.get('id') == 'g:t1')
        self.assertEqual(group['children'][1]['actions'][-1]['command'], 'agents.thinking')
        dropdown = next(r for r in rows if r.get('id') == 'thinking:a')
        self.assertEqual(dropdown['children'][1]['actions'][-1]['command'], 'agents.tools')

    def test_multi_target_steps_have_individual_actions_and_menu_entries(self):
        values = thinking.fixture()
        values['tool', 'extra'] = {'position': 2, 'title': 'read'}
        entities = {key: (1, value) for key, value in values.items()}
        turns, _, available = t.table_context(entities, 'r2')
        row = t.thinking_table(turns['a'], 'Thinking', resource='r2', available=available)['items'][0]
        actions=[a for a in row['actions'] if a['text'].startswith('Step ')]
        self.assertEqual([a['args']['row'] for a in actions], ['t:extra', 't:t1'])
        self.assertEqual([m['args']['row'] for m in row['menu'] if m['label'].startswith('Step ')], ['t:extra', 't:t1'])
        self.assertNotIn('column_actions',row)

    def test_budgeted_destinations_never_offer_absent_target_rows(self):
        values = {('message', 'a'): {'position': 0, 'role': 'thought', 'content': [{'type': 'text', 'text': 'THINK'}]}}
        values.update({('tool', f't{i:03}'): {'position': i + 1, 'title': 'read', 'status': 'completed',
                      'input': {'path': f'/private/{i}'}, 'content': [{'type': 'text', 'text': 'x' * 3000}]} for i in range(200)})
        entities = {key: (1, value) for key, value in values.items()}
        raw_turns, _ = t.thinking_turns(entities)
        raw_runs = t.tool_runs(entities)
        raw_activity = t.tools_table(raw_runs['t000'], 'Activity', resource='r2')
        raw_thought = t.thinking_table(raw_turns['a'], 'Thinking', resource='r2')
        raw_present = {row.get('id') for row in raw_activity['items']}
        self.assertTrue(all(a['args']['row'] in raw_present for row in raw_thought['items']
                            for a in row.get('actions', []) if a['command'] == 'agents.tools'),
                        'no unchecked action may target a destination-omitted row')
        turns, runs, available = t.table_context(entities, 'r2')
        activity = t.tools_table(runs['t000'], 'Activity', resource='r2', available=available)
        thought = t.thinking_table(turns['a'], 'Thinking', resource='r2', available=available)
        present_tools = {row.get('id') for row in activity['items']}
        present_thoughts = {row.get('id') for row in thought['items']}
        actions = [a for row in thought['items'] for a in row.get('actions', []) if a['command'] == 'agents.tools']
        self.assertTrue(actions)
        self.assertLess(len(present_tools), 200, 'production budget actually omits targets')
        self.assertTrue(all(a['args']['row'] in present_tools for a in actions))
        self.assertTrue(all(a['args']['row'] in present_thoughts for row in activity['items']
                            for a in row.get('actions', []) if a['command'] == 'agents.thinking'))
        self.assertFalse(any(a['args']['row']=='t:t199' for a in actions),'omitted targets have no Step button')
        self.assertTrue(all(m['args']['row'] in present_tools for row in thought['items'] for m in row.get('menu',[]) if m['command']=='agents.tools'))
        # Retention removes the former first tool: all remaining actions name the new run, not its stale id.
        values.pop(('tool', 't000'))
        entities = {key: (1, value) for key, value in values.items()}
        turns, runs, available = t.table_context(entities, 'r2')
        thought = t.thinking_table(turns['a'], 'Thinking', resource='r2', available=available)
        actions = [a for row in thought['items'] for a in row.get('actions', []) if a['command'] == 'agents.tools']
        self.assertTrue(all(a['args']['run'] == 't001' and a['args']['row'] != 't:t000' for a in actions))

    def test_omitted_thinking_rows_have_no_reciprocal_tool_actions(self):
        values = {}
        for i in range(60):
            values['message', f'a{i}'] = {'position': i * 2, 'role': 'thought',
                                         'content': [{'type': 'text', 'text': str(i) + 'x' * 8000}]}
            values['tool', f't{i}'] = {'position': i * 2 + 1, 'title': 'read'}
        entities = {key: (1, value) for key, value in values.items()}
        turns, runs, available = t.table_context(entities, 'r2')
        thought = t.thinking_table(turns['a0'], 'Thinking', resource='r2', available=available)
        activity = t.tools_table(runs['t0'], 'Activity', resource='r2', available=available)
        present = {row.get('id') for row in thought['items']}
        self.assertLess(len(present), 60)
        actions = [a for row in activity['items'] for a in row.get('actions', []) if a['command'] == 'agents.thinking']
        self.assertTrue(actions)
        self.assertTrue(all(a['args']['row'] in present for a in actions))
        last = next(row for row in activity['items'] if row.get('id') == 't:t59')
        self.assertNotIn('column_actions', last)
        self.assertFalse(any(a['text'].startswith('Step ') for a in last.get('actions',[])))
        self.assertFalse(any(m['label'].startswith('Step ') for m in last.get('menu',[])))

    def test_same_panel_reveal_uses_the_local_client_primitive(self):
        row = {'columns': ['1', '2'], 'column_styles': ['dim', 'dim']}
        t.link_actions(row, {'__links__': [{'kind': 'tools', 'id': 't:other', 'number': 2, 'run': 'unused'}]}, 'r2', 'tools',
                       {('tools', 'unused'): {'t:other'}})
        self.assertEqual(row['actions'][-1], {'text': 'Step 2', 'command': 'client.panel',
                                                   'args': {'action': 'reveal', 'row': 't:other'}})

    def test_large_link_sets_stay_within_existing_panel_and_popup_budgets(self):
        values = {('message', 'a'): {'position': 0, 'role': 'thought', 'content': [{'type': 'text', 'text': 'THINK'}]}}
        values.update({('tool', str(i) + 'x' * 100): {'position': i + 1, 'title': 'read'} for i in range(200)})
        entities = {key: (1, value) for key, value in values.items()}
        rows = t.rows(entities, t.Names({'r2': {'kind': 'agent'}}, 'r2'))
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.BUDGET)
        turns, _ = t.thinking_turns(entities)
        popup = t.thinking_table(turns['a'], 'Thinking', resource='r2')
        self.assertLess(len(json.dumps(popup, ensure_ascii=False).encode()), t.TABLE_BYTES + 2048)

    def test_turn_id_and_link_numbers_are_bidirectional_until_next_thinking(self):
        values = thinking.fixture()
        values['tool', 't1b'] = {'position': 2.5, 'title': 'read'}
        # Item positions are integers; leave room for an extra tool after the first thought.
        for value in values.values():
            value['position'] = int(value['position'] * 10)
        entities = {key: (1, value) for key, value in values.items()}
        turns, runs, available = t.table_context(entities,'r2')
        thought = t.thinking_table(turns['a'], 'Thinking',resource='r2',available=available)
        tools = t.tools_table(runs['t1'], 'Activity',resource='r2',available=available)
        self.assertEqual(thought['columns'][0]['label'], 'Step')
        self.assertEqual(tools['columns'][0]['label'], 'Step')
        jumps=lambda row:[a['text'] for a in row.get('actions',[]) if a['text'].startswith('Step ')]
        self.assertEqual([jumps(row) for row in thought['items']], [['Step 2','Step 3'],['Step 5'],[],[]])
        self.assertEqual([jumps(row) for row in tools['items']], [['Step 1'],['Step 1'],['Step 4']])
        self.assertEqual([row['id'] for row in tools['items']], ['t:t1', 't:t1b', 't:t2'])
        self.assertEqual([row['id'] for row in thought['items']], ['th:a', 'th:b', 'th:c', 'th:reply'])
        values['message', 'new'] = {'position': 70, 'role': 'user', 'content': []}
        values['tool', 'unlinked'] = {'position': 80, 'title': 'read'}
        runs = t.tool_runs({key: (1, value) for key, value in values.items()})
        table = t.tools_table(runs['unlinked'], 'Activity')
        self.assertEqual(jumps(table['items'][0]), [])


if __name__ == '__main__':
    unittest.main()
