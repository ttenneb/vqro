"""Bound sender names and collapsed provenance; no native/core processes."""
import unittest

import test_agent_pane
import agent_transcript


class SenderNames(unittest.TestCase):
    def test_launcher_fact_binding_names_sender_without_a_kind_claim(self):
        resources = {'r2': {'kind': 'agent', 'name': 'Review partner',
                            'data': {'agent': {'principal': 'p:peer'}}}}
        names = agent_transcript.Names(resources, 'r1')
        value = {'role': 'user', 'origin': {'principal': 'p:peer', 'kind': 'unknown'}}
        self.assertEqual(names.sender(value)[:2], ('Message from Review partner [r2]', 'other_agent'))
        resources['r2']['principal'] = 'p:different'
        self.assertEqual(agent_transcript.Names(resources, 'r1').sender(value)[0], 'Message from unknown sender')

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
        self.assertEqual(agent_transcript.Names({'r205': resource}, 'r1').sender(value)[0], 'Message from unknown sender')

    def test_claims_missing_names_and_ambiguous_bindings_never_name_sender(self):
        resources = {'r2': {'kind': 'agent', 'name': 'Claimed name', 'principal': 'p:other'}}
        origin = {'principal': 'p:peer', 'kind': 'agent', 'agent': 'r2'}
        for extra in ({}, {'r3': {'kind': 'agent', 'principal': 'p:peer'}},
                      {'r3': {'kind': 'agent', 'name': 'A', 'principal': 'p:peer'},
                       'r4': {'kind': 'agent', 'name': 'B', 'data': {'agent': {'principal': 'p:peer'}}}}):
            with self.subTest(extra=extra):
                names = agent_transcript.Names({**resources, **extra}, 'r1')
                self.assertEqual(names.sender({'role': 'user', 'origin': origin})[0], 'Message from unknown sender')
        origin['sender'] = {'principal': 'p:other', 'name': 'Claimed name'}
        self.assertEqual(agent_transcript.Names(resources, 'r1').sender({'role': 'user', 'origin': origin})[0],
                         'Message from unknown sender')

    def test_details_are_collapsed_but_preserve_origin_without_rewriting_history(self):
        origin = {'principal': 'p:peer', 'actor': 'extension:agents', 'kind': 'unknown'}
        value = {'position': 1, 'role': 'user', 'final': True, 'delivery': 'd1', 'origin': origin,
                 'content': test_agent_pane.text('Message from unknown sender (unverified)\n\nHello')}
        rendered = agent_transcript.rows({('message', 'm1'): (1, value)}, agent_transcript.Names({}, 'r1'))
        detail = next(row for row in rendered if row.get('id') == 'sender:m1')
        self.assertEqual(detail['text'], 'Sender details')
        self.assertFalse(detail['expanded'])
        self.assertIn('p:peer', str(detail['children']))
        self.assertIn('extension:agents', str(detail['children']))
        self.assertIn('unknown', str(detail['children']))
        self.assertEqual(value['origin'], origin)
        value['content'] = test_agent_pane.text('from p:peer via extension:agents\nasserted kind: unknown\n\nHello')
        old = agent_transcript.rows({('message', 'old'): (1, value)}, agent_transcript.Names({}, 'r1'))
        self.assertIn('asserted kind: unknown', str(old), 'native historical content is never stripped')
