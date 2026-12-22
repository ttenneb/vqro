"""Notifier consumer controls; trusted receipt/security checks live in the public coordination suite."""
import copy
import os
from pathlib import Path
import sys
import threading
import unittest
sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
from agent_notices import AgentNotices, MAX_ARMS, MAX_QUEUE
from vqro_ext import VqroError


def resource(rid, principal):
    return {'id': rid, 'kind': 'agent', 'principal': principal, 'available': True, 'instance': 'runtime-' + rid,
            'provider': 'pi-' + rid, 'provider_generation': 1, 'incarnation': 'i-' + rid, 'state': 'live',
            'data': {'agent': {'v': 0, 'epoch': 'e-' + rid, 'session': {'id': 's-' + rid},
                               'caps': {'agent.settled': {'v': 0}}, 'settled': None}}}


def receipt(child='r1', parent='r2', initiator='p:parent'):
    return {'receipt': 'l:' + child, 'child': {'id': child, 'incarnation': 'i-' + child},
            'launcher': {'kind': 'agent', 'agent': {'id': parent}}, 'initiator': initiator,
            'writer': 'client:boot:pi', 'extension': 'pi'}


class Ext:
    def __init__(self):
        self.cache_lock = threading.RLock()
        self.resources = {'r1': resource('r1', 'p:child'), 'r2': resource('r2', 'p:parent')}
        self.providers = {r['provider']: {'generation': 1, 'connected': True} for r in self.resources.values()}
        self.entries = {'doc/principals/owner': {'version': 1, 'value': 'p:owner'}}
        self.info, self.epoch = {'principal': 'extension:agent-notices'}, 'core-boot'
        self.degraded, self.refresh, self.fail = None, None, None
        self.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:parent')
        self.handlers, self.calls, self.listeners = {}, [], []
        self.receipt_rows = [receipt()]
        self.arm_serial = 0
        self.vqro = self
    def command(self, name, title, **metadata): return lambda fn: self.handlers.setdefault(name, fn)
    def on_event(self, fn): self.listeners.append(fn)
    def caller(self): return self.context
    def fresh(self):
        if self.refresh: self.refresh()
    def call(self, method, args):
        if method == 'workspace.get': return copy.deepcopy(self.entries.get(args['key']))
        raise AssertionError(method)
    def apply(self, ops, note):
        for op in ops:
            assert op['expect'] == self.entries.get(op['key'], {}).get('version', 0)
            self.entries[op['key']] = {'version': op['expect'] + 1, 'value': copy.deepcopy(op['value'])}
        return {}
    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        if name.endswith('window'): return {'epoch': 'window'}
        if name == 'coordination.notice.list':
            return {'receipts': copy.deepcopy([r for r in self.receipt_rows if r['child']['id'] in args['children']])}
        if name == 'coordination.notice.arm':
            if args.get('off'): return {'state': 'off'}
            self.arm_serial += 1
            record = next(r for r in self.receipt_rows if r['receipt'] == args['receipt'])
            settled = self.resources[record['child']['id']]['data']['agent'].get('settled') or {}
            return {'state': 'armed', 'arm': 'arm:' + str(self.arm_serial), 'after_seq': settled.get('seq', 0)}
        if name == 'coordination.notice.settled':
            if self.fail: raise VqroError('uncertain', self.fail)
            return {'state': 'held', 'delivery': 'd:notice'}
        raise AssertionError(name)


class NoticesTests(unittest.TestCase):
    def setUp(self):
        self.ext = Ext(); self.service = AgentNotices(self.ext)
        self.args = {'agent': 'r1', 'to': {'agent': 'r2', 'incarnation': 'i-r2', 'session': 's-r2'}}
    def settle(self, seq=1, reason='end_turn', state='idle'):
        n = self.ext.resources['r1']['data']['agent']
        n['settled'] = {'seq': seq, 'run': 'run' + str(seq), 'reason': reason, 'state': state,
                        'session': n['session']['id'], 'native': 'agent_settled'}
        self.service.on_event('resource', copy.deepcopy(self.ext.resources['r1']))
    def send_calls(self): return [args for name, args in self.ext.calls if name == 'coordination.notice.settled']
    def test_no_receipt_never_arms_and_baseline_never_replays(self):
        self.ext.receipt_rows = []; self.settle(); self.service.pump(); self.assertFalse(self.send_calls())
        self.ext.receipt_rows = [receipt()]; self.service.arm(self.args)
        self.settle(); self.service.pump(); self.assertFalse(self.send_calls())
        self.settle(2); self.service.pump(); self.assertEqual(len(self.send_calls()), 1)
    def test_one_typed_observation_per_transition_without_arbitrary_body_or_target(self):
        self.service.arm(self.args)
        for seq, reason, state in ((1, 'cancelled', 'idle'), (2, 'error', 'unknown'), (3, 'unknown', 'unknown')):
            self.settle(seq, reason, state); self.settle(seq, reason, state); self.service.pump()
            args = self.send_calls()[-1]
            self.assertEqual(set(args), {'op', 'submission', 'receipt', 'arm', 'seq'})
            self.assertEqual(args['receipt'], 'l:r1'); self.assertEqual(args['seq'], seq)
        self.assertEqual(len(self.send_calls()), 3)
    def test_only_owner_or_core_bound_receipt_initiator_controls_setup(self):
        for principal in ('p:child', 'undeclared', 'p:other'):
            self.ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), principal)
            with self.assertRaises(VqroError): self.service.arm(self.args)
        self.ext.context = {'principal': 'p:parent', 'actor': 'p:other', 'initiator': 'p:other'}
        with self.assertRaises(VqroError): self.service.arm(self.args)
        self.ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:owner')
        self.service.arm(self.args)
    def test_grants_and_mutable_restore_hints_never_substitute_for_receipt(self):
        self.ext.receipt_rows = []
        self.ext.entries['doc/agents/grants/broad'] = {'value': {'who': '*', 'can': ['send:*'], 'on': '*'}}
        self.ext.entries['doc/agent-restore/views/child'] = {'value': {'resource': 'r1', 'notice_parent': {'agent': 'r2'}}}
        self.ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:owner')
        with self.assertRaises(VqroError): self.service.arm(self.args)
        self.settle(); self.service.pump(); self.assertFalse(self.send_calls())
    def test_unknown_outcome_and_pending_exists_are_not_retried(self):
        for failure in ('timeout', 'indeterminate', 'pending_exists'):
            self.setUp(); self.service.arm(self.args); self.ext.fail = failure
            self.settle(); self.service.pump(); self.settle(); self.service.pump()
            self.assertEqual(len(self.send_calls()), 1)
            status = str(self.service.status({}))
            self.assertIn(failure, status); self.assertIn(self.send_calls()[0]['op'], status)
    def test_known_degradation_drops_offers_once_then_fresh_gap_baselines(self):
        self.service.arm(self.args); self.settle(); self.ext.degraded = 'missed snapshot'
        self.service.pump(); self.assertFalse(self.send_calls()); self.assertFalse(self.service.queue)
        status = self.service.status({}); self.service.pump(); self.assertEqual(status, self.service.status({}))
        self.ext.degraded = None; self.service.on_event('missed', {}); self.service.pump()
        self.assertFalse(self.send_calls()); self.settle(2); self.service.pump(); self.assertEqual(len(self.send_calls()), 1)
    def test_other_source_snapshot_cannot_promote_historical_metadata(self):
        self.service.arm(self.args)
        self.ext.resources['r3'] = resource('r3', 'p:other-child')
        self.ext.providers['pi-r3'] = {'generation': 1, 'connected': True}
        self.ext.receipt_rows.append(receipt('r3'))
        def refresh():
            self.ext.resources['r1']['data']['agent']['settled'] = {'seq': 1, 'run': 'run1', 'reason': 'end_turn',
                'state': 'idle', 'session': 's-r1', 'native': 'agent_settled'}
        self.ext.refresh = refresh
        self.service.arm(dict(self.args, agent='r3'))
        self.ext.refresh = None
        self.service.on_event('provider', {'name': 'unrelated'})
        self.service.pump(); self.assertFalse(self.send_calls())
        self.settle(2); self.service.pump(); self.assertEqual(len(self.send_calls()), 1)
    def test_unrelated_event_never_offers_an_unobserved_snapshot_transition(self):
        self.service.arm(self.args)
        self.ext.resources['r1']['data']['agent']['settled'] = {'seq': 1, 'run': 'run1', 'reason': 'end_turn',
            'state': 'idle', 'session': 's-r1', 'native': 'agent_settled'}
        self.service.on_event('provider', {'name': 'other'}); self.service.on_event('resource', {'id': 'r2'})
        self.service.pump(); self.assertFalse(self.send_calls())
    def test_off_persists_and_cancels_pending_local_offers(self):
        self.service.arm(self.args); self.settle(); self.service.disarm({'agent': 'r1'})
        self.service.pump(); self.assertFalse(self.send_calls())
        self.service = AgentNotices(self.ext); self.service.auto.reconcile('restart', force=True)
        self.settle(2); self.service.pump(); self.assertFalse(self.send_calls())
    def test_unsupported_runtime_is_declared_not_inferred_from_status(self):
        del self.ext.resources['r1']['data']['agent']['caps']['agent.settled']
        with self.assertRaises(VqroError) as caught: self.service.arm(self.args)
        self.assertEqual(caught.exception.kind, 'unsupported')
    def test_fixed_bounds_and_no_idle_detector(self):
        self.assertLessEqual(MAX_ARMS, 32); self.assertLessEqual(MAX_QUEUE, 32)
        self.service.arm(self.args)
        for seq in range(1, MAX_QUEUE + 4): self.settle(seq)
        self.assertLessEqual(len(self.service.queue), MAX_QUEUE)
        self.service.pump(); count = len(self.send_calls()); self.service.pump()
        self.assertEqual(len(self.send_calls()), count)
        self.assertFalse(any(name.endswith('grants') for name, _ in self.ext.calls))


if __name__ == '__main__': unittest.main()
