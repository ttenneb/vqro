"""Relay-54: one inline Table suffix shape for Activity, Thinking and start-up categories."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agent_transcript as t


class InlineTableButtons(unittest.TestCase):
    def examples(self, startup=None):
        activity = t.group_row([('tool', {'title': 'read', 'status': 'completed'})], resource='r2')
        turns, _ = t.thinking_turns({('message', 'thought'): (1, {'position': 1, 'role': 'thought',
                                                               'content': [{'type': 'text', 'text': 'consider'}]})})
        thinking = t.thinking_group(turns['thought'], 'r2', t.view_settings())
        categories = [row for row in t.startup_rows(startup or {'runtime': {'name': 'Pi'},
                      'skills': [{'name': 'review'}]}, 'r2') if row.get('id') != 'startup:identity']
        return [activity, thinking, *categories]

    def test_all_table_buttons_share_inline_placement_and_keep_their_targets(self):
        for row in self.examples():
            with self.subTest(row=row['id']):
                self.assertEqual(row.get('suffix_position'), 'after_text')
                self.assertEqual(row['actions'][0]['text'], 'Table')
                self.assertEqual(row['actions'][0]['args']['resource'], 'r2')
                self.assertEqual(row['actions'][0]['args']['selected_resource'], 'r2')
                menu = row['menu'][0]
                self.assertEqual(menu['command'], row['actions'][0]['command'])
                self.assertEqual(menu['args'], row['actions'][0]['args'])
                if row['id'].startswith('startup:'):
                    self.assertEqual(row['fallback']['suffix_position'], 'after_text')
                    self.assertEqual(row['fallback']['actions'], row['actions'])

    def test_one_shared_helper_is_used_by_all_summary_kinds(self):
        with patch.object(t, 'inline_table', wraps=t.inline_table) as helper:
            self.examples()
        self.assertEqual({call.args[0] if call.args else call.kwargs['command'] for call in helper.call_args_list},
                         {'agents.tools', 'agents.thinking'})

    def test_large_startup_still_preserves_inline_headings_within_existing_budget(self):
        startup = {'runtime': {'name': 'Pi'}, 'skills': [{'name': f'skill-{i}', 'path': '/' + 'x' * 2000} for i in range(200)]}
        rows = t.startup_rows(startup, 'r2')
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), t.STARTUP_INLINE_BYTES)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], 'startup:identity')
        self.assertNotIn('suffix_position', rows[0])
        self.assertFalse(rows[0].get('expanded'))
        self.assertTrue(any(a.get('args', {}).get('category') == 'skills' for a in rows[0]['menu']))


if __name__ == '__main__':
    unittest.main()
