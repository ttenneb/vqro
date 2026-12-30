"""Relay143: definite caller-side refusals are not recipient delivery failures."""
import copy
import unittest
from unittest import mock

import test_agent_send_queue as fixture
from vqro_ext import VqroError


class CallerRefusals(unittest.TestCase):
    setUp = fixture.SendQueueTests.setUp
    feed = fixture.SendQueueTests.feed
    args = fixture.SendQueueTests.args

    def configure(self, script=True, agent=False):
        self.core._command_context.interaction = 'script' if script else 'interactive'
        if agent:
            self.core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'principal': 'p:sender'}
            self.core.caller_record = dict(principal='p:sender', actor='p:sender', initiator='p:sender')
        self.resource['data']['agent']['state'] = 'working'
        self.resource['data']['agent']['caps']['agent.send']['modes']['settle'] = {'point': 'settle', 'idle': 'start'}

    def invoke(self, data, *, compose=False, returned=False):
        call = self.core.call
        attempts = []
        def refused(method, args):
            if method != 'resource.invoke':
                return call(method, args)
            attempts.append(copy.deepcopy(args))
            if returned:
                return {'outcome': 'rejected', 'error': {'kind': 'busy', 'message': 'endpoint is not evidenced idle'}}
            raise VqroError('endpoint is not evidenced idle', 'busy', data=data)
        args = self.args() if compose else {'resource': 'r2', 'text': 'private caller refusal'}
        args['mode'] = 'start'
        with mock.patch.object(self.core, 'call', side_effect=refused):
            with self.assertRaises(VqroError) as caught:
                (self.agents.compose if compose else self.core.handlers['agents.send'])(args)
        self.assertEqual(len(attempts), 1, 'no retry after rejection or uncertainty')
        return caught.exception

    def assert_no_recipient_failure(self):
        self.assertFalse(self.agents.send_queue.records)
        self.assertEqual(self.agents.send_queue.status_rows('r2'), [])
        self.assertEqual(self.agents.send_queue.rows('r2', self.agents.modes(self.resource)), [])

    def test_script_busy_start_refusal_is_only_returned_to_caller(self):
        self.configure()
        error = self.invoke({'outcome': 'rejected', 'sent': False})
        self.assertEqual(error.data['outcome'], 'rejected')
        self.assertNotIn('queue_entry', error.data)
        self.assert_no_recipient_failure()

    def test_returned_rejection_is_also_a_caller_only_refusal(self):
        self.configure()
        self.invoke({}, returned=True)
        self.assert_no_recipient_failure()

    def test_bound_agent_refusal_does_not_depend_on_interaction_flag(self):
        self.configure(script=False, agent=True)
        before = copy.deepcopy(self.core.notices)
        self.invoke({'outcome': 'rejected'})
        self.assert_no_recipient_failure()
        self.assertEqual(self.core.notices, before, 'caller-only refusal must not become a recipient UI alert')

    def test_script_composer_refusal_rethrows_and_removes_its_tentative_row(self):
        self.configure()
        self.invoke({'outcome': 'rejected'}, compose=True)
        self.assert_no_recipient_failure()

    def test_busy_refusal_names_explicit_auto_without_changing_omission(self):
        self.configure()
        error = self.invoke({'outcome': 'rejected'})
        self.assertIn('mode "auto"', error.data.get('next', {}).get('text', ''))
        self.assertIn('after', error.data['next']['text'])
        self.assertNotIn('inspect usage', error.data['next']['text'])

    def test_unknown_readiness_is_not_described_as_observed_active_work(self):
        self.configure()
        self.resource['data']['agent']['state'] = 'unknown'
        error = self.invoke({'outcome': 'rejected'})
        self.assertNotIn('is busy', error.data['next']['text'])
        self.assertIn('not confirmed', error.data['next']['text'])

    def test_positive_receipt_cannot_be_discarded_by_a_rejected_outcome(self):
        self.configure()
        call = self.core.call
        def contradictory(method, args):
            if method == 'resource.invoke':
                return {'outcome': 'rejected', 'data': {'receipt': {'stage': 'admitted'}}}
            return call(method, args)
        with mock.patch.object(self.core, 'call', side_effect=contradictory):
            with self.assertRaises(VqroError) as caught:
                self.core.handlers['agents.send']({'resource': 'r2', 'text': 'private admitted', 'mode': 'start'})
        self.assertEqual(caught.exception.data['outcome'], 'indeterminate')
        self.assertIn('do not resend', caught.exception.data['next']['text'])
        self.assertEqual(len(self.agents.send_queue.records), 1)
        self.assertEqual(next(iter(self.agents.send_queue.records.values()))['native_outcome'], 'accepted')

    def test_conflicting_receipt_evidence_is_uncertain_on_both_reply_paths(self):
        evidence = [
            {'receipt': {'stage': stage, 'native': {'request': 'native-written'}}}
            for stage in ('recorded', 'dispatched', 'unknown', 'admitted', 'queued')
        ] + [{'receipt': {'stage': 'unknown'}}, {'receipt': {'stage': 'future-stage'}},
             {'receipt': 'unavailable'}, {'receipt': {'stage': 'rejected', 'native': {'request': 'native-written'}}},
             {'native': {'request': 'native-written'}}, {'operation': 'native-operation'}, {'sent': True}]
        for data in evidence:
            for returned in (False, True):
                with self.subTest(data=data, returned=returned):
                    self.setUp(); self.configure()
                    original = self.core.call
                    def conflicting(method, args):
                        if method != 'resource.invoke':
                            return original(method, args)
                        if returned:
                            return {'outcome': 'rejected', 'error': {'kind': 'busy', 'message': 'late refusal'},
                                    'data': copy.deepcopy(data)}
                        raise VqroError('late refusal', 'busy', data={**copy.deepcopy(data), 'outcome': 'rejected'})
                    with mock.patch.object(self.core, 'call', side_effect=conflicting):
                        with self.assertRaises(VqroError) as caught:
                            self.core.handlers['agents.send']({'resource': 'r2', 'text': 'private uncertain', 'mode': 'start'})
                    error = caught.exception
                    self.assertEqual(len(self.agents.send_queue.records), 1)
                    record = next(iter(self.agents.send_queue.records.values()))
                    self.assertEqual(error.data['delivery'], record['delivery'])
                    self.assertEqual(error.data['outcome'], 'indeterminate')
                    self.assertFalse(error.data.get('caller_refusal'))
                    self.assertFalse(error.data.get('composer_refusal'))
                    self.assertIn('do not resend', error.data['next']['text'])
                    self.assertNotIn('mode "auto"', error.data['next']['text'])

    def test_script_composer_keeps_conflicting_native_correlation(self):
        self.configure()
        original = self.core.call
        def conflicting(method, args):
            if method != 'resource.invoke':
                return original(method, args)
            raise VqroError('late refusal', 'busy', data={'outcome': 'rejected',
                'receipt': {'stage': 'recorded', 'native': {'request': 'native-written'}}})
        with mock.patch.object(self.core, 'call', side_effect=conflicting):
            reply = self.agents.compose(self.args())
        record = self.agents.send_queue.records[reply['delivery']]
        self.assertEqual(self.agents.send_queue.status(record)['outcome'], 'indeterminate')
        self.assertEqual(record['stage'], 'unknown')

    def test_prior_reconciled_evidence_never_gets_resend_guidance(self):
        for stage in ('admitted', 'queued', 'unknown', 'dispatched'):
            with self.subTest(stage=stage):
                self.setUp(); self.configure()
                original = self.core.call
                def conflicting(method, args):
                    if method != 'resource.invoke':
                        return original(method, args)
                    record = self.agents.send_queue.records[args['args']['delivery']]
                    self.agents.send_queue.update(record, stage)
                    raise VqroError('endpoint is not evidenced idle', 'busy', data={'outcome': 'rejected'})
                with mock.patch.object(self.core, 'call', side_effect=conflicting):
                    with self.assertRaises(VqroError) as caught:
                        self.core.handlers['agents.send']({'resource': 'r2', 'text': 'private prior evidence', 'mode': 'start'})
                self.assertEqual(len(self.agents.send_queue.records), 1)
                self.assertEqual(caught.exception.data['outcome'], 'indeterminate')
                self.assertIn('do not resend', caught.exception.data['next']['text'])
                self.assertNotIn('mode "auto"', caught.exception.data['next']['text'])

    def test_kind_or_sent_false_alone_cannot_discard_uncertain_delivery(self):
        for data in (None, {'sent': False}, {'outcome': 'indeterminate'}):
            with self.subTest(data=data):
                self.setUp(); self.configure()
                self.invoke(data)
                self.assertEqual(len(self.agents.send_queue.records), 1)
                self.assertEqual(next(iter(self.agents.send_queue.records.values()))['stage'], 'unknown')

    def test_already_admitted_delivery_is_never_discarded_as_a_caller_refusal(self):
        self.configure()
        record = self.agents.send_queue.admit(self.resource, 'private admitted', 'start', principal='owner')
        self.agents.send_queue.update(record, 'admitted')
        self.agents.send_failure(record, VqroError('late refusal', 'busy', data={'outcome': 'rejected'}), caller_refusal=True)
        self.assertIs(self.agents.send_queue.records[record['delivery']], record)
        self.assertEqual(record['native_outcome'], 'accepted')
        self.assertFalse(self.agents.send_queue.retryable(record))

    def test_interactive_owner_composer_keeps_its_failed_row(self):
        self.configure(script=False)
        self.invoke({'outcome': 'rejected'}, compose=True)
        self.assertEqual(len(self.agents.send_queue.records), 1)
        self.assertEqual(next(iter(self.agents.send_queue.records.values()))['stage'], 'rejected')
        rows = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))
        self.assertEqual(rows[0]['badges'][0]['text'], 'not sent')
        self.assertEqual(rows[0]['icon'], {'name': 'error', 'text': '✗'})

    def test_busy_script_auto_uses_one_declared_native_followup_without_popup(self):
        self.configure()
        with mock.patch.object(self.agents, 'choose_mode', side_effect=AssertionError('script popup')):
            reply = self.core.handlers['agents.send']({'resource': 'r2', 'text': 'private followup', 'mode': 'auto'})
        self.assertEqual(reply['outcome'], 'accepted')
        calls = [args for method, args in self.core.calls if method == 'resource.invoke']
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['args']['mode'], 'settle')

    def test_omitted_script_mode_still_refuses_before_record_or_native_call(self):
        self.configure()
        before = len([1 for method, _ in self.core.calls if method == 'resource.invoke'])
        with self.assertRaises(VqroError):
            self.core.handlers['agents.send']({'resource': 'r2', 'text': 'private omission'})
        self.assert_no_recipient_failure()
        self.assertEqual(len([1 for method, _ in self.core.calls if method == 'resource.invoke']), before)


if __name__ == '__main__':
    unittest.main()
