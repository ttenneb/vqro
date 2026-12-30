"""Public agents command evidence; fake core, no processes or live sessions."""
import copy
import threading
import unittest
from unittest import mock

import test_agents


class SendEvidenceTests(unittest.TestCase):
    setUp, command, native = test_agents.AgentV0Tests.setUp, test_agents.AgentV0Tests.command, test_agents.AgentV0Tests.native

    def test_unbound_connections_claiming_ui_names_are_only_owner_or_unknown(self):
        for principal, expected in (('owner', 'owner'), ('p:unbound', 'unknown')):
            for client in ('tui', 'opentui', 'text', 'vqro-cli', 'sdk'):
                with self.subTest(principal=principal, client=client):
                    self.core.caller_record = dict(author='client:boot:7', actor=principal, principal=principal, initiator=principal)
                    original = self.core.call
                    rows = [{'actual_author': 'client:boot:7', 'client': client, 'actor': principal}]
                    self.core.calls.clear()
                    command_thread=threading.get_ident(); classification_queries=[]
                    def rpc(method,args):
                        if method=='client.list':
                            # Lease lifecycle may read actual_author in its own thread.
                            # Sender classification must never infer identity from UI labels.
                            if threading.get_ident()==command_thread:classification_queries.append(args)
                            return {'clients':rows}
                        return original(method,args)
                    with mock.patch.object(self.core,'call',side_effect=rpc):
                        self.command('send', resource='r2', mode='start', text='hello',
                                     origin={'kind': 'human'}, principal='owner', context={'human': True})
                    self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': expected})
                    self.assertFalse(classification_queries)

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

    def test_missing_owner_and_owner_shared_with_agents_do_not_guess_owner(self):
        self.core.entries.pop('doc/principals/owner')
        self.command('send', resource='r2', mode='start', text='hello')
        self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'unknown'})
        self.core.entries['doc/principals/owner'] = {'value': 'owner', 'version': 2}
        for rid in ('r9', 'r10'):
            self.core.resources[rid] = {'id': rid, 'kind': 'agent', 'principal': 'owner'}
        self.command('send', resource='r2', mode='start', text='hello')
        self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'unknown'})

    def test_agent_binding_takes_precedence_even_if_the_connection_claims_tui(self):
        for principal in ('owner', 'p:worker'):
            self.core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'principal': principal}
            self.core.caller_record = dict(author='client:boot:7', actor=principal, principal=principal, initiator=principal)
            original = self.core.call
            rows = [{'actual_author': 'client:boot:7', 'client': 'tui', 'actor': principal}]
            with mock.patch.object(self.core, 'call', side_effect=lambda method, args: {'clients': rows} if method == 'client.list' else original(method, args)):
                self.command('send', resource='r2', mode='start', text='hello')
            self.assertEqual(self.native()[-1][1]['args']['origin'], {'kind': 'agent', 'agent': 'r9'})

    def test_owner_kind_still_renders_you_from_core_bound_principal(self):
        from agent_transcript import Names
        self.command('send', resource='r2', mode='start', text='hello')
        origin = self.native()[-1][1]['args']['origin']
        self.assertEqual(origin, {'kind': 'owner'})
        # The adapter/core supplies the actual identity, not send args.
        origin = dict(origin, principal='owner', actor='owner')
        self.assertEqual(Names(self.core.resources, 'r2', 'owner').sender({'role': 'user', 'origin': origin}),
                         ('You', 'you', 'you'))

    def test_unset_owner_still_sends_unknown_and_never_renders_you(self):
        from agent_transcript import Names
        self.core.entries.pop('doc/principals/owner')
        self.core.caller_record = dict(principal='owner-unset', actor='owner-unset', initiator='owner-unset')
        self.command('send', resource='r2', mode='start', text='hello')
        origin = self.native()[-1][1]['args']['origin']
        self.assertEqual(origin, {'kind': 'unknown'})
        origin = dict(origin, principal='owner-unset', actor='extension:agents')
        self.assertEqual(Names(self.core.resources, 'r2', None).sender({'role': 'user', 'origin': origin}),
                         ('', 'you', 'human:undeclared'))

    def test_binding_snapshot_is_locked_and_survives_notification_update_at_unlock(self):
        # A deterministic notification hook runs exactly when the cache lock is released: no sleeps or races.
        self.core.caller_record = dict(principal='p:worker', actor='p:worker', initiator='p:worker')
        self.core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'data': {'agent': {'principal': 'p:worker'}}}
        lock, updated = self.core.cache_lock, []
        test = self
        class GuardedResources(dict):
            def items(resources):
                test.assertTrue(lock._is_owned(), 'the SDK resource cache must be copied under cache_lock')
                return super().items()
        self.core.resources = GuardedResources(self.core.resources)
        class NotificationOnUnlock:
            def __enter__(_):
                lock.acquire()
            def __exit__(_, *_exc):
                lock.release()
                with lock:
                    # Mutate nested facts, remove an endpoint and change owner after the coherent observation.
                    self.core.resources['r9']['data']['agent']['principal'] = 'p:replacement'
                    self.core.resources.pop('r9')
                    self.core.resources['r10'] = {'id': 'r10', 'kind': 'agent', 'principal': 'p:worker'}
                    self.core.entries['doc/principals/owner']['value'] = 'p:worker'
                    updated.append(True)
        self.core.cache_lock = NotificationOnUnlock()
        original_owner = self.core.owner
        def owner():
            self.assertTrue(lock._is_owned(), 'owner and agent bindings must share the cache observation')
            return original_owner()
        with mock.patch.object(self.core, 'owner', side_effect=owner):
            origin = self.agents.send_origin()
        self.assertEqual(updated, [True])
        self.assertEqual(origin, {'kind': 'agent', 'agent': 'r9'}, 'classification must use copied facts, not updated cache')
        self.assertNotIn('r9', self.core.resources)
        self.assertEqual(self.native(), [])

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
            self.assertNotIn('receipt=', notice)
            self.assertNotIn('idle=', notice)
            self.assertNotIn('would_stop', notice)
            self.assertTrue(notice)
            from agent_wording import delivery_words
            self.assertIn('trigger=would_stop', str(delivery_words('settle', modes['settle'])['technical']))

    def test_delivery_details_live_in_pane_options_not_beside_the_composer(self):
        resource = self.core.resources['r2']
        modes = resource['data']['agent']['caps']['agent.send']['modes']
        modes['settle'] = {'point': 'would_stop', 'idle': 'start'}
        for state in ('idle', 'running', 'unknown'):
            resource['data']['agent']['state'] = state
            with self.subTest(state=state):
                bottom = self.agents.bottom_rows(resource)
                self.assertFalse(any(row.get('id') == 'delivery-modes' for row in bottom))
                self.assertFalse(any('trigger=' in row.get('text', '') for row in bottom))
                self.assertTrue(any(row.get('type') == 'composer' for row in bottom))
                self.command('pane', resource='r2')
                items = self.core.live['agents-pane-r2']['items']
                section = next(row for row in items if row.get('id') == 'delivery-details')
                self.assertFalse(section['expanded'])
                self.assertFalse(any(row.get('id', '').startswith('delivery-mode-') for row in items))
                details = section['children']
                for mode, descriptor in modes.items():
                    row = next(row for row in details if row.get('id') == 'delivery-mode-' + mode)
                    from agent_wording import delivery_words
                    wording = delivery_words(mode, descriptor)
                    self.assertEqual(row['text'], wording['summary'])
                    self.assertNotIn('trigger=', row['text'])
                    self.assertFalse(row['expanded'])
                    self.assertIn('trigger=' + descriptor.get('point', 'unknown'), str(row['children']))
                    self.assertIn('idle=' + descriptor.get('idle', 'unknown'), str(row['children']))
                    self.assertEqual(row['children'][0]['children'], wording['technical'])
                self.assertEqual(self.native(), [], 'opening details never sends input')

    def test_picker_composer_and_delivery_details_show_declared_policies(self):
        modes = self.core.resources['r2']['data']['agent']['caps']['agent.send']['modes']
        modes['boundary'] = {'point': 'tool_boundary', 'idle': 'reject'}
        modes['settle'] = {'point': 'would_stop', 'idle': 'start'}
        self.agents.choose_mode(self.core.resources['r2'])
        rows = self.core.live['agents-send-r2']['items']
        for mode in modes:
            row = next(row for row in rows if row.get('args', {}).get('mode') == mode)
            from agent_wording import delivery_option
            self.assertEqual(row['text'], delivery_option(mode, modes[mode])['label'])
            self.assertEqual(row['hint'], delivery_option(mode, modes[mode])['hint'])
            self.assertNotIn('trigger=', row['text'])
            self.assertNotIn('idle=', row['text'])
        self.core.resources['r2']['data']['agent']['queue'] = [{'mode': 'settle', 'preview': 'waiting'}]
        bottom = self.agents.bottom_rows(self.core.resources['r2'])
        composer = next(row for row in bottom if row.get('type') == 'composer')
        options = composer['controls'][0]['options']
        for mode in ('boundary', 'settle'):
            option = next(option for option in options if option['value'] == mode)
            self.assertEqual(option['label'], delivery_option(mode, modes[mode])['label'])
            self.assertEqual(option['hint'], delivery_option(mode, modes[mode])['hint'])
            self.assertNotIn('idle=', option['label'])
        summary = next(row for row in bottom if row.get('id') == 'send-queue')
        self.assertEqual(summary['text'], 'Queue 1')
        self.assertTrue(summary['expanded'])
        self.assertIn('after turn', str(summary))
        self.assertNotIn('trigger=', str(summary))
        self.assertEqual(summary['menu'][0]['command'], 'agents.clear_queue')
        self.assertFalse(any('trigger=' in row.get('text', '') for row in bottom))
        details = self.agents.gear_panel(self.core.resources['r2'])
        delivery = next(row for row in details['items'] if row.get('id') == 'delivery-details')
        self.assertFalse(delivery['expanded'])
        queue = next(row for row in delivery['children'] if row.get('id') == 'queue')
        self.assertIn('Queue (before it stops)', queue['children'][0]['text'])
        self.assertNotIn('trigger=', queue['children'][0]['text'])


if __name__ == '__main__':
    unittest.main()
