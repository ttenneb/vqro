"""Automatic arm is a new baseline, never replay of snapshot/missed native work."""
import copy
import unittest
from test_agent_notices import Ext, resource
from agent_notices import AgentNotices
from vqro_ext import VqroError


class AutoExt(Ext):
    def __init__(self):
        super().__init__()
        self.entries['doc/agent-restore/views/agents-r1'] = {'version': 1, 'value': {
            'resource': 'r1', 'notice_parent': {'agent': 'r2', 'via': 'launcher'}}}
        self.vqro = self
        self.live, self.logs, self.notices, self.declarations = {}, [], [], {}
    def call(self, method, args):
        if method == 'workspace.get': return copy.deepcopy(self.entries.get(args['key']))
        if method == 'resource.list': return {'resources': [copy.deepcopy(row) for row in self.resources.values()
                                                            if not args.get('id') or row['id'] == args['id']]}
        raise AssertionError(method)
    def apply(self, ops, note):
        for op in ops:
            if op['expect'] != self.entries.get(op['key'], {}).get('version', 0):
                raise VqroError('CAS conflict', 'conflict')
            self.entries[op['key']] = {'version': op['expect'] + 1, 'value': copy.deepcopy(op['value'])}
        return {}
    def publish(self, view, content): self.live[view] = copy.deepcopy(content)
    def contribute(self, entries, **kwargs): self.declarations = copy.deepcopy(entries)
    def log(self, *args): self.logs.append(args)
    def notify(self, *args): self.notices.append(args)
    def invoke(self, name, args):
        if name.endswith('grants'):
            self.calls.append((name, copy.deepcopy(args)))
            self.entries['doc/agents/grants/' + args['id']] = {'version': 1, 'value': copy.deepcopy(args['value'])}
            return {'state': 'accepted'}
        return super().invoke(name, args)


class AutoTests(unittest.TestCase):
    def setUp(self):
        self.ext = AutoExt(); self.service = AgentNotices(self.ext)
    def baseline(self, reason='restart'):
        self.service.auto.reconcile(reason, force=True)
    def settle(self, seq, reason='end_turn'):
        native = self.ext.resources['r1']['data']['agent']
        native['settled'] = {'seq': seq, 'run': 'run' + str(seq), 'reason': reason, 'state': 'idle',
                             'session': native['session']['id'], 'native': 'agent_settled'}
        self.service.on_event('resource', copy.deepcopy(self.ext.resources['r1']))
    def sends(self): return [args for name, args in self.ext.calls if name.endswith('send')]
    def test_restart_arms_recorded_parent_at_current_watermark_only(self):
        self.settle(5); self.baseline(); self.service.pump(); self.assertFalse(self.sends())
        self.assertEqual(self.service.auto.detail('r1')['state'], 'armed')
        self.settle(6); self.service.pump(); self.assertEqual(len(self.sends()), 1)
        self.service = AgentNotices(self.ext); self.baseline(); self.settle(6); self.service.pump()
        self.assertEqual(len(self.sends()), 1)
        self.settle(7); self.service.pump(); self.assertEqual(len(self.sends()), 2)
        self.assertTrue(any('baseline' in str(row) for row in self.ext.logs))
    def test_gap_drops_offer_and_rearms_without_replaying_missed_notice(self):
        self.baseline(); self.settle(1)
        self.service.on_event('missed', {}); self.service.pump(); self.assertFalse(self.sends())
        self.assertIn('gap', str(self.service.auto.detail('r1')))
        self.settle(2); self.service.pump(); self.assertEqual(len(self.sends()), 1)
    def test_known_degradation_skips_until_successful_resync(self):
        self.baseline(); self.settle(1); self.ext.degraded = 'missing snapshot'
        self.service.pump(); self.assertFalse(self.sends())
        self.assertEqual(self.service.auto.detail('r1')['state'], 'skipped: gap')
        self.ext.degraded = None; self.service.on_event('missed', {})
        self.service.pump(); self.assertFalse(self.sends())
        self.settle(2); self.service.pump(); self.assertEqual(len(self.sends()), 1)
    def test_session_epoch_and_provider_change_rebaseline_existing_history(self):
        self.baseline(); self.settle(1); self.service.pump()
        native = self.ext.resources['r1']['data']['agent']
        native['epoch'] = 'new-epoch'; native['session']['id'] = 'new-session'; native['settled'] = None
        self.ext.providers['pi-r1']['generation'] = 2
        self.service.on_event('resource', copy.deepcopy(self.ext.resources['r1']))
        self.service.pump(); self.assertEqual(len(self.sends()), 1)
        self.settle(1); self.service.pump(); self.assertEqual(len(self.sends()), 2)
    def test_toggle_off_is_durable_across_restart_and_on_never_replays(self):
        self.baseline(); self.settle(1)
        self.service.auto.toggle({'resource': 'r1', 'value': False})
        self.service.pump(); self.assertFalse(self.sends())
        self.service = AgentNotices(self.ext); self.baseline()
        self.assertEqual(self.service.auto.detail('r1')['state'], 'off')
        self.settle(2); self.service.pump(); self.assertFalse(self.sends())
        self.service.auto.toggle({'resource': 'r1', 'value': True})
        self.service.pump(); self.assertFalse(self.sends())
        self.settle(3); self.service.pump(); self.assertEqual(len(self.sends()), 1)
    def test_missing_permission_has_plain_status_and_owner_allow_only(self):
        del self.ext.entries['doc/agents/grants/notice']
        self.baseline()
        self.assertIn('not allowed yet', self.service.auto.detail('r1')['reason'])
        with self.assertRaises(VqroError): self.service.auto.allow({'resource': 'r1'})
        self.assertFalse(any(name.endswith('grants') for name, _ in self.ext.calls))
        self.ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:owner')
        self.service.auto.allow({'resource': 'r1'})
        self.assertEqual(len([1 for name, _ in self.ext.calls if name.endswith('grants')]), 1)
        self.assertEqual(self.service.auto.detail('r1')['state'], 'armed')
    def test_parent_restore_view_rebind_requires_exact_new_target_permission(self):
        self.ext.entries['doc/agent-restore/views/parent'] = {'version': 1, 'value': {'resource': 'r2'}}
        self.ext.entries['doc/agent-restore/views/agents-r1']['value']['notice_parent']['view'] = 'parent'
        self.baseline()
        self.ext.resources['r3'] = resource('r3', 'p:replacement')
        self.ext.providers['pi-r3'] = {'generation': 1, 'connected': True}
        self.ext.entries['doc/agent-restore/views/parent']['value']['resource'] = 'r3'
        self.service.on_event('entries', {})
        self.assertEqual(self.service.auto.detail('r1')['state'], 'not set up')
        self.assertIn('r3', self.service.auto.detail('r1')['reason'])
        self.assertFalse(any(name.endswith('grants') for name, _ in self.ext.calls))
    def test_unknown_send_is_not_retried_by_ordinary_reconciliation(self):
        self.baseline(); self.ext.fail = 'timeout'; self.settle(1); self.service.pump()
        for seq in (1, 2, 3):
            self.settle(seq); self.service.auto.reconcile('ordinary event'); self.service.pump()
        self.assertEqual(len(self.sends()), 1)
        self.assertIn('timeout', str(self.service.auto.detail('r1')))
    def test_unrelated_child_setup_does_not_reactivate_an_unknown_send(self):
        self.baseline(); self.ext.fail = 'timeout'; self.settle(1); self.service.pump()
        self.ext.fail = None
        self.ext.resources['r3'] = resource('r3', 'p:other-child')
        self.ext.providers['pi-r3'] = {'generation': 1, 'connected': True}
        self.ext.entries['doc/agent-restore/views/agents-r3'] = {'version': 1, 'value': {
            'resource': 'r3', 'notice_parent': {'agent': 'r2'}}}
        self.service.auto.setup({'resource': 'r3'})
        self.settle(2); self.service.pump()
        self.assertEqual(len(self.sends()), 1)
    def test_no_recorded_parent_never_uses_focus_or_invents_owner_recipient(self):
        del self.ext.entries['doc/agent-restore/views/agents-r1']
        self.baseline(); self.settle(1); self.service.pump(); self.assertFalse(self.sends())
        self.assertIn('recorded parent', self.service.auto.detail('r1')['reason'])


if __name__ == '__main__': unittest.main()
