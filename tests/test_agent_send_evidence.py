"""Public agents command evidence; fake core, no processes or live sessions."""
import copy
import unittest
from unittest import mock

import test_agents


class SendEvidenceTests(unittest.TestCase):
    setUp, command, native = test_agents.AgentV0Tests.setUp, test_agents.AgentV0Tests.command, test_agents.AgentV0Tests.native

    def test_interactive_ui_vs_cli_uses_exact_core_connection_not_body_or_owner(self):
        for client, expected in (('tui', 'human'), ('opentui', 'human'), ('text', 'human'), ('vqro-cli', 'tool'), ('sdk', 'tool')):
            with self.subTest(client=client):
                self.core.caller_record = dict(author='client:boot:7', actor='owner', principal='owner', initiator='owner')
                original = self.core.call
                rows = [{'actual_author': 'client:boot:7', 'client': client, 'actor': 'owner'},
                        {'actual_author': 'client:boot:other', 'client': 'tui', 'actor': 'owner'}]
                with mock.patch.object(self.core, 'call', side_effect=lambda method, args: {'clients': rows} if method == 'client.list' else original(method, args)):
                    self.command('send', resource='r2', mode='start', text='hello',
                                 origin={'kind': 'human'}, principal='p:worker', context={'human': True})
                self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': expected})

    def test_unique_core_bound_agent_principal_is_agent_not_owner_or_label(self):
        self.core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'principal': 'p:worker'}
        self.core.caller_record = dict(author='client:boot:9', actor='p:worker', principal='p:worker', initiator='p:worker')
        self.command('send', resource='r2', mode='start', text='hello')
        self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'agent', 'agent': 'r9'})

    def test_missing_ambiguous_or_delegated_identity_never_guesses_agent(self):
        self.core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'principal': 'p:worker'}
        for caller in (None, {}, dict(principal='undeclared'),
                       dict(principal='owner', actor='p:worker', initiator='p:worker'),
                       dict(principal='p:worker', actor='owner', initiator='owner'),
                       dict(principal='p:worker', actor='p:worker', initiator='other')):
            with self.subTest(caller=caller):
                self.core.caller_record = caller
                self.command('send', resource='r2', mode='start', text='hello')
                self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'unknown'})
        self.core.resources['r10'] = dict(self.core.resources['r9'], id='r10')
        self.core.caller_record = dict(principal='p:worker', actor='p:worker', initiator='p:worker')
        self.command('send', resource='r2', mode='start', text='hello')
        self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'unknown'})

    def test_connection_lookup_is_exact_fresh_and_unavailable_or_conflicting_evidence_is_unknown(self):
        self.core.caller_record = dict(author='client:boot:7', actor='owner', principal='owner', initiator='owner')
        for rows in ([], [{'actual_author': 'client:other:7', 'client': 'tui', 'actor': 'owner'}],
                     [{'actual_author': 'client:boot:7', 'client': 'tui', 'actor': 'other'}],
                     [{'actual_author': 'client:boot:7', 'client': 'tui', 'actor': 'owner'}] * 2):
            original = self.core.call
            with mock.patch.object(self.core, 'call', side_effect=lambda method, args: {'clients': rows} if method == 'client.list' else original(method, args)):
                self.command('send', resource='r2', mode='start', text='hello')
            self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'unknown'})
        original = self.core.call
        def disconnected(method, args):
            if method == 'client.list':
                raise EOFError('disconnected')
            return original(method, args)
        with mock.patch.object(self.core, 'call', side_effect=disconnected):
            self.command('send', resource='r2', mode='start', text='hello')
        self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'unknown'})

    def test_agent_binding_takes_precedence_over_interactive_connection_label(self):
        self.core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'principal': 'owner'}
        self.command('send', resource='r2', mode='start', text='hello')
        self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'agent', 'agent': 'r9'})

    def test_send_returns_canonical_mode_declaration_and_current_receipt_without_inventing_stage(self):
        modes = self.core.resources['r2']['data']['agent']['caps']['agent.send']['modes']
        modes['settle'] = {'point': 'would_stop', 'idle': 'start'}
        original = self.core.call
        for stage in ('queued', 'inserted', 'read', 'future_stage', None):
            reply = {'outcome': 'accepted', 'data': {'receipt': {'stage': stage}}} if stage else {'outcome': 'accepted'}
            with mock.patch.object(self.core, 'call', side_effect=lambda method, args: copy.deepcopy(reply) if method == 'resource.invoke' else original(method, args)):
                result = self.command('send', resource='r2', mode='settle', text='hello')
            evidence = result['delivery_evidence']
            self.assertEqual(evidence, {'mode': 'settle', 'label': 'Queue', 'trigger': 'would_stop',
                                        'idle': 'start', 'busy': None, 'receipt_stage': stage})
            self.assertEqual(result.get('data'), reply.get('data'), 'native evidence is preserved')
            notice = self.core.notices[-1][0]
            for word in ('Queue', 'settle', 'would_stop', 'idle=start', stage or 'unknown'):
                self.assertIn(word, notice)

    def test_picker_composer_and_native_queue_show_canonical_names_and_declared_policies(self):
        modes = self.core.resources['r2']['data']['agent']['caps']['agent.send']['modes']
        modes['boundary'] = {'point': 'tool_boundary', 'idle': 'reject'}
        modes['settle'] = {'point': 'would_stop', 'idle': 'start'}
        self.agents.choose_mode(self.core.resources['r2'])
        rows = self.core.live['agents-send-r2']['items']
        for mode in modes:
            row = next(row for row in rows if row.get('args', {}).get('mode') == mode)
            self.assertIn(mode, row['text'])
            self.assertIn('idle=' + modes[mode].get('idle', 'unknown'), row['text'])
            self.assertIn('trigger=' + modes[mode].get('point', 'unknown'), row['text'])
        self.core.resources['r2']['data']['agent']['queue'] = [{'mode': 'settle', 'preview': 'waiting'}]
        bottom = self.agents.bottom_rows(self.core.resources['r2'])
        composer = next(row for row in bottom if row.get('type') == 'composer')
        options = composer['controls'][0]['options']
        for mode in ('boundary', 'settle'):
            option = next(option for option in options if option['value'] == mode)
            self.assertIn(mode, option['label'])
            self.assertIn('idle=' + modes[mode]['idle'], option['label'])
        queue = next(row for row in bottom if row.get('id') == 'queue')
        self.assertIn('Queue (settle)', queue['children'][0]['text'])


if __name__ == '__main__':
    unittest.main()
