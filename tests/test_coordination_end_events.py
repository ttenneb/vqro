"""Generic end-event retention over fake public RPC; no native/core qualification."""
import copy
import unittest

from test_coordination_service import FakeExtension
from test_coordination_engine import resource
from coordination import CoordinationService
from coordination_policy import PolicyError
from coordination_store import StoreError


class EndEventRetentionTests(unittest.TestCase):
    def setUp(self):
        self.ext = FakeExtension()
        self.ext.resources = {'r1': resource('r1'), 'r2': resource('r2')}
        for rid, row in self.ext.resources.items():
            row.update(provider='fixture', instance='provider-1', backend_ref={'id': rid})
        self.ext.resources['r2']['incarnation'] = 'i2'
        self.ext.resources['r2']['data']['agent']['session'] = {'id': 's2'}
        self.service = CoordinationService(self.ext)
        self.n = 0
        op = self.op()
        self.sent = self.call('inbox.send', {'op': op, 'submission': op, 'to': 'r1',
                              'mode': 'start', 'content': [{'type': 'text', 'text': 'pending exact predecessor'}]})
        self.assertEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'live')
        self.assertFalse(self.service.engine.launch_notices.tracked)

    def call(self, name, args):
        return self.service.handle('command.invoke', {'name': 'coord.' + name, 'args': args,
                    'caller': 'client:fixture:1', 'author': 'client:fixture:1', 'actor': 'p:owner',
                    'principal': 'p:owner', 'initiator': 'p:owner', 'invocation': 'fixture-proof'})

    def op(self):
        self.n += 1
        return self.call('inbox.window', {})['epoch'] + ':end-event-' + str(self.n)

    def ended(self):
        row = copy.deepcopy(self.ext.resources['r1'])
        row['data']['agent']['lifecycle'] = 'ended'
        row['available'] = False
        return row

    def observe(self, row, *, cache=True):
        if cache:
            self.ext.resources['r1'] = copy.deepcopy(row)
        self.service.on_event('resource', copy.deepcopy(row))

    def gone(self):
        self.ext.resources.pop('r1', None)
        self.service.on_event('resource.removed', {'id': 'r1', 'reason': {'reason': 'exited'}})

    def handover(self, *, incarnation='i1', deliveries=None):
        return self.call('handover', {'op': self.op(),
                'from': {'agent': 'r1', 'incarnation': incarnation},
                'to': {'agent': 'r2', 'incarnation': 'i2'},
                'deliveries': [self.sent['delivery']] if deliveries is None else deliveries})

    def assert_ended(self):
        stone = self.service.engine.tombstones()['r1']
        self.assertEqual(stone['lifecycle'], 'ended')
        self.assertEqual(stone['last_evidence'], 'native_ended')
        self.assertEqual(stone['identity']['incarnation'], 'i1')

    def test_positive_end_is_durable_at_event_without_periodic_sweep(self):
        self.observe(self.ended())
        self.assert_ended()
        self.assertTrue(any(key.startswith('agents/') for key in self.ext.vqro.store.snapshot()))

    def test_end_then_gone_before_sweep_survives_restart_and_allows_exact_handover(self):
        self.observe(self.ended())
        self.gone()
        old_store = self.ext.vqro.store
        replacement = FakeExtension()
        replacement.resources = copy.deepcopy(self.ext.resources)
        replacement.vqro.store = old_store
        self.ext = replacement
        self.service = CoordinationService(replacement)
        try:
            result = self.handover()
        except PolicyError as error:
            self.fail('positive exact end was lost before handover after gone/restart: ' + str(error))
        self.assert_ended()
        self.assertEqual(result['reason'], 'handover_pending')
        self.assertEqual(self.service.engine.get(self.sent['delivery'])['to']['agent'], 'r2')
        self.assertEqual(self.service.engine.permits, set())
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))

    def test_end_then_gone_during_deferred_bootstrap_is_retained(self):
        ended = self.ended()
        replacement = FakeExtension()
        replacement.resources = copy.deepcopy(self.ext.resources)
        replacement.vqro.store = self.ext.vqro.store
        self.ext = replacement
        self.service = CoordinationService(replacement, defer_bootstrap=True)
        self.assertIsNone(self.service.engine)
        self.observe(ended)
        self.gone()
        self.service._bootstrap()
        self.assertEqual(self.service.bootstrap_state, 'ready')
        self.assert_ended()

    def test_positive_payload_is_not_lost_when_cache_already_advanced_to_gone(self):
        ended = self.ended()
        self.ext.resources.pop('r1')
        self.observe(ended, cache=False)
        self.assert_ended()

    def test_removal_reason_or_absence_alone_never_proves_native_end(self):
        self.gone()
        self.assertNotEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'ended')
        with self.assertRaises(PolicyError):
            self.handover()

    def test_old_incarnation_event_cannot_end_new_live_incarnation(self):
        ended = self.ended()
        ended['incarnation'] = 'obsolete'
        self.observe(ended, cache=False)
        self.assertEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'live')
        with self.assertRaises(PolicyError):
            self.handover()

    def test_different_provider_instance_event_cannot_end_saved_identity(self):
        ended = self.ended()
        ended['instance'] = 'other-provider-generation'
        self.observe(ended, cache=False)
        self.assertEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'live')

    def test_delayed_old_event_cannot_end_current_replacement(self):
        ended = self.ended()
        self.ext.resources['r1']['incarnation'] = 'replacement'
        self.observe(ended, cache=False)
        self.assertEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'live')

    def test_unavailable_disconnected_or_unknown_is_not_positive_end(self):
        for lifecycle in ('live', 'disconnected', 'unknown'):
            with self.subTest(lifecycle=lifecycle):
                row = self.ended()
                row['data']['agent']['lifecycle'] = lifecycle
                self.observe(row)
                self.assertNotEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'ended')

    def test_duplicate_end_does_not_rewrite_retained_evidence(self):
        ended = self.ended()
        self.observe(ended)
        self.assert_ended()
        before = self.ext.vqro.store.snapshot()
        self.observe(ended)
        self.assertEqual(self.ext.vqro.store.snapshot(), before)

    def test_bootstrap_capture_overflow_is_bounded_reported_and_not_published(self):
        replacement = FakeExtension()
        replacement.resources = copy.deepcopy(self.ext.resources)
        replacement.vqro.store = self.ext.vqro.store
        self.ext = replacement
        self.service = CoordinationService(replacement, defer_bootstrap=True)
        for number in range(513):
            ended = self.ended()
            ended['id'] = 'event-' + str(number)
            self.service.on_event('resource', ended)
        self.assertLessEqual(len(self.service._end_boot_events), 512)
        self.service._bootstrap()
        self.assertIsNone(self.service.engine)
        self.assertEqual(self.service.bootstrap_state, 'failed')
        self.assertTrue(any('capture bound' in str(row) for row in self.ext.logs))

    def test_unknown_end_identity_during_bootstrap_is_reported_and_not_published(self):
        ended = self.ended()
        ended.pop('incarnation')
        replacement = FakeExtension()
        replacement.resources = copy.deepcopy(self.ext.resources)
        replacement.vqro.store = self.ext.vqro.store
        self.ext = replacement
        self.service = CoordinationService(replacement, defer_bootstrap=True)
        self.service.on_event('resource', ended)
        self.service._bootstrap()
        self.assertIsNone(self.service.engine)
        self.assertEqual(self.service.bootstrap_state, 'failed')
        self.assertTrue(any('exact identity' in str(row) for row in self.ext.logs))

    def test_failed_end_commit_never_changes_durable_tombstone_or_pending_intent(self):
        ended = self.ended()
        before = self.ext.vqro.store.snapshot()
        original = self.ext.vqro.call
        def refuse(method, params=None):
            if method == 'operational.apply':
                raise StoreError('io', 'fixture definite before-write failure')
            return original(method, params)
        self.ext.vqro.call = refuse
        with self.assertRaises(StoreError):
            self.observe(ended)
        self.ext.vqro.call = original
        self.assertEqual(self.ext.vqro.store.snapshot(), before)
        self.assertEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'live')
        self.assertEqual(self.service.engine.get(self.sent['delivery'])['to']['agent'], 'r1')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))
        self.assertTrue(any('write unconfirmed' in str(row) for row in self.ext.logs))

    def test_unknown_end_schema_cannot_be_promoted_by_fallback_sweep(self):
        for version in (False, 1, '0'):
            with self.subTest(version=version):
                ended = self.ended()
                ended['data']['agent']['v'] = version
                self.observe(ended)
                self.service.engine.lifecycle_sweep()
                self.assertNotEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'ended')

    def test_sweep_cannot_attribute_a_replacement_end_to_old_identity(self):
        self.ext.resources['r1']['incarnation'] = 'replacement'
        self.ext.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        self.service.engine.lifecycle_sweep()
        stone = self.service.engine.tombstones()['r1']
        self.assertNotEqual(stone['lifecycle'], 'ended')
        self.assertIsNone(stone['last_evidence'])

    def test_retained_end_for_old_incarnation_does_not_authorize_other_incarnation(self):
        # Existing sweep supplies genuine positive evidence for i1, not synthetic tombstones.
        self.ext.resources['r1'] = self.ended()
        self.service.engine.lifecycle_sweep()
        self.assert_ended()
        self.gone()
        with self.assertRaises(PolicyError):
            self.handover(incarnation='never-observed', deliveries=[])


if __name__ == '__main__':
    unittest.main()
