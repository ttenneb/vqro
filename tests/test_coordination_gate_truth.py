"""One gate truth over the real coordinator + fake ledger/store; NOT native certification."""
import copy
import unittest
from unittest.mock import patch

import coordination_engine as engine_module
from coordination_engine import CoordinationError
from coordination_store import StoreError
import test_coordination_engine as fixtures


class GateTruthTests(unittest.TestCase):
    def fixture(self):
        f = fixtures.EngineTests()
        f.setUp()
        return f

    def assert_closed(self, f, agent='r1', reason=None):
        control = f.store.get('control')['value']
        self.assertIs(control['gates'].get(agent, False), False)
        if f.engine.current:
            gate = f.engine.scope_preview('agent:' + agent)['gates'][agent]
            self.assertFalse(gate['open'])
            if reason:
                self.assertEqual(gate['reason'], reason)
        else:
            with self.assertRaises(CoordinationError) as caught:
                f.engine.scope_preview('agent:' + agent)
            self.assertEqual(caught.exception.kind, 'unavailable')

    def test_reviewer_probe_native_accept_then_outcome_write_failure(self):
        # Exact probe_gate_split.py sequence, without its obsolete private-set print.
        f = self.fixture()
        f.resume('agent:r1')
        self.assertTrue(f.engine.scope_preview('agent:r1')['gates']['r1']['open'])
        def invoke(*args):
            result = f.invoke(*args)
            f.store.fault = 'before'
            return result
        f.engine.invoke = invoke
        original = f.send()
        with self.assertRaises(StoreError):
            f.engine.dispatch_one('r1')
        self.assertEqual(len(f.ledger), 1)
        self.assert_closed(f, reason='outcome_unconfirmed')
        marker = f.engine.scope_preview('agent:r1')['gates']['r1']
        self.assertIsNone(marker['principal'], 'automatic close must not invent a caller')
        self.assertIsNone(marker['receipt'], 'automatic close must not forge a scope receipt')
        self.assertIn(f.engine.get(original['delivery'])['state'], ('claimed', 'unknown'))
        f.engine.invoke = f.invoke
        later = f.send(send_new=True)
        record = f.store.get('message/' + later['delivery'])['value']
        self.assertEqual(f.engine._eligibility(record, f.engine.policy()), 'paused')
        self.assertIsNone(f.engine.dispatch_one('r1'))
        self.assertEqual(len(f.ledger), 1, 'neither accepted attempt nor later mail may replay')

    def test_failed_safety_close_fences_instead_of_reporting_open(self):
        f = self.fixture()
        f.resume()
        f.send()
        apply = f.store.apply
        def fail(ops, **kwargs):
            if any((op['key'].startswith('message/') and (op.get('value') or {}).get('state') == 'accepted') or
                   (op['key'] == 'control' and (op.get('value') or {}).get('gates', {}).get('r1') is False)
                   for op in ops):
                raise StoreError('io', 'synthetic outcome/close persistence failure')
            return apply(ops, **kwargs)
        f.store.apply = fail
        with self.assertRaises(StoreError):
            f.engine.dispatch_one('r1')
        self.assertEqual(len(f.ledger), 1)
        self.assertFalse(f.engine.current)
        with self.assertRaises(CoordinationError) as caught:
            f.engine.scope_preview('agent:r1')
        self.assertEqual(caught.exception.kind, 'unavailable')
        self.assertIsNone(f.engine.dispatch_one('r1'))
        self.assertEqual(len(f.ledger), 1)

    def test_claim_recovery_failure_closes_gate_without_native_issue(self):
        f = self.fixture()
        f.send()
        f.resume()
        apply = f.store.apply
        failed = []
        def fail(ops, **kwargs):
            values = [op.get('value') or {} for op in ops if op['key'].startswith('message/')]
            if not failed and any(value.get('state') == 'claimed' for value in values):
                result = apply(ops, **kwargs)
                failed.append('claim')
                raise StoreError('durability_unconfirmed', 'synthetic adopted claim')
            if any(value.get('reason') == 'claim_unconfirmed' for value in values):
                failed.append('recovery')
                raise StoreError('io', 'synthetic recovery failure')
            return apply(ops, **kwargs)
        f.store.apply = fail
        with self.assertRaises(StoreError):
            f.engine.claim_one('r1')
        self.assertEqual(failed, ['claim', 'recovery'])
        self.assert_closed(f, reason='claim_unconfirmed')
        self.assertEqual(f.ledger, [])

    def test_refusal_cache_write_failure_fences_inspection(self):
        f = self.fixture()
        f.resume()
        op = f.op()
        f.store.fault = 'before'
        with self.assertRaises(StoreError):
            f.engine.scope({'op': op, 'action': 'invalid-action'}, fixtures.OWNER)
        self.assertFalse(f.engine.current)
        self.assert_closed(f)
        self.assertEqual(f.ledger, [])

    def test_refusal_window_rollover_failure_fences_inspection(self):
        f = self.fixture()
        f.resume()
        count = f.store.get('meta')['value']['window_count']
        f.store.fault = 'before'
        with patch.object(engine_module, 'WINDOW', count + 1):
            with self.assertRaises(StoreError):
                f.engine._remember_refusal('fixture-refusal', fixtures.OWNER['principal'], f.op(), 'fixture-fingerprint',
                    {'kind': 'quota', 'message': 'synthetic refusal', 'data': {}}, archive=False, cacheable=False)
        self.assertFalse(f.engine.current)
        self.assert_closed(f)
        self.assertEqual(f.ledger, [])

    def test_uncertain_resume_never_creates_live_admission(self):
        f = self.fixture()
        f.send()
        f.store.fault = 'after'
        with self.assertRaises(StoreError):
            f.resume()
        self.assert_closed(f)
        self.assertIsNone(f.engine.dispatch_one('r1'))
        self.assertEqual(f.ledger, [])

    def test_confirmed_pause_preserves_owner_provenance(self):
        f = self.fixture()
        f.resume()
        result = f.resume(action='pause')
        self.assert_closed(f, reason='pause')
        mark = f.engine.scope_preview('agent:r1')['gates']['r1']
        self.assertEqual(mark['principal'], fixtures.OWNER['principal'])
        self.assertEqual(mark['receipt'], result['receipt'])
        self.assertEqual(f.ledger, [])

    def test_retire_preserves_its_committed_owner_mark(self):
        f = self.fixture()
        f.send()
        f.resume()
        f.engine.control({'op': f.op(), 'target': 'r1', 'action': 'retire', 'args': {}}, fixtures.OWNER)
        self.assert_closed(f, reason='retire')
        self.assertEqual(f.engine.scope_preview('agent:r1')['gates']['r1']['principal'], fixtures.OWNER['principal'])
        self.assertEqual(f.ledger, [])

    def test_external_host_stop_closes_all_affected_gates(self):
        from test_coordination_controls import SharedHostTests
        fixture = SharedHostTests()
        fixture.setUp()
        f = fixture.f
        fixture.stop(fixture.preview())
        for agent in ('r1', 'r2'):
            self.assert_closed(f, agent, 'stop')
        self.assertEqual([(row[0], row[1]) for row in f.ledger], [('r100', 'terminal.kill')])

    def test_uncertain_external_prepare_closes_before_native_issue(self):
        from test_coordination_controls import SharedHostTests
        fixture = SharedHostTests()
        fixture.setUp()
        f = fixture.f
        confirmation = fixture.preview()
        f.store.fault = 'after'
        with self.assertRaises(StoreError):
            fixture.stop(confirmation)
        for agent in ('r1', 'r2'):
            self.assert_closed(f, agent)
        self.assertEqual(f.ledger, [])

    def test_handover_closes_source_without_opening_destination(self):
        f = self.fixture()
        sent = f.send()
        f.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        f.resources['r2'] = fixtures.resource('r2')
        f.resume()
        f.resume('agent:r2', action='pause')
        f.engine.handover({'op': f.op(), 'from': {'agent': 'r1', 'incarnation': 'i1'},
                          'to': {'agent': 'r2', 'incarnation': 'i1'}, 'deliveries': [sent['delivery']]}, fixtures.OWNER)
        self.assert_closed(f, reason='handover')
        self.assert_closed(f, 'r2', 'pause')
        self.assertEqual(f.ledger, [])

    def test_observed_end_closes_reported_gate_and_is_idempotent(self):
        f = self.fixture()
        f.resources['r1'].update(provider='fixture', instance='fixture-provider', backend_ref={'id': 'r1'})
        f.send()
        f.resume()
        ended = copy.deepcopy(f.resources['r1'])
        ended['available'] = False
        ended['data']['agent']['lifecycle'] = 'ended'
        self.assertTrue(f.engine.observe_resource_end(ended))
        self.assert_closed(f)
        revision = f.store.get('control')['value']['revision']
        self.assertTrue(f.engine.observe_resource_end(ended))
        self.assertEqual(f.store.get('control')['value']['revision'], revision)
        self.assertEqual(f.ledger, [])

    def test_lifecycle_end_sweep_closes_reported_gate_without_churn(self):
        f = self.fixture()
        f.send()
        f.resume()
        f.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        f.engine.lifecycle_sweep()
        self.assert_closed(f)
        revision = f.store.get('control')['value']['revision']
        f.engine.lifecycle_sweep()
        self.assertEqual(f.store.get('control')['value']['revision'], revision)
        self.assertEqual(f.ledger, [])

    def test_global_fence_closes_owned_gates_and_inspect_is_unavailable(self):
        f = self.fixture()
        f.resume()
        f.engine.fence()
        self.assertFalse(f.engine.current)
        self.assert_closed(f)
        self.assertEqual(f.ledger, [])

    def test_old_owner_fence_does_not_write_replacement_epoch(self):
        f = self.fixture()
        f.resume()
        saved = f.store.get('control')
        replacement = dict(saved['value'], epoch='synthetic-replacement-owner')
        f.store.apply([{'op': 'set', 'key': 'control', 'expect': saved['version'], 'value': replacement}], control=True)
        f.engine.fence()
        self.assertEqual(f.store.get('control')['value'], replacement)
        with self.assertRaises(CoordinationError) as caught:
            f.engine.scope_preview('agent:r1')
        self.assertEqual(caught.exception.kind, 'unavailable')
        self.assertEqual(f.ledger, [])

    def test_dispatch_and_planner_obey_the_same_persisted_false_flag(self):
        f = self.fixture()
        f.resume()
        row = f.store.get('control')
        value = copy.deepcopy(row['value'])
        value['gates']['r1'] = False
        f.store.apply([{'op': 'set', 'key': 'control', 'expect': row['version'], 'value': value}], control=True)
        sent = f.send()
        record = f.store.get('message/' + sent['delivery'])['value']
        self.assertFalse(f.engine.scope_preview('agent:r1')['gates']['r1']['open'])
        self.assertFalse(f.engine._rpc_admitted(record))
        self.assertEqual(f.engine._eligibility(record, f.engine.policy(), at=f.now), 'paused')
        self.assertIsNone(f.engine.dispatch_one('r1'))
        self.assertEqual(f.ledger, [])

    def test_pull_take_reads_persisted_close_without_a_shadow_gate(self):
        f = self.fixture()
        f.setup_pull()
        f.send('boundary')
        row = f.store.get('control')
        control = copy.deepcopy(row['value'])
        control['gates']['r1'] = False
        f.store.apply([{'op': 'set', 'key': 'control', 'expect': row['version'], 'value': control}], control=True)
        answer = f.engine.take({'op': f.op(), 'agent': 'r1', 'consumer': 'c1', 'at': 'turn'}, fixtures.OWNER)
        self.assertEqual(answer['records'], [])
        self.assertEqual(answer['held'], 'paused')
        self.assertEqual(f.ledger, [])

    def test_uncertain_resume_historical_result_does_not_reopen(self):
        f = self.fixture()
        f.send()
        args = {'op': f.op(), 'action': 'resume', 'scope': 'agent:r1',
                'expect': f.engine.scope_preview('agent:r1')['expect']}
        f.store.fault = 'after'
        with self.assertRaises(StoreError):
            f.engine.scope(args, fixtures.OWNER)
        self.assert_closed(f)
        result = f.engine.scope(args, fixtures.OWNER)
        self.assertTrue(result['historical'])
        self.assert_closed(f)
        self.assertIsNone(f.engine.dispatch_one('r1'))
        self.assertEqual(f.ledger, [])

    def test_stale_owner_scope_cannot_open_replacement_control(self):
        f = self.fixture()
        args = {'op': f.op(), 'action': 'resume', 'scope': 'agent:r1',
                'expect': f.engine.scope_preview('agent:r1')['expect']}
        row = f.store.get('control')
        replacement = dict(row['value'], epoch='synthetic-replacement-owner')
        f.store.apply([{'op': 'set', 'key': 'control', 'expect': row['version'], 'value': replacement}], control=True)
        before = f.store.snapshot()
        with self.assertRaises(CoordinationError) as caught:
            f.engine.scope(args, fixtures.OWNER)
        self.assertEqual(caught.exception.kind, 'unavailable')
        self.assertEqual(f.store.get('control')['value'], replacement)
        self.assertEqual(f.store.snapshot(), before, 'stale-owner refusal must not write even a refusal cache')
        self.assertFalse(f.engine.current)
        self.assertEqual(f.ledger, [])

    def test_wake_pass_reads_control_once_for_sixteen_agents_and_records(self):
        f = self.fixture()
        agents = ['r' + str(index) for index in range(1, 17)]
        f.resources = {agent: fixtures.resource(agent) for agent in agents}
        for agent in agents:
            op = f.op()
            f.engine.send({'op': op, 'submission': op, 'to': agent, 'mode': 'start', 'send_new': True,
                           'content': [{'type': 'text', 'text': agent}]}, fixtures.OWNER)
        f.resume()
        reads, wakes = [], []
        get = f.store.get
        def counted(key):
            if key == 'control':
                reads.append(key)
            return get(key)
        f.store.get = counted
        f.engine.wake = lambda agent, count: wakes.append((agent, count))
        f.engine._wake_many(agents)
        self.assertLessEqual(len(reads), 1, 'one coherent control cut, not records × gate-map copies')
        self.assertEqual(sorted(wakes), sorted((agent, 1) for agent in agents))
        self.assertEqual(f.ledger, [])

    def test_shadow_permit_set_is_removed_not_renamed_as_compatibility_state(self):
        f = self.fixture()
        self.assertFalse(hasattr(f.engine, 'permits'))


if __name__ == '__main__':
    unittest.main()
