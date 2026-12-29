"""Passive transcript contracts: pure helpers and text client, no socket/core/backend."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'extensions', 'clients'))
import vqro_client_model as model  # noqa: E402
import vqro_client_transcript as transcript  # noqa: E402
from test_text_client_panels import client  # noqa: E402

with open(os.path.join(ROOT, 'tests', 'fixtures', 'client', 'terminal-transcript.json'), encoding='utf-8') as stream:
    FIXTURE = json.load(stream)


def row(output, **fields):
    return {'type': 'terminal', 'text': 'Caption only', 'transcript': dict(fields, output=output)}


class TerminalTranscript(unittest.TestCase):
    def test_shared_plain_vectors(self):
        for case in FIXTURE['cases']:
            with self.subTest(case=case['name']):
                self.assertEqual(transcript.projection(row(case['output']))['output'], case['plain'])

    def test_command_copy_keeps_quoted_whitespace_and_has_no_ansi_or_synthetic_prefix(self):
        command = "printf 'a\tb'\nnext  command"
        value = transcript.projection(row('\x1b[31mred\x1b[0m\n', command='\x1b[1m' + command + '\x1b[0m', shell=True))
        self.assertEqual(value['command'], command)
        self.assertEqual(value['output'], 'red\n')
        self.assertTrue(value['lines'][0].startswith('$ printf'))
        self.assertFalse(any('\x1b' in line for line in value['lines']))
        plain = transcript.projection(row('done', command='path/to/file', shell=False))
        self.assertEqual(plain['lines'][0], 'path/to/file')

    def test_cut_count_means_omitted_not_threshold_and_bad_counts_do_not_invent_facts(self):
        value = transcript.projection(row('abc', cut_bytes=9000, command='test', command_cut_bytes=7))
        self.assertIn('Output cut at 0.0 KB — 9000 bytes omitted', value['lines'])
        self.assertIn('Command cut — 7 bytes omitted', value['lines'])
        for bad in [True, -1, '42', None, 1 << 64]:
            self.assertFalse(any('bytes omitted' in line for line in transcript.projection(row('abc', cut_bytes=bad))['lines']))

    def test_input_work_and_projected_cells_lines_are_bounded(self):
        value = transcript.projection(row('x' * (transcript.INPUT_BYTES * 4)))
        self.assertEqual(len(value['output']), transcript.INPUT_BYTES)
        self.assertIn('Output preview clipped', value['lines'])
        lines, limited, cells = transcript._project('\t' * transcript.INPUT_BYTES, transcript.CELLS, transcript.LOGICAL_LINES)
        self.assertTrue(limited)
        self.assertEqual(cells, transcript.CELLS)
        self.assertLessEqual(len(''.join(lines)), transcript.CELLS)
        lines, limited, _ = transcript._project('\n' * transcript.INPUT_BYTES, transcript.CELLS, transcript.LOGICAL_LINES)
        self.assertTrue(limited)
        self.assertEqual(len(lines), transcript.LOGICAL_LINES)
        value = transcript.projection(row('tail', command='界' * transcript.INPUT_BYTES))
        self.assertLessEqual(len(value['command'].encode('utf-8')) + len(value['output'].encode('utf-8')), transcript.INPUT_BYTES)
        self.assertIn('Command preview clipped', value['lines'])

    def test_text_client_prints_command_plain_output_and_cut_notice(self):
        rendered = '\n'.join(client(FIXTURE['panel']).view_lines('p'))
        self.assertIn('$ ./check-example', rendered)
        self.assertIn('END OF RECORDED OUTPUT', rendered)
        self.assertIn('1024 bytes omitted', rendered)
        self.assertNotIn('\x1b', rendered)

    def test_text_activation_is_read_only_even_with_accidental_root_action(self):
        value = row('output', command='raw main argument')
        value['command'] = 'client.quit'
        c = client({'items': [value]})
        c.view_lines('p')
        self.assertEqual(c.activate('1', ''), ['Read-only'])

    def test_unknown_and_invalid_shapes_keep_caption_degradation(self):
        self.assertIsNone(transcript.projection({'type': 'future', 'text': 'Legacy'}))
        self.assertIsNone(transcript.projection({'type': 'terminal', 'transcript': {'output': 42}}))
        value = {'type': 'terminal', 'text': 'Caption only', 'transcript': {'output': 42}}
        self.assertIn('Caption only', '\n'.join(client({'items': [value]}).view_lines('p')))
        # The shared legacy model retains the unknown row; only the full client chooses rich projection.
        rows = model.rows({'items': [row('hidden body')]})
        self.assertEqual(rows[0]['item']['type'], 'terminal')
        self.assertEqual(rows[0]['item']['text'], 'Caption only')


if __name__ == '__main__':
    unittest.main()
