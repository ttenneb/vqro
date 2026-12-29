"""Actual Pi runtime_notice message shape (src/bin/vqro-bridge-pi/state.rs).

Pure transcript/private FakeCore controls, no native runtime/socket/config effects.
"""
import copy
import json
from pathlib import Path
import sys
import unittest
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions'), str(Path(__file__).resolve().parent)]
import agent_transcript as transcript
import test_agent_pane as pane
snapshot, text = pane.snapshot, pane.text


def retry(position, attempt=1, delay=2000, detail='429 rate limit'):
    # Exactly the canonical message emitted by runtime_notice; the status is NOT
    # a structured field: only its explicitly reported error text contains 429.
    body = 'Native retry scheduled'
    if type(attempt) is int and attempt >= 0: body += f' (attempt {attempt})'
    if type(delay) is int and delay >= 0: body += f' after {delay}ms'
    if detail: body += ': ' + detail
    return {'position': position, 'role': 'system', 'content': text(body), 'final': True,
            'native': {'type': 'auto_retry_start', 'attempt': attempt, 'delayMs': delay, 'success': None}}


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get('children', []))


class RetryNotes(unittest.TestCase):
    def setUp(self):
        self.names = transcript.Names({'agent': {'kind': 'agent', 'name': 'Pi'}}, 'agent')

    def render(self, notes, **settings):
        return transcript.rows({('message', key): (1, value) for key, value in notes}, self.names,
                               view=transcript.view_settings(settings))

    def groups(self, rows):
        return [row for row in rows if row.get('id', '').startswith('retry:')]

    def test_real_shape_is_one_dim_stable_line_updated_from_latest_report(self):
        first = retry(1)
        second = retry(2, 3, 5000)
        one = self.groups(self.render([('n1', first)]))
        many = self.groups(self.render([('n1', first), ('n2', second)]))
        self.assertEqual(len(one), 1)
        self.assertEqual(len(many), 1)
        self.assertEqual(one[0]['id'], many[0]['id'])
        self.assertEqual(many[0]['text'], 'Retrying after rate limit (429) · attempt 3 · next in 5 s')
        self.assertEqual(many[0]['style'], 'dim')
        self.assertFalse(many[0]['expanded'])

    def test_every_original_note_and_full_json_is_expandable_and_copyable(self):
        notes = [('n1', retry(1)), ('n2', retry(2, 2, 125, '429 {"message":"private exact error"}'))]
        before = copy.deepcopy(notes)
        group = self.groups(self.render(notes))[0]
        copies = [row.get('copy') for row in walk(group['children'])]
        for _, value in notes:
            self.assertIn(value['content'][0]['text'], copies)
            self.assertTrue(any(isinstance(payload, str) and payload.startswith('{') and json.loads(payload) == value
                                for payload in copies))
        self.assertEqual(notes, before)

    def test_unknown_fields_omit_parts_and_never_reuse_prior_attempt_delay_or_429(self):
        row = self.groups(self.render([('a', retry(1, 7, 9000)), ('b', retry(2, None, None, ''))]))[0]
        self.assertEqual(row['text'], 'Retrying')
        for attempt, delay in ((True, False), ('2', '1000'), (-1, -1), (1.5, 2.5)):
            with self.subTest(attempt=attempt, delay=delay):
                row = self.groups(self.render([('n', retry(1, attempt, delay, ''))]))[0]
                self.assertEqual(row['text'], 'Retrying')

    def test_non_rate_limit_and_reported_fractional_delay_do_not_invent_status(self):
        row = self.groups(self.render([('n', retry(1, 2, 125, 'native failure mentions item 429 later'))]))[0]
        self.assertEqual(row['text'], 'Retrying · attempt 2 · next in 0.125 s')
        self.assertNotIn('rate limit', row['text'])

    def test_non_retry_system_note_and_next_turn_end_the_group(self):
        for barrier in ({'position': 2, 'role': 'system', 'content': text('Native retry ended; success'),
                         'native': {'type': 'auto_retry_end'}, 'final': True},
                        {'position': 2, 'role': 'system', 'content': text(''), 'final': True},
                        {'position': 2, 'role': 'user', 'content': text('Next turn'), 'final': True},
                        {'position': 2, 'role': 'assistant', 'content': text('Answer'), 'final': True}):
            with self.subTest(barrier=barrier):
                groups = self.groups(self.render([('a', retry(1)), ('break', barrier), ('b', retry(3))]))
                self.assertEqual(len(groups), 2)
                self.assertNotEqual(groups[0]['id'], groups[1]['id'])

    def test_text_alone_and_non_system_roles_are_not_native_retry_evidence(self):
        for role in ('system', 'assistant', 'user'):
            value = retry(1); value['role'] = role
            if role == 'system': value.pop('native')
            with self.subTest(role=role): self.assertEqual(self.groups(self.render([('n', value)])), [])

    def test_rate_status_is_an_explicit_error_code_not_an_arbitrary_number(self):
        for detail in ('4290 rate limit', '429.9 something', 'item 429', 'rate limit unknown'):
            with self.subTest(detail=detail):
                row = self.groups(self.render([('n', retry(1, detail=detail))]))[0]
                self.assertNotIn('(429)', row['text'])
        row = self.groups(self.render([('n', retry(1, 0, 18446744073709551615))]))[0]
        self.assertIn('attempt 0', row['text'])
        self.assertIn('next in 18446744073709551.615 s', row['text'])

    def test_summary_mode_is_already_one_retry_line_not_a_tools_count(self):
        groups = self.groups(self.render([('a', retry(1)), ('b', retry(2, 2))], system='summary'))
        self.assertEqual(len(groups), 1)
        self.assertNotIn('tool', groups[0]['text'])
        self.assertEqual(groups[0]['text'], 'Retrying after rate limit (429) · attempt 2 · next in 2 s')

    def test_raw_json_larger_than_one_copy_payload_is_exact_in_copyable_chunks(self):
        value = retry(1)
        value['native']['future'] = 'λ🧪' * 5000
        row = transcript.retry_row([('n', value)], self.names, {})
        raw = next(child for child in row['children'] if child.get('id') == 'retry-json:n')
        self.assertNotIn('copy', raw)
        self.assertEqual(json.loads(''.join(child['copy'] for child in raw['children'])), value)
        self.assertTrue(all(len(child['copy'].encode()) <= transcript.COPY_BYTES for child in raw['children']))

    def test_large_group_keeps_latest_facts_oldest_newest_details_and_explicit_pane_limit(self):
        notes = [(f'n{i}', retry(i, i, i * 1000, f'429 rate limit {i} ' + 'x' * 600)) for i in range(1, 501)]
        before = copy.deepcopy(notes)
        rows = self.render(notes)
        group = self.groups(rows)[0]
        self.assertEqual(group['text'], 'Retrying after rate limit (429) · attempt 500 · next in 500 s')
        wire = json.dumps(rows, ensure_ascii=False)
        self.assertLessEqual(len(wire.encode()), transcript.BUDGET)
        self.assertIn('omitted (pane limit)', wire)
        self.assertIn('retry-json:n1', wire)
        self.assertIn('retry-json:n500', wire)
        self.assertEqual(notes, before, 'relay-41 omission is display-only, not deletion or rewriting of source facts')

    def test_tools_between_notes_end_consecutive_grouping(self):
        entities = {('message', 'a'): (1, retry(1)), ('tool', 't'): (1, {'position': 2, 'title': 'read', 'status': 'completed'}),
                    ('message', 'b'): (1, retry(3))}
        self.assertEqual(len(self.groups(transcript.rows(entities, self.names))), 2)

    def test_system_hide_retains_raw_note_count(self):
        rows = self.render([('a', retry(1)), ('b', retry(2))], system='hide')
        self.assertEqual(self.groups(rows), [])
        self.assertEqual([b['text'] for row in rows for b in row.get('badges', [])], ['2 hidden'])

    def test_actual_pane_snapshot_updates_in_place_and_does_not_retain_removed_notes(self):
        fixture = pane.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        values = {('message', 'n1'): retry(1)}
        fixture.feed(snapshot(values))
        first = self.groups(fixture.agents.conversation_rows(fixture.core.resources['r2']))[0]
        values['message', 'n2'] = retry(2, 4, 5000)
        fixture.feed(snapshot(values))
        updated = self.groups(fixture.agents.conversation_rows(fixture.core.resources['r2']))[0]
        self.assertEqual(first['id'], updated['id'])
        self.assertIn('attempt 4', updated['text'])
        values.pop(('message', 'n2'))
        fixture.feed(snapshot(values))
        retained = self.groups(fixture.agents.conversation_rows(fixture.core.resources['r2']))[0]
        self.assertIn('attempt 1', retained['text'])
        self.assertNotIn('attempt 4', json.dumps(retained))


if __name__ == '__main__': unittest.main()
