"""Opt-in extension observations, not work reports. No processes or real sessions."""
import copy
import os
import sys
import threading
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
from agent_notices import AgentNotices, MAX_ARMS, MAX_QUEUE
from vqro_ext import VqroError


def resource(rid, principal):
    return {'id': rid, 'kind': 'agent', 'principal': principal, 'available': True,
            'provider': 'pi-' + rid, 'provider_generation': 1, 'incarnation': 'i-' + rid,
            'data': {'agent': {'v': 0, 'epoch': 'e-' + rid, 'session': {'id': 's-' + rid},
                               'caps': {'agent.settled': {'v': 0}}, 'settled': None}}}


class Ext:
    def __init__(self):
        self.cache_lock = threading.RLock()
        self.resources = {'r1': resource('r1', 'p:child'), 'r2': resource('r2', 'p:parent')}
        self.providers = {row['provider']: {'generation': 1, 'connected': True} for row in self.resources.values()}
        self.entries = {'doc/principals/owner': {'value': 'p:owner'},
                        'doc/agents/grants/notice': {'value': {'who': 'extension:agent-notices',
                            'can': ['send:start'], 'on': 'agent:r2'}}}
        self.info = {'principal': 'extension:agent-notices'}
        self.degraded = None
        self.epoch = 'core-boot'
        self.refresh = None
        self.context = {'principal': 'p:parent', 'actor': 'p:parent', 'initiator': 'p:parent'}
        self.handlers, self.calls, self.listeners = {}, [], []
        self.fail = None
    def command(self, name, title):
        return lambda fn: self.handlers.setdefault(name, fn)
    def on_event(self, fn): self.listeners.append(fn)
    def caller(self): return self.context
    def fresh(self):
        if self.refresh: self.refresh()
    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        if name.endswith('window'): return {'epoch': 'window'}
        if self.fail: raise VqroError('uncertain', self.fail)
        return {'state': 'held', 'delivery': 'd:notice'}


class NoticesTests(unittest.TestCase):
    def setUp(self):
        self.ext = Ext()
        self.service = AgentNotices(self.ext)
        self.args = {'agent': 'r1', 'to': {'agent': 'r2', 'incarnation': 'i-r2', 'session': 's-r2'}}
    def settle(self, seq=1, reason='end_turn', state='idle'):
        self.ext.resources['r1']['data']['agent']['settled'] = {
            'seq': seq, 'run': 'run' + str(seq), 'reason': reason, 'state': state,
            'session': 's-r1', 'native': 'agent_settled'}
        self.service.on_event('resource', copy.deepcopy(self.ext.resources['r1']))
    def send_calls(self): return [args for name, args in self.ext.calls if name.endswith('send')]
    def test_off_and_arm_baseline_never_replay(self):
        self.settle(); self.service.pump(); self.assertFalse(self.ext.calls)
        self.service.arm(self.args); self.settle(); self.service.pump(); self.assertFalse(self.ext.calls)
        self.settle(2); self.service.pump(); self.assertEqual(len(self.send_calls()), 1)
    def test_one_extension_observation_pinned_evidence_and_no_completion_claim(self):
        self.service.arm(self.args)
        for reason, state in [('cancelled', 'idle'), ('error', 'unknown'), ('unknown', 'unknown')]:
            seq = len(self.send_calls()) + 1
            self.settle(seq, reason, state); self.settle(seq, reason, state); self.service.pump()
            args = self.send_calls()[-1]
            self.assertEqual(args['to'], self.args['to']); self.assertEqual(args['mode'], 'start')
            self.assertEqual(args['priority'], 'low'); self.assertNotIn('origin', args); self.assertNotIn('from', args)
            text = args['content'][0]['text']
            for evidence in ('agent-notices:', 'r1', 'e-r1', 's-r1', 'settled/run' + str(seq), reason, state,
                             'work completion not asserted'):
                self.assertIn(evidence, text)
            self.assertLess(len(text.encode()), 2048)
        self.assertEqual(len(self.send_calls()), 3)
    def test_authorized_arm_only_owner_or_unique_parent_without_forwarding(self):
        for principal in ('p:child', 'undeclared', 'p:other'):
            self.ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), principal)
            with self.assertRaises(VqroError): self.service.arm(self.args)
        self.ext.context = {'principal': 'p:parent', 'actor': 'p:other', 'initiator': 'p:parent'}
        with self.assertRaises(VqroError): self.service.arm(self.args)
        self.ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:owner')
        self.service.arm(self.args)
    def test_existing_exact_extension_grant_required_no_new_authority(self):
        del self.ext.entries['doc/agents/grants/notice']
        with self.assertRaises(VqroError): self.service.arm(self.args)
        self.assertFalse(self.ext.calls)
    def test_unsupported_runtimes_explicitly_refused(self):
        del self.ext.resources['r1']['data']['agent']['caps']['agent.settled']
        with self.assertRaises(VqroError) as caught: self.service.arm(self.args)
        self.assertEqual(caught.exception.kind, 'unsupported')
    def test_gap_unavailable_and_identity_changes_disarm_without_replay(self):
        for change in ('gap', 'epoch', 'incarnation', 'provider_generation', 'session', 'available'):
            self.setUp(); self.service.arm(self.args); self.settle()
            if change == 'gap': self.service.on_event('missed', {})
            elif change == 'epoch': self.ext.resources['r1']['data']['agent']['epoch'] = 'new'
            elif change == 'session': self.ext.resources['r2']['data']['agent']['session']['id'] = 'new'
            elif change == 'available': self.ext.resources['r1']['available'] = False
            elif change == 'provider_generation': self.ext.providers['pi-r1']['generation'] = 2
            else: self.ext.resources['r1'][change] = 'new'
            self.service.pump(); self.settle(2); self.service.pump()
            self.assertFalse(self.send_calls(), change)
    def test_unknown_outcome_or_pending_exists_is_not_retried(self):
        for failure in ('timeout', 'indeterminate', 'pending_exists'):
            self.setUp(); self.service.arm(self.args); self.ext.fail = failure
            self.settle(); self.service.pump(); self.settle(); self.service.pump()
            self.assertEqual(len(self.send_calls()), 1)
            self.assertIn(failure, str(self.service.status({})))
    def test_missing_sequence_disarms_rather_than_reconstructing_history(self):
        self.service.arm(self.args); self.settle(2); self.service.pump()
        self.assertFalse(self.send_calls())
    def test_restart_has_no_arms_and_disarm_cancels_queued_notice(self):
        self.service.arm(self.args); self.settle(); self.service.disarm({'agent': 'r1'})
        self.service.pump(); self.assertFalse(self.send_calls())
        restarted = AgentNotices(self.ext); restarted.on_event('resource', {'id': 'r1'}); restarted.pump()
        self.assertFalse(self.send_calls())
    def test_snapshot_advance_during_other_arm_is_baselined_never_promoted(self):
        self.service.arm(self.args)
        self.ext.resources['r3'] = resource('r3', 'p:other-child')
        self.ext.providers['pi-r3'] = {'generation': 1, 'connected': True}
        def refresh():
            self.ext.resources['r1']['data']['agent']['settled'] = {
                'seq': 1, 'run': 'run1', 'reason': 'end_turn', 'state': 'idle',
                'session': 's-r1', 'native': 'agent_settled'}
        self.ext.refresh = refresh
        self.service.arm(dict(self.args, agent='r3'))
        self.ext.refresh = None
        self.service.on_event('provider', {'name': 'unrelated'})
        self.service.pump(); self.assertFalse(self.send_calls())
        self.service.on_event('resource', {'id': 'r1', 'status': {'state': 'idle'}})
        self.service.pump(); self.assertFalse(self.send_calls())
        self.settle(2); self.service.pump(); self.assertEqual(len(self.send_calls()), 1)
    def test_unrelated_event_cannot_offer_snapshot_only_metadata(self):
        self.service.arm(self.args)
        self.ext.resources['r1']['data']['agent']['settled'] = {
            'seq': 1, 'run': 'run1', 'reason': 'end_turn', 'state': 'idle',
            'session': 's-r1', 'native': 'agent_settled'}
        self.service.on_event('provider', {'name': 'unrelated'})
        self.service.on_event('resource', {'id': 'r2'})
        self.service.pump(); self.assertFalse(self.send_calls())
    def test_sdk_degraded_discards_queued_offers_once_without_waiting_for_recovery(self):
        self.service.arm(self.args); self.settle()
        self.ext.degraded = 'timeout reloading missed snapshot'
        self.service.pump(); self.assertFalse(self.send_calls())
        self.assertEqual(len(self.service.queue), 0)
        status = self.service.status({})
        self.assertIn('notice skipped: event stream gap', str(status))
        self.service.pump(); self.assertEqual(self.service.status({}), status)
        self.ext.degraded = None
        self.settle(2); self.service.pump(); self.assertFalse(self.send_calls())
    def test_broad_or_mismatched_grants_never_substitute_for_exact_opt_in(self):
        for who, right, target in [('*', 'send:start', 'agent:r2'),
                                  ('extension:agent-notices', 'send:*', 'agent:r2'),
                                  ('extension:agent-notices', 'send:start', '*'),
                                  ('extension:other', 'send:start', 'agent:r2'),
                                  ('extension:agent-notices', 'send:start', 'agent:r1')]:
            self.setUp()
            self.ext.entries['doc/agents/grants/notice']['value'] = {'who': who, 'can': [right], 'on': target}
            with self.assertRaises(VqroError, msg=str((who, right, target))): self.service.arm(self.args)
        self.assertFalse(self.ext.calls)
    def test_real_coordination_records_extension_not_source_agent_as_sender(self):
        from coordination_store import MemoryStore
        from coordination_engine import Coordinator
        engine = Coordinator(MemoryStore(), config=lambda: self.ext.entries, resources=lambda: self.ext.resources)
        def invoke(name, args):
            if name.endswith('window'): return engine.window()
            return engine.send(args, {'principal': 'extension:agent-notices', 'actor': 'extension:agent-notices',
                                     'author': 'ext:agent-notices', 'initiator': 'extension:agent-notices', 'kind': 'tool'})
        self.ext.invoke = invoke
        self.service.arm(self.args); self.settle(); self.service.pump()
        records = engine.records(); self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['from']['principal'], 'extension:agent-notices')
        self.assertEqual(records[0]['from']['actor'], 'extension:agent-notices')
        self.assertNotEqual(records[0]['from']['kind'], 'agent')
        self.assertNotIn('agent', records[0]['from'])
        self.assertIn('r1 settled', records[0]['content'][0]['text'])
        self.assertEqual(records[0]['state'], 'held')  # NOT native arrival
    def test_parent_shared_identity_cycle_and_revoked_grant_fail_closed(self):
        self.ext.resources['r3'] = resource('r3', 'p:parent')
        with self.assertRaises(VqroError): self.service.arm(self.args)
        del self.ext.resources['r3']
        self.ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:owner')
        self.service.arm(self.args)
        self.ext.entries['doc/agents/grants/reverse'] = {'value': {'who': 'extension:agent-notices',
            'can': ['send:start'], 'on': 'agent:r1'}}
        with self.assertRaises(VqroError):
            self.service.arm({'agent': 'r2', 'to': {'agent': 'r1', 'incarnation': 'i-r1', 'session': 's-r1'}})
    def test_unknown_send_keeps_original_operation_for_inspection(self):
        self.service.arm(self.args); self.ext.fail = 'timeout'; self.settle(); self.service.pump()
        self.assertEqual(self.service.status({})['arms'][0]['outcome']['op'], self.send_calls()[0]['op'])
    def test_queues_and_arms_have_fixed_bounds(self):
        self.assertLessEqual(MAX_ARMS, 64); self.assertLessEqual(MAX_QUEUE, 64)
        self.service.arm(self.args)
        for seq in range(1, MAX_QUEUE + 4): self.settle(seq)
        self.assertLessEqual(len(self.service.queue), MAX_QUEUE)
        self.service.pump(); before = len(self.send_calls())
        self.service.pump(); self.assertEqual(len(self.send_calls()), before)


if __name__ == '__main__': unittest.main()
