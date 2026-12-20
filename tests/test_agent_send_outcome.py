"""Send receipts survive expired optional UI work; no live endpoints or timing sleeps."""
import threading
import unittest
from unittest.mock import patch

import test_agent_send_queue as queue_tests
import test_vqro_ext as sdk_tests
from vqro_ext import VqroError


class SendOutcomeTests(unittest.TestCase):
    setUp = queue_tests.SendQueueTests.setUp
    feed = queue_tests.SendQueueTests.feed
    args = queue_tests.SendQueueTests.args

    def test_expired_notify_cannot_erase_accepted_native_send(self):
        sdk, wire = sdk_tests.InvocationAttribution().vqro(None)
        sdk._command_context.deadline = 1.0
        clock, native = [0.0], []
        original = self.core.call
        def call(method, args):
            if method == 'resource.invoke':
                native.append(args)
                clock[0] = 2.0  # The ACK is observed before the optional notice is attempted.
                return {'outcome': 'accepted', 'data': {'receipt': {'stage': 'admitted'}}}
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=call), patch.object(
                self.core, 'notify', side_effect=lambda text, style=None: sdk.call('ui.notify', {'text': text})), patch(
                'vqro_ext.time.monotonic', side_effect=lambda: clock[0]):
            reply = self.core.handlers['agents.send']({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
        self.assertEqual(reply['outcome'], 'accepted')
        self.assertEqual(reply['notification'], {'outcome': 'failed', 'kind': 'timeout'})
        self.assertEqual(reply['delivery'], native[0]['args']['delivery'])
        self.assertEqual(len(native), 1)
        self.assertEqual(wire, [])
        status = self.core.handlers['agents.delivery_status']({'resource': 'r2', 'delivery': reply['delivery']})
        self.assertEqual((status['outcome'], status['stage']), ('accepted', 'admitted'))

    def test_registered_send_keeps_original_indeterminate_error_when_error_notice_expires(self):
        sdk, wire = sdk_tests.InvocationAttribution().vqro(None)
        sdk._command_context.deadline = 1.0
        original_error = VqroError('native send outcome indeterminate', 'timeout',
                                   data={'outcome': 'indeterminate', 'sent': True})
        with patch.object(self.agents, 'invoke_agent', side_effect=original_error) as native, patch.object(
                self.core, 'notify', side_effect=lambda text, style=None: sdk.call('ui.notify', {'text': text})), patch(
                'vqro_ext.time.monotonic', return_value=2.0):
            with self.assertRaises(VqroError) as caught:
                self.core.handlers['agents.send']({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
        self.assertIs(caught.exception, original_error)
        self.assertEqual(caught.exception.data['outcome'], 'indeterminate')
        self.assertIs(caught.exception.data['sent'], True)
        self.assertIn('delivery', caught.exception.data)
        self.assertNotIn('not sent', str(caught.exception))
        self.assertEqual(native.call_count, 1)
        self.assertEqual(wire, [])

    def test_same_delivery_resend_returns_status_even_when_agent_unavailable(self):
        first = self.agents.send({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
        self.resource['available'] = False
        self.core.calls.clear()
        again = self.agents.send({'resource': 'r2', 'delivery': first['delivery'], 'mode': 'start', 'text': 'fixture'})
        self.assertEqual(again['delivery'], first['delivery'])
        self.assertEqual(again['outcome'], 'accepted')
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_duplicate_while_first_send_in_flight_does_not_invoke_twice(self):
        entered, release = threading.Event(), threading.Event()
        native, replies = [], []
        original = self.core.call
        def call(method, args):
            if method == 'resource.invoke':
                native.append(args)
                entered.set()
                self.assertTrue(release.wait(2))
                return {'outcome': 'accepted'}
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=call):
            thread = threading.Thread(target=lambda: replies.append(self.agents.send(
                {'resource': 'r2', 'mode': 'start', 'text': 'fixture'})))
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                duplicate = self.agents.send({'resource': 'r2', 'delivery': native[0]['args']['delivery']})
                self.assertIn(duplicate['outcome'], ('recorded', 'dispatched', 'indeterminate'))
            finally:
                release.set()
                thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(native), 1)
        self.assertEqual(len(replies), 1)

    def test_unknown_or_wrong_resource_delivery_never_sends(self):
        first = self.agents.send({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
        self.core.calls.clear()
        for args in ({'resource': 'r2', 'delivery': 'd:missing'},
                     {'resource': 'other', 'delivery': first['delivery']}):
            with self.assertRaises(VqroError) as error:
                self.agents.send(dict(args, mode='start', text='fixture'))
            self.assertNotIn('nothing sent', str(error.exception))
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_lookup_reconciles_late_receipt_and_admitted_retry_is_read_only(self):
        first = self.agents.compose(self.args())
        delivery = first['delivery']
        from test_agent_pane import line
        self.feed(line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': delivery, 'rev': 1,
                        'value': {'delivery': delivery, 'stage': 'inserted'}}))
        self.core.calls.clear()
        status = self.core.handlers['agents.delivery_status']({'resource': 'r2', 'delivery': delivery})
        retry = self.agents.send_retry({'resource': 'r2', 'delivery': delivery, 'confirm': True})
        self.assertEqual((status['stage'], retry['stage']), ('inserted', 'inserted'))
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_post_send_composer_publication_failure_preserves_admission(self):
        original = self.core.call
        def call(method, args):
            if method == 'resource.invoke':
                self.core.publish = lambda *_: (_ for _ in ()).throw(VqroError(
                    'callback budget expired; request not sent', 'timeout', data={'sent': False}))
                return {'outcome': 'accepted', 'data': {'receipt': {'stage': 'admitted'}}}
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=call):
            reply = self.agents.compose(self.args())
        self.assertEqual(self.agents.send_queue.records[reply['delivery']]['stage'], 'admitted')
        self.assertEqual(reply['publication']['outcome'], 'failed')

    def test_losing_placement_evidence_does_not_erase_native_admission_or_allow_retry(self):
        first = self.agents.send({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
        self.resource['available'] = False
        self.agents.send_queue.reconcile(self.resource, {}, False)
        self.core.calls.clear()
        status = self.agents.delivery_status({'resource': 'r2', 'delivery': first['delivery']})
        again = self.agents.send_retry({'resource': 'r2', 'delivery': first['delivery'], 'confirm': True})
        self.assertEqual((status['outcome'], status['stage']), ('accepted', 'unknown'))
        self.assertEqual(again, status)
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_async_admission_survives_placement_loss_and_fences_retry(self):
        original = self.core.call
        with patch.object(self.core, 'call', side_effect=lambda method, args: {
                'outcome': 'dispatched', 'data': {'receipt': {'stage': 'recorded'}}}
                if method == 'resource.invoke' else original(method, args)):
            sent = self.agents.send({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
        from test_agent_pane import line
        self.feed(line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': sent['delivery'], 'rev': 1,
                        'value': {'delivery': sent['delivery'], 'stage': 'admitted'}}))
        self.resource['available'] = False
        self.agents.send_queue.reconcile(self.resource, {}, False)
        status = self.agents.delivery_status({'resource': 'r2', 'delivery': sent['delivery']})
        self.assertEqual((status['outcome'], status['stage']), ('accepted', 'unknown'))
        record = self.agents.send_queue.records[sent['delivery']]
        self.assertFalse(self.agents.send_queue.retryable(record))
        self.assertEqual(self.agents.send_retry({'resource': 'r2', 'delivery': sent['delivery'], 'confirm': True}), status)
        self.assertFalse(any(action.get('text') == 'Retry' for row in self.agents.send_queue.rows('r2', {})
                             for action in row.get('actions', [])))

    def test_receipt_before_invoke_reply_survives_timeout_or_weaker_reply(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout):
                self.setUp()
                original = self.core.call
                def call(method, args):
                    if method != 'resource.invoke':
                        return original(method, args)
                    from test_agent_pane import line
                    delivery = args['args']['delivery']
                    self.feed(line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': delivery, 'rev': 1,
                                    'value': {'delivery': delivery, 'stage': 'admitted'}}))
                    if timeout:
                        raise VqroError('fixture lost invoke reply', 'timeout',
                                        data={'outcome': 'indeterminate', 'sent': True})
                    return {'outcome': 'dispatched', 'data': {'receipt': {'stage': 'recorded'}}}
                with patch.object(self.core, 'call', side_effect=call):
                    if timeout:
                        with self.assertRaises(VqroError) as error:
                            self.agents.send({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
                        delivery = error.exception.data['delivery']
                    else:
                        delivery = self.agents.send({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})['delivery']
                self.resource['available'] = False
                self.agents.send_queue.reconcile(self.resource, {}, False)
                status = self.agents.delivery_status({'resource': 'r2', 'delivery': delivery})
                self.assertEqual(status['outcome'], 'accepted')
                self.assertFalse(self.agents.send_queue.retryable(self.agents.send_queue.records[delivery]))

    def test_retained_delivery_lookups_are_scoped_to_submitter_or_current_owner(self):
        self.core.caller_record = {'principal': 'p:submitter', 'actor': 'p:submitter', 'initiator': 'p:submitter'}
        sent = self.core.handlers['agents.send']({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
        args = {'resource': 'r2', 'delivery': sent['delivery']}
        own = self.core.handlers['agents.delivery_status'](args)
        self.assertEqual(own['outcome'], 'accepted')
        self.core.calls.clear()
        for principal in ('p:other', 'undeclared', None):
            with self.subTest(principal=principal):
                self.core.caller_record = {'principal': principal, 'actor': principal, 'initiator': principal}
                for command in ('delivery_status', 'send', 'compose', 'send_retry', 'send_edit'):
                    with self.assertRaises(VqroError) as error:
                        self.core.handlers['agents.' + command](dict(args, principal='p:submitter', confirm=True))
                    self.assertEqual(error.exception.kind, 'not_found')
                    self.assertEqual(error.exception.data, {'outcome': 'indeterminate'})
        self.core.caller_record = {'principal': 'owner', 'actor': 'owner', 'initiator': 'owner'}
        self.assertEqual(self.core.handlers['agents.delivery_status'](args), own)
        self.core.entries['doc/principals/owner']['value'] = 'p:new-owner'
        with self.assertRaises(VqroError):
            self.core.handlers['agents.delivery_status'](args)
        self.core.caller_record = {'principal': 'p:new-owner', 'actor': 'p:new-owner', 'initiator': 'p:new-owner'}
        self.assertEqual(self.core.handlers['agents.delivery_status'](args), own)
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_composer_retains_its_own_authenticated_submitter(self):
        self.core.caller_record = {'principal': 'p:submitter', 'actor': 'p:submitter', 'initiator': 'p:submitter'}
        sent = self.agents.compose(self.args())
        args = {'resource': 'r2', 'delivery': sent['delivery']}
        self.assertEqual(self.agents.delivery_status(args)['outcome'], 'accepted')
        self.core.caller_record = {'principal': 'p:other', 'actor': 'p:other', 'initiator': 'p:other'}
        with self.assertRaises(VqroError):
            self.agents.delivery_status(args)

    def test_pre_dispatch_proof_and_uncertain_send_have_delivery_ids(self):
        for data, stage in (({'outcome': 'rejected', 'sent': False}, 'rejected'),
                            ({'outcome': 'indeterminate', 'sent': True}, 'unknown'), (None, 'unknown')):
            with self.subTest(data=data), patch.object(self.agents, 'invoke_agent', side_effect=VqroError(
                    'fixture send transport failure', 'timeout', data=data)):
                with self.assertRaises(VqroError) as error:
                    self.agents.send({'resource': 'r2', 'mode': 'start', 'text': 'fixture'})
            delivery = error.exception.data['delivery']
            self.assertEqual(self.agents.send_queue.records[delivery]['stage'], stage)


if __name__ == '__main__':
    unittest.main()
