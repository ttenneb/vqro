"""Bound sender names and collapsed provenance; no native/core processes."""
import unittest
import json
from pathlib import Path

import test_agent_pane
import agent_transcript


def copy_details(rows, eid):
    header = next(row for row in rows if row.get('id') == 'm:' + eid)
    return next(a['args']['text'] for a in header.get('menu', []) if a.get('label') == 'Copy details')


class SenderNames(unittest.TestCase):
    def test_launcher_fact_binding_names_sender_without_a_kind_claim(self):
        resources = {'r2': {'kind': 'agent', 'name': 'Review partner',
                            'data': {'agent': {'principal': 'p:peer'}}}}
        names = agent_transcript.Names(resources, 'r1')
        value = {'role': 'user', 'origin': {'principal': 'p:peer', 'kind': 'unknown'}}
        self.assertEqual(names.sender(value)[:2], ('Message from Review partner [r2]', 'other_agent'))
        resources['r2']['principal'] = 'p:different'
        self.assertEqual(agent_transcript.Names(resources, 'r1').sender(value)[0], '')

    def test_duplicate_and_lookalike_names_keep_stable_bound_discriminators(self):
        resources = {'r2': {'id': 'r2', 'kind': 'agent', 'name': 'Claude Code', 'principal': 'p:a'},
                     'r3': {'id': 'r3', 'kind': 'agent', 'name': 'Claude Code', 'principal': 'p:b'},
                     'r4': {'id': 'r4', 'kind': 'agent', 'name': 'Clаude Code', 'principal': 'p:c'}}
        names = agent_transcript.Names(resources, 'r1')
        for rid, resource in resources.items():
            value = {'role': 'user', 'origin': {'principal': resource['principal']}}
            self.assertEqual(names.sender(value)[0], f"Message from {resource['name']} [{rid}]")

    def test_real_pi_tool_binding_requires_its_declared_environment_evidence(self):
        # src/bin/vqro-bridge-pi/state.rs::Agent.facts publishes this identity shape, not principal.
        resource = {'id': 'r205', 'kind': 'agent', 'name': 'Pi', 'available': True,
                    'data': {'agent': {'v': 0, 'tool_principal': 'p:pi',
                                      'caps': {'agent': {'tool_principal': 'env'}}}}}
        value = {'role': 'user', 'origin': {'principal': 'p:pi', 'kind': 'unknown'}}
        self.assertEqual(agent_transcript.Names({'r205': resource}, 'r1').sender(value)[0], 'Message from Pi [r205]')
        resource['data']['agent']['caps']['agent'].clear()
        self.assertEqual(agent_transcript.Names({'r205': resource}, 'r1').sender(value)[0], '')

    def test_claims_missing_names_and_ambiguous_bindings_never_name_sender(self):
        resources = {'r2': {'kind': 'agent', 'name': 'Claimed name', 'principal': 'p:other'}}
        origin = {'principal': 'p:peer', 'kind': 'agent', 'agent': 'r2'}
        for extra in ({}, {'r3': {'kind': 'agent', 'principal': 'p:peer'}},
                      {'r3': {'kind': 'agent', 'name': 'A', 'principal': 'p:peer'},
                       'r4': {'kind': 'agent', 'name': 'B', 'data': {'agent': {'principal': 'p:peer'}}}}):
            with self.subTest(extra=extra):
                names = agent_transcript.Names({**resources, **extra}, 'r1')
                self.assertEqual(names.sender({'role': 'user', 'origin': origin})[0], '')
        origin['sender'] = {'principal': 'p:other', 'name': 'Claimed name'}
        self.assertEqual(agent_transcript.Names(resources, 'r1').sender({'role': 'user', 'origin': origin})[0], '')

    def test_explicitly_unavailable_or_stale_binding_cannot_supply_a_known_name(self):
        for flags in ({'available': False}, {'stale': True}):
            resource = {'id': 'r2', 'kind': 'agent', 'name': 'Cached peer', 'principal': 'p:peer', **flags}
            names = agent_transcript.Names({'r2': resource}, 'r1')
            self.assertEqual(names.sender({'role': 'user', 'origin': {'principal': 'p:peer'}})[0], '')
            self.assertEqual(names.sender_name('principal:p:peer'), 'Unnamed sender')

    def test_unknown_filter_key_is_neutral_and_own_input_keeps_its_label(self):
        names = agent_transcript.Names({}, 'r1')
        self.assertEqual(names.sender_name('not-a-sender-key'), 'Unnamed sender')
        self.assertEqual(names.sender_name('user'), 'User input')
        self.assertEqual(names.sender_name('you'), 'You')

    def test_pinned_sender_text_vectors_match_native_spelling_and_safe_details(self):
        vectors = json.loads((Path(__file__).parent / 'fixtures/sender_text.json').read_text())
        for vector in vectors:
            with self.subTest(vector=vector):
                resource = {'id': 'r2', 'kind': 'agent', 'name': vector['input'], 'principal': 'p:peer'}
                names = agent_transcript.Names({'r2': resource}, 'r1')
                value = {'position': 1, 'role': 'user', 'origin': {'principal': 'p:peer', 'extra': vector['input']},
                         'content': test_agent_pane.text('literal'), 'final': True}
                self.assertEqual(names.sender(value)[0], 'Message from ' + vector['escaped'] + ' [r2]')
                rendered = agent_transcript.rows({('message', 'm'): (1, value)}, names)
                text = copy_details(rendered, 'm')
                for char in vector['input']:
                    if ord(char) < 32 or 127 <= ord(char) < 160 or char in '\u00ad\u061c\u200b\u202e\u2066\ufeff\U000e0001\u2028\u2029':
                        self.assertNotIn(char, text)
                self.assertEqual(value['origin']['extra'], vector['input'], 'metadata stays byte-exact')

    def test_details_do_not_become_the_tail_of_an_unframed_large_message(self):
        names = agent_transcript.Names({}, 'r1')
        for body in ('Hello', 'line\n' * 2000 + 'LAST-LINE'):
            value = {'position': 1, 'role': 'user', 'origin': {'principal': 'p:peer'},
                     'content': test_agent_pane.text(body), 'final': True}
            rendered = agent_transcript.rows({('message', 'm'): (1, value)}, names)
            self.assertEqual(rendered[0]['id'], 'm:m')
            self.assertEqual(json.loads(copy_details(rendered, 'm'))['origin'], value['origin'])
            self.assertFalse(any(row.get('id') == 'sender:m' for row in rendered))
            if body != 'Hello':
                self.assertIn('LAST-LINE', json.dumps(rendered[-1]))

    def test_details_are_collapsed_but_preserve_origin_without_rewriting_history(self):
        origin = {'principal': 'p:peer', 'actor': 'extension:agents', 'kind': 'unknown'}
        value = {'position': 1, 'role': 'user', 'final': True, 'delivery': 'd1', 'origin': origin,
                 'content': test_agent_pane.text('Message from unknown sender (unverified)\n\nHello')}
        rendered = agent_transcript.rows({('message', 'm1'): (1, value)}, agent_transcript.Names({}, 'r1'))
        detail = copy_details(rendered, 'm1')
        self.assertEqual(json.loads(detail)['origin'], origin)
        self.assertFalse(any(row.get('id') == 'sender:m1' for row in rendered))
        self.assertEqual(rendered[0]['text'], 'unknown sender?')
        self.assertIn('p:peer', detail)
        self.assertIn('extension:agents', detail)
        self.assertIn('unknown', detail)
        self.assertEqual(value['origin'], origin)
        value['content'] = test_agent_pane.text('from p:peer via extension:agents\nasserted kind: unknown\n\nHello')
        old = agent_transcript.rows({('message', 'old'): (1, value)}, agent_transcript.Names({}, 'r1'))
        self.assertIn('asserted kind: unknown', str(old), 'native historical content is never stripped')
