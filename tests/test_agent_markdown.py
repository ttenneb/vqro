"""Assistant markdown conventions and independently rendered row boundaries."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_transcript as t


class AssistantMarkdown(unittest.TestCase):
    def test_runtime_and_role_conventions_preserve_source(self):
        for app in ('pi', 'claude', 'codex', 'unknown'):
            names = t.Names({'r': {'kind': 'agent', 'status': {'app': app}}}, 'r')
            for role in ('assistant', 'user', 'system', 'thought', 'tool'):
                with self.subTest(app=app, role=role):
                    value = {'role': role, 'content': [{'type': 'text', 'text': '**source**'}]}
                    rows = t.message_rows('m', value, names, {})
                    self.assertEqual(rows[0]['copy'], '**source**')
                    self.assertEqual(rows[1].get('format') == 'markdown',
                                     role == 'assistant' and app != 'unknown')
                    self.assertNotIn('format', value['content'][0])

    def test_headless_claude_native_facts_and_truncated_source_copy(self):
        names = t.Names({'r': {'kind': 'agent', 'data': {'agent': {'_claude': {}}}}}, 'r')
        text = '```\n' + 'source\n' * 100 + '```'
        with patch.object(t, 'MARKDOWN_ROW_BYTES', 128):
            rows = t.message_rows('m', {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}, names, {})
        self.assertEqual(rows[0]['copy'], text)
        self.assertEqual(rows[1]['format'], 'markdown')
        self.assertIn('omitted', rows[1]['text'])

    def test_paragraph_boundaries_preserve_table_and_code(self):
        table = '| a | b |\n|---|---|\n' + '| x | y |\n' * 5
        code = '```python\n' + 'print(1)\n\n' * 5 + '```'
        with patch.object(t, 'MARKDOWN_ROW_BYTES', 120):
            rows = t.markdown_rows('intro\n\n' + table + '\n' + code + '\n\noutro')
        self.assertTrue(any(table.strip() in row['text'] for row in rows))
        self.assertTrue(any(code in row['text'] for row in rows))
        self.assertTrue(all(row['text'].count('```') % 2 == 0 for row in rows))

    def test_oversized_structures_are_one_truncated_row(self):
        for text in ('| a | b |\n|---|---|\n' + '| x | y |\n' * 100,
                     '```\n' + 'code\n' * 100 + '```'):
            with patch.object(t, 'MARKDOWN_ROW_BYTES', 128):
                rows = t.markdown_rows(text)
            self.assertEqual(len(rows), 1)
            self.assertLessEqual(len(rows[0]['text'].encode()), 128)
            self.assertIn('omitted', rows[0]['text'])


if __name__ == '__main__':
    unittest.main()
