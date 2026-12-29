"""Generic end-event retention over fake public RPC; no native/core qualification."""
import copy
import unittest

from test_coordination_service import FakeExtension
from test_coordination_engine import resource, open_gates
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
        self.assertEqual(open_gates(self.service.engine), set())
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
        self.assertEqual(self.service.unavailable['kind'], 'overloaded')
        self.assertIn('capture bound', self.service.unavailable['message'])

    def test_unknown_end_identity_during_bootstrap_is_logged_and_skipped(self):
        ended = self.ended()
        ended.pop('incarnation')
        replacement = FakeExtension()
        replacement.resources = copy.deepcopy(self.ext.resources)
        replacement.vqro.store = self.ext.vqro.store
        self.ext = replacement
        self.service = CoordinationService(replacement, defer_bootstrap=True)
        self.service.on_event('resource', ended)
        self.service._bootstrap()
        self.assertIsNotNone(self.service.engine)
        self.assertEqual(self.service.bootstrap_state, 'ready')
        self.assertIsNone(self.service.unavailable)
        self.assertEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'live')
        self.assertTrue(any('exact identity' in str(row) for row in self.ext.logs))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))

    def test_malformed_preload_event_does_not_discard_valid_exact_end(self):
        replacement = FakeExtension()
        replacement.resources = copy.deepcopy(self.ext.resources)
        replacement.vqro.store = self.ext.vqro.store
        self.ext = replacement
        self.service = CoordinationService(replacement, defer_bootstrap=True)
        invalid = self.ended()
        invalid.pop('incarnation')
        self.service.on_event('resource', invalid)
        self.service.on_event('resource', self.ended())
        self.service._bootstrap()
        self.assertEqual(self.service.bootstrap_state, 'ready')
        self.assert_ended()
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))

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

    def fail_end_writes(self, *, count, kind='conflict', competing=None):
        original = self.ext.vqro.call
        attempts = []
        def intercept(method, params=None):
            params = params or {}
            end_ops = [op for op in params.get('ops', [])
                       if op.get('op') == 'set' and op.get('key', '').startswith('operational/coord/agents/')
                       and ((op.get('value') or {}).get('r1') or {}).get('lifecycle') == 'ended']
            if method == 'operational.apply' and end_ops:
                attempts.append(copy.deepcopy(end_ops))
                if len(attempts) <= count:
                    if competing:
                        competing()
                    raise StoreError(kind, 'review fixture end-event persistence failure')
            return original(method, params)
        self.ext.vqro.call = intercept
        return original, attempts

    def observe_without_losing_positive_fact(self, ended):
        try:
            self.observe(ended)
        except StoreError as error:
            self.fail('positive end lost on recoverable CAS conflict: ' + error.kind)

    def test_one_conflict_then_gone_missed_and_sweep_preserves_exact_handover(self):
        # Same cut as rev-hand/review_runner.py: only the event write conflicts once.
        original, attempts = self.fail_end_writes(count=1)
        self.observe_without_losing_positive_fact(self.ended())
        self.assertEqual(len(attempts), 2)
        self.ext.vqro.call = original
        self.gone()
        self.service.on_event('missed', {'reason': 'retry'})
        self.service.engine.lifecycle_sweep()
        self.assert_ended()
        self.assertEqual(self.handover()['reason'], 'handover_pending')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))

    def test_conflict_reloads_concurrent_tombstone_fields_after_resource_gone(self):
        key = self.service.engine._agent_key('r1')
        def competing():
            current = self.ext.vqro.store.get(key)
            page = copy.deepcopy(current['value'])
            page['r1']['last_seen_ms'] = 99123
            self.ext.vqro.store.apply([{'op': 'set', 'key': key, 'expect': current['version'], 'value': page}], control=True)
            self.gone()
        original, attempts = self.fail_end_writes(count=1, competing=competing)
        self.observe_without_losing_positive_fact(self.ended())
        self.assert_ended()
        self.assertEqual(self.service.engine.tombstones()['r1']['last_seen_ms'], 99123)
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0][0]['expect'], attempts[1][0]['expect'])

    def test_conflict_rechecks_replacement_instead_of_writing_old_end(self):
        def competing():
            self.ext.resources['r1']['incarnation'] = 'replacement'
            self.ext.resources['r1']['data']['agent']['lifecycle'] = 'live'
        original, attempts = self.fail_end_writes(count=1, competing=competing)
        self.observe_without_losing_positive_fact(self.ended())
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'live')
        self.assertIsNone(self.service.engine.tombstones()['r1']['last_evidence'])

    def test_conflict_rechecks_replaced_durable_identity_after_cache_gone(self):
        key = self.service.engine._agent_key('r1')
        def competing():
            current = self.ext.vqro.store.get(key)
            page = copy.deepcopy(current['value'])
            page['r1']['identity']['incarnation'] = 'replacement'
            self.ext.vqro.store.apply([{'op': 'set', 'key': key, 'expect': current['version'], 'value': page}], control=True)
            self.gone()
        original, attempts = self.fail_end_writes(count=1, competing=competing)
        self.observe_without_losing_positive_fact(self.ended())
        self.assertEqual(len(attempts), 1)
        stone = self.service.engine.tombstones()['r1']
        self.assertEqual(stone['identity']['incarnation'], 'replacement')
        self.assertEqual(stone['lifecycle'], 'live')
        self.assertIsNone(stone['last_evidence'])

    def test_end_conflicts_are_bounded_and_exhaustion_is_reported_held(self):
        original, attempts = self.fail_end_writes(count=100)
        with self.assertRaises(StoreError) as caught:
            self.observe(self.ended())
        self.assertEqual(caught.exception.kind, 'conflict')
        self.assertEqual(len(attempts), 3)
        self.assertTrue(any('write unconfirmed' in str(row) for row in self.ext.logs))
        self.ext.vqro.call = original
        self.gone()
        with self.assertRaises(PolicyError):
            self.handover()
        self.assertNotEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'ended')

    def test_uncertain_end_write_is_not_retried_or_invented(self):
        original, attempts = self.fail_end_writes(count=100, kind='durability_unconfirmed')
        with self.assertRaises(StoreError):
            self.observe(self.ended())
        self.assertEqual(len(attempts), 1)
        self.assertTrue(any('write unconfirmed' in str(row) for row in self.ext.logs))
        self.ext.vqro.call = original
        self.assertNotEqual(self.service.engine.tombstones()['r1']['lifecycle'], 'ended')

    def test_bootstrap_end_drain_retries_only_its_conflicted_observation(self):
        ended = self.ended()
        replacement = FakeExtension()
        replacement.resources = copy.deepcopy(self.ext.resources)
        replacement.vqro.store = self.ext.vqro.store
        self.ext = replacement
        self.service = CoordinationService(replacement, defer_bootstrap=True)
        self.observe(ended)
        self.gone()
        original, attempts = self.fail_end_writes(count=1)
        self.service._bootstrap()
        self.assertEqual(self.service.bootstrap_state, 'ready')
        self.assert_ended()
        self.assertEqual(len(attempts), 2)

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
