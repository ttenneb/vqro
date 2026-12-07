"""Relay-52: exact short durations, labelled timing provenance and cross-table link data."""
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

    def test_turn_id_and_link_numbers_are_bidirectional_until_next_thinking(self):
        values = thinking.fixture()
        values['tool', 't1b'] = {'position': 2.5, 'title': 'read'}
        # Item positions are integers; leave room for an extra tool after the first thought.
        for value in values.values():
            value['position'] = int(value['position'] * 10)
        entities = {key: (1, value) for key, value in values.items()}
        turns, numbers = t.thinking_turns(entities)
        thought = t.thinking_table(turns['a'], 'Thinking')
        tools = t.tools_table(t.tool_runs(entities)['t1'], 'Activity')
        self.assertEqual(thought['columns'][0]['label'], 'Turn ID')
        self.assertEqual(tools['columns'][0]['label'], 'Turn ID')
        ti = next(i for i, c in enumerate(thought['columns']) if c['label'] == 'Link')
        ai = next(i for i, c in enumerate(tools['columns']) if c['label'] == 'Link')
        self.assertEqual([row['columns'][ti] for row in thought['items']], ['2, 3', '5', '', ''])
        self.assertEqual([row['columns'][ai] for row in tools['items']], ['1', '1', '4'])
        self.assertEqual([row['id'] for row in tools['items']], ['t:t1', 't:t1b', 't:t2'])
        self.assertEqual([row['id'] for row in thought['items']], ['th:a', 'th:b', 'th:c', 'th:reply'])
        values['message', 'new'] = {'position': 70, 'role': 'user', 'content': []}
        values['tool', 'unlinked'] = {'position': 80, 'title': 'read'}
        runs = t.tool_runs({key: (1, value) for key, value in values.items()})
        table = t.tools_table(runs['unlinked'], 'Activity')
        self.assertEqual(table['items'][0]['columns'][ai], '')


if __name__ == '__main__':
    unittest.main()
