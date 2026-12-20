"""Automatic arm is a protected-receipt baseline, never replay of snapshot/missed work."""
import copy
import unittest
from test_agent_notices import Ext, resource, receipt
from agent_notices import AgentNotices
from vqro_ext import VqroError


class AutoExt(Ext):
    def __init__(self):
        super().__init__()
        self.entries['doc/agent-restore/views/agents-r1'] = {'version': 1, 'value': {
            'resource': 'r1', 'notice_parent': {'agent': 'r2', 'via': 'launcher'}}}
        self.live, self.logs, self.notices, self.declarations = {}, [], [], {}
    def publish(self, view, content): self.live[view] = copy.deepcopy(content)
    def contribute(self, entries, **kwargs): self.declarations = copy.deepcopy(entries)
    def log(self, *args): self.logs.append(args)
    def notify(self, *args): self.notices.append(args)


class AutoTests(unittest.TestCase):
    def setUp(self):
        self.ext = AutoExt(); self.service = AgentNotices(self.ext)
    def baseline(self, reason='restart'):
        self.service.auto.reconcile(reason, force=True, refresh=True)
    def settle(self, seq, reason='end_turn'):
        n = self.ext.resources['r1']['data']['agent']
        n['settled'] = {'seq': seq, 'run': 'run' + str(seq), 'reason': reason, 'state': 'idle',
                        'session': n['session']['id'], 'native': 'agent_settled'}
        self.service.on_event('resource', copy.deepcopy(self.ext.resources['r1']))
    def sends(self): return [args for name, args in self.ext.calls if name == 'coordination.notice.settled']
    def test_live_child_keeps_its_arm_while_exact_parent_replacement_is_held(self):
        self.baseline()
        row = self.ext.receipt_rows[0]
        row['launcher']['agent'].update(provider='pi-r2',principal='p:parent',incarnation='i-r2')
        row['restart_parent'] = {'agent':'r2','incarnation':'i-r2','epoch':'e-r2','session':'s-r2',
                                 'generation':1,'core_epoch':'core-boot'}
        self.service.auto.refresh_receipts(self.service.capture()[0])
        self.ext.resources['r2']['state'] = 'finished'
        self.ext.resources['r2']['data']['agent']['lifecycle'] = 'ended'
        self.service.on_event('resource',copy.deepcopy(self.ext.resources['r2']))
        self.settle(1)
        self.service.pump()
        self.assertEqual(len(self.sends()),1)
        self.assertTrue(self.service.arms['r1']['active'])

    def test_protected_preference_anchor_keeps_off_before_original_pane_rebind(self):
        self.baseline()
        self.service.auto.toggle({'resource':'r1','value':False})
        self.ext.resources.pop('r1')
        self.ext.resources['r3'] = resource('r3','p:restored')
        self.ext.providers['pi-r3'] = {'generation':1,'connected':True}
        row = receipt('r3')
        row['preference'] = 'agents-r1'
        self.ext.receipt_rows = [row]
        self.baseline()
        self.assertEqual(self.service.auto.detail('r3')['state'],'off')
        self.assertNotIn('r3',self.service.arms)

    def test_restart_arms_protected_launcher_at_current_watermark_only(self):
        self.settle(5); self.baseline(); self.service.pump(); self.assertFalse(self.sends())
        self.assertEqual(self.service.auto.detail('r1')['state'], 'armed')
        self.settle(6); self.service.pump(); self.assertEqual(len(self.sends()), 1)
        self.service = AgentNotices(self.ext); self.baseline(); self.settle(6); self.service.pump()
        self.assertEqual(len(self.sends()), 1)
        self.settle(7); self.service.pump(); self.assertEqual(len(self.sends()), 2)
        self.assertTrue(any('baseline' in str(row) for row in self.ext.logs))
    def test_gap_drops_offer_and_rearms_without_replaying_missed_notice(self):
        self.baseline(); self.settle(1); self.service.on_event('missed', {}); self.service.pump()
        self.assertFalse(self.sends()); self.assertIn('gap', str(self.service.auto.detail('r1')))
        self.settle(2); self.service.pump(); self.assertEqual(len(self.sends()), 1)
    def test_known_degradation_skips_until_successful_resync(self):
        self.baseline(); self.settle(1); self.ext.degraded = 'missing snapshot'; self.service.pump()
        self.assertFalse(self.sends()); self.assertEqual(self.service.auto.detail('r1')['state'], 'skipped: gap')
        self.ext.degraded = None; self.service.on_event('missed', {}); self.service.pump()
        self.assertFalse(self.sends()); self.settle(2); self.service.pump(); self.assertEqual(len(self.sends()), 1)
    def test_same_incarnation_session_epoch_provider_change_rebaselines_history(self):
        self.baseline(); self.settle(1); self.service.pump()
        n = self.ext.resources['r1']['data']['agent']; n['epoch'] = 'new'; n['session']['id'] = 'new-session'; n['settled'] = None
        self.ext.providers['pi-r1']['generation'] = 2
        self.service.on_event('resource', copy.deepcopy(self.ext.resources['r1']))
        self.service.pump(); self.assertEqual(len(self.sends()), 1)
        self.settle(1); self.service.pump(); self.assertEqual(len(self.sends()), 2)
    def test_toggle_off_persists_restart_and_on_never_replays(self):
        self.baseline(); self.settle(1); self.service.auto.toggle({'resource': 'r1', 'value': False})
        self.service.pump(); self.assertFalse(self.sends())
        self.assertTrue(any(name == 'coordination.notice.arm' and args.get('off') for name, args in self.ext.calls))
        self.service = AgentNotices(self.ext); self.baseline()
        self.assertEqual(self.service.auto.detail('r1')['state'], 'off')
        self.settle(2); self.service.pump(); self.assertFalse(self.sends())
        self.service.auto.toggle({'resource': 'r1', 'value': True}); self.service.pump(); self.assertFalse(self.sends())
        self.settle(3); self.service.pump(); self.assertEqual(len(self.sends()), 1)
    def test_off_follows_stable_restore_view_without_inheriting_recipient_authority(self):
        self.baseline(); self.service.auto.toggle({'resource': 'r1', 'value': False})
        # The same presentation view now represents a genuinely new launch.
        self.ext.resources.pop('r1')
        self.ext.resources['r3'] = resource('r3', 'p:restored')
        self.ext.providers['pi-r3'] = {'generation': 1, 'connected': True}
        self.ext.entries['doc/agent-restore/views/agents-r1']['value'].update(resource='r3', pause_reason='restart')
        self.ext.receipt_rows = [receipt('r3')]
        self.service = AgentNotices(self.ext); self.baseline()
        self.assertEqual(self.service.auto.detail('r3')['state'], 'off')
        self.assertNotIn('r3', self.service.arms)
        # Even a persisted On cannot invent authority without a new receipt.
        self.ext.entries['doc/agent-notices/config/agents-r1']['value']['enabled'] = True
        self.ext.receipt_rows = []
        self.baseline()
        self.assertEqual(self.service.auto.detail('r3')['state'], 'not set up')
        self.assertEqual(self.service.auto.detail('r3')['reason'], 'after restore: no launch evidence for r3')
        self.assertNotIn('r3', self.service.arms)
    def test_no_receipt_is_plain_failure_without_grant_or_allow_workaround(self):
        self.ext.receipt_rows = []; self.baseline()
        self.assertIn('protected launch receipt', self.service.auto.detail('r1')['reason'])
        self.assertNotIn('agent-notices.allow', self.ext.handlers)
        self.assertFalse(any(name.endswith('grants') for name, _ in self.ext.calls))
    def test_mutable_parent_restore_view_never_transfers_protected_relation(self):
        self.ext.entries['doc/agent-restore/views/parent'] = {'version': 1, 'value': {'resource': 'r2'}}
        self.ext.entries['doc/agent-restore/views/agents-r1']['value']['notice_parent']['view'] = 'parent'
        self.baseline()
        self.ext.resources['r3'] = resource('r3', 'p:replacement')
        self.ext.providers['pi-r3'] = {'generation': 1, 'connected': True}
        self.ext.entries['doc/agent-restore/views/parent']['value']['resource'] = 'r3'
        self.service.on_event('entries', {})
        self.assertEqual(self.service.auto.detail('r1')['parent'], 'r2')
        self.assertEqual(self.service.arms['r1']['to']['agent'], 'r2')
    def test_unknown_send_not_retried_by_ordinary_or_unrelated_setup(self):
        self.baseline(); self.ext.fail = 'timeout'; self.settle(1); self.service.pump(); self.ext.fail = None
        self.ext.resources['r3'] = resource('r3', 'p:other-child')
        self.ext.providers['pi-r3'] = {'generation': 1, 'connected': True}
        self.ext.receipt_rows.append(receipt('r3'))
        self.service.auto.setup({'resource': 'r3'})
        for seq in (1, 2, 3):
            self.settle(seq); self.service.auto.reconcile('ordinary event'); self.service.pump()
        self.assertEqual(len(self.sends()), 1); self.assertIn('timeout', str(self.service.auto.detail('r1')))
    def test_forged_restore_record_cannot_replace_missing_protected_receipt(self):
        self.ext.receipt_rows = []
        self.ext.entries['doc/agent-restore/views/forged'] = {'value': {'resource': 'r1', 'notice_parent': {'agent': 'r2'}}}
        self.baseline(); self.settle(1); self.service.pump(); self.assertFalse(self.sends())
    def test_native_busy_outcome_is_shown_once_without_retrying_the_notice(self):
        self.baseline(); self.settle(1); self.service.pump()
        arm = self.service.arms['r1']
        event = {'domain': 'coord', 'changes': [{'key': 'operational/coord/message/d:notice', 'value': {
            'from': {'principal': 'extension:agent-notices'},
            'launch_notice': {'receipt': arm['receipt'], 'arm': arm['arm'], 'observation': {'seq': 1}},
            'result': {'notice': 'notice skipped: parent busy'}}}]}
        self.service.on_event('operational', event)
        self.assertEqual(self.service.auto.detail('r1')['state'], 'skipped: parent busy')
        count = len(self.ext.logs)
        self.service.on_event('operational', event); self.service.pump()
        self.assertEqual(len(self.ext.logs), count)
        self.assertEqual(len(self.sends()), 1)
    def test_owner_receipt_arms_without_inventing_an_agent_recipient(self):
        self.ext.receipt_rows[0]['launcher'] = {'kind': 'owner', 'principal': 'p:owner'}
        self.ext.receipt_rows[0]['initiator'] = 'p:owner'
        self.baseline(); self.assertEqual(self.service.arms['r1']['to'], {'kind': 'owner'})
        self.assertIsNone(self.service.arms['r1']['target'])
        self.settle(1); self.service.pump(); self.assertEqual(len(self.sends()), 1)
        self.assertNotIn('to', self.sends()[0])


if __name__ == '__main__': unittest.main()
