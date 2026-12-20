"""Protected restart continuity through real handlers; no native/core effects."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import test_coordination_launch_notices as existing
import test_coordination_service as fixture


class RestartContinuityTests(unittest.TestCase):
    def setUp(self):
        existing.LaunchNoticeTests.setUp(self)
        self.ext.providers.update({row['provider']: {'id': row['provider'], 'role': 'runtime',
            'software': {'name': 'vqro-bridge-pi'}, 'connected': True, 'synced': True, 'generation': 1}
            for row in self.ext.resources.values() if row.get('kind') == 'agent'})

    fresh = existing.LaunchNoticeTests.fresh
    launch = existing.LaunchNoticeTests.launch
    arm = existing.LaunchNoticeTests.arm
    native = existing.LaunchNoticeTests.native
    settled = existing.LaunchNoticeTests.settled

    def command(self, name, args, principal='p:lead', author='client:boot:pi'):
        actor = 'extension:pi' if author == 'client:boot:pi' and (name == 'notice.launch' or name.startswith('notice.restart.')) else principal
        return self.service.handle('command.invoke', {'name': 'coordination.' + name, 'args': args,
            'principal': principal, 'actor': actor, 'initiator': principal, 'author': author, 'caller': author})

    def reserve(self, source):
        intent = self.command('notice.restart.prepare', self.fresh(source=source, attempt='attempt-' + source, launcher='pi'),
                              'p:owner', 'client:boot:owner')['intent']
        return self.command('notice.restart.reserve', self.fresh(intent=intent), 'extension:pi')['reservation']

    def replace(self, old, new, host, admitted=True):
        if admitted:
            for key, row in self.service.engine.store.view().items():
                if key.startswith('restart-reservations/') and row['value']['source']['id'] == old and row['value']['state'] == 'reserved':
                    self.command('notice.restart.stop_admitted', self.fresh(reservation=row['value']['reservation']), 'extension:pi')
        original = self.ext.resources[old]
        self.ext.resources[host] = dict(self.ext.resources[original['host']], id=host, incarnation='host-' + host)
        child = existing.endpoint(new, original['principal'], host)
        child['data']['agent']['session'] = copy.deepcopy(original['data']['agent']['session'])
        self.ext.resources[new] = child
        self.ext.providers[child['provider']] = {'id': child['provider'], 'role': 'runtime',
            'software': {'name': 'vqro-bridge-pi'}, 'connected': True, 'synced': True, 'generation': 1}
        original['state'] = 'finished'
        original['data']['agent']['lifecycle'] = 'ended'
        return new

    def witness(self, reservation, host):
        return self.command('notice.restart.spawn_observed', self.fresh(reservation=reservation, spawn=host, effect='effect-' + host), 'extension:pi')

    def attest(self, reservation, child):
        return self.command('notice.restart.attest', self.fresh(reservation=reservation, child=child), 'extension:pi')

    def test_only_live_owner_initiation_can_prepare_through_verified_pi(self):
        self.launch()
        prepared = self.command('notice.restart.prepare', self.fresh(source='r2', attempt='owner-forwarded', launcher='pi'),
                                'p:owner', 'client:boot:pi')
        self.assertEqual(prepared['state'], 'prepared')
        for principal, author in (('extension:pi', 'client:boot:pi'), ('p:child', 'client:boot:child')):
            with self.assertRaises(fixture.PolicyError):
                self.command('notice.restart.prepare', self.fresh(source='r2', attempt='not-owner', launcher='pi'), principal, author)

    def test_refused_unstarted_restart_leaves_original_receipt_and_arm_untouched(self):
        receipt = self.launch()['receipt']
        self.arm(receipt)
        before = copy.deepcopy(self.service.engine.store.snapshot())
        reservation = self.reserve('r2')
        self.command('notice.restart.cancel', self.fresh(reservation=reservation), 'extension:pi')
        after = self.service.engine.store.snapshot()
        for key in ('launch-receipts/' + receipt, 'launch-notice-arms/' + receipt):
            self.assertEqual(after[key], before[key])
        self.assertEqual(self.service.engine.launch_notices.effective(receipt)['child']['id'], 'r2')

    def test_concurrent_parent_and_child_restart_preserves_both_slots_and_original_bytes(self):
        receipt = self.launch()['receipt']
        self.arm(receipt)
        original = copy.deepcopy(self.service.engine.launch_notices.get(receipt))
        parent, child = self.reserve('r1'), self.reserve('r2')
        self.replace('r1', 'r3', 'r13')
        self.replace('r2', 'r4', 'r14')
        self.service.engine.lifecycle_sweep()
        self.assertEqual(self.service.engine.launch_notices.get(receipt), original)
        self.witness(child, 'r14')
        self.witness(parent, 'r13')
        self.attest(parent, 'r3')
        self.attest(child, 'r4')
        current = self.service.engine.launch_notices.effective(receipt)
        self.assertEqual(current['child']['id'], 'r4')
        self.assertEqual(current['launcher']['agent']['id'], 'r3')
        self.assertEqual(self.service.engine.launch_notices.get(receipt), original)
        self.assertTrue(any(k.startswith('launch-lineage/') for k in self.service.engine.store.view()))

    def test_failed_unwitnessed_restart_cannot_retarget_or_delete_original_relation(self):
        receipt = self.launch()['receipt']
        original = copy.deepcopy(self.service.engine.launch_notices.get(receipt))
        reservation = self.reserve('r2')
        self.replace('r2', 'r4', 'r14')
        with self.assertRaises(fixture.PolicyError):
            self.attest(reservation, 'r4')
        self.service.engine.lifecycle_sweep()
        self.assertEqual(self.service.engine.launch_notices.get(receipt), original)
        self.assertEqual(self.service.engine.launch_notices.effective(receipt)['child']['id'], 'r2')

    def test_new_child_after_parent_restart_uses_attested_parent_association(self):
        receipt = self.launch()['receipt']
        reservation = self.reserve('r1')
        self.replace('r1', 'r3', 'r13')
        self.witness(reservation, 'r13')
        self.attest(reservation, 'r3')
        self.ext.resources['r14'] = dict(self.ext.resources['r10'], id='r14', incarnation='host-r14', principal='p:next')
        self.ext.resources['r4'] = existing.endpoint('r4', 'p:next', 'r14')
        launched = self.launch(child='r4', spawn='r14', effect='effect-next')['receipt']
        self.assertEqual(self.service.engine.launch_notices.get(launched)['launcher']['agent']['id'], 'r3')
        self.assertEqual(self.service.engine.launch_notices.get(receipt)['launcher']['agent']['id'], 'r1')

    def test_successor_removal_is_tracked_and_can_retire_the_logical_relation(self):
        receipt = self.launch()['receipt']
        reservation = self.reserve('r2')
        self.replace('r2', 'r4', 'r14')
        self.witness(reservation, 'r14')
        self.attest(reservation, 'r4')
        self.service.engine.launch_notices.departure('r4', 'closed')
        self.ext.resources.pop('r4')
        self.service.engine.lifecycle_sweep()
        self.assertNotIn('launch-receipts/' + receipt, self.service.engine.store.view())

    def test_spawn_witness_requires_recorded_stop_admission(self):
        self.launch()
        reservation = self.reserve('r2')
        self.replace('r2', 'r4', 'r14', admitted=False)
        with self.assertRaises(fixture.PolicyError):
            self.witness(reservation, 'r14')

    def test_witness_survives_coordinator_reload_without_reconstructing_old_identity(self):
        receipt = self.launch()['receipt']
        original = copy.deepcopy(self.service.engine.launch_notices.get(receipt))
        reservation = self.reserve('r2')
        self.replace('r2', 'r4', 'r14')
        self.witness(reservation, 'r14')
        self.ext.resources.pop('r2')
        self.ext.providers['pi-r2'].update(connected=False, synced=False)
        self.service = fixture.CoordinationService(self.ext)
        self.attest(reservation, 'r4')
        self.assertEqual(self.service.engine.launch_notices.get(receipt), original)
        self.assertEqual(self.service.engine.launch_notices.effective(receipt)['child']['id'], 'r4')

    def test_new_core_epoch_isolates_active_lineage_without_breaking_ordinary_coordination(self):
        receipt=self.launch()['receipt']; reservation=self.reserve('r2')
        self.replace('r2','r4','r14'); self.witness(reservation,'r14'); self.attest(reservation,'r4')
        self.ext.epoch='different-core-epoch'
        self.service=fixture.CoordinationService(self.ext)
        self.assertEqual(self.service.bootstrap_state,'ready',self.service.unavailable)
        self.assertIsNotNone(self.service.engine)
        result=self.command('inbox.send',self.fresh(submission=self.service.engine.window()['epoch']+':ordinary-new-core',to={'agent':'r4'},mode='start',
                            content=[{'type':'text','text':'ordinary message'}]),'p:owner','client:boot:owner')
        self.assertEqual(result['state'],'recorded')
        listed=self.command('notice.list',{'children':['r4']},'extension:agent-notices','client:boot:notices')
        self.assertIn('retired',str(listed))
        self.assertEqual(self.service.engine.restart_continuity.status()['state'],'retired_epoch')
        # Retired unrelated relations cannot poison a new exact-source reservation either.
        fresh_reservation=self.reserve('r4')
        self.command('notice.restart.cancel',self.fresh(reservation=fresh_reservation),'extension:pi')
        self.service.engine.lifecycle_sweep()
        self.assertEqual(self.service.bootstrap_state,'ready')
        with self.assertRaises(fixture.PolicyError): self.arm(receipt)
        with self.assertRaises(fixture.PolicyError): self.attest(reservation,'r4')
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.vqro.calls))

    def test_reserve_funds_future_lineage_before_any_stop_can_be_admitted(self):
        from coordination_engine import CONTROL_ADMISSION_RECORDS
        receipt = self.launch()['receipt']
        intent = self.command('notice.restart.prepare', self.fresh(source='r2', attempt='capacity', launcher='pi'),
                              'p:owner', 'client:boot:owner')['intent']
        store = self.service.engine.store
        budget = len(store.view()) + 6
        limit = store.record_limit
        while limit - (limit + 9) // 10 - CONTROL_ADMISSION_RECORDS > budget:
            limit -= 1
        store.record_limit = limit
        original = copy.deepcopy(self.service.engine.launch_notices.get(receipt))
        with self.assertRaises(fixture.PolicyError) as error:
            self.command('notice.restart.reserve', self.fresh(intent=intent), 'extension:pi')
        self.assertEqual(error.exception.kind, 'quota')
        self.assertEqual(self.service.engine.launch_notices.get(receipt), original)
        self.assertFalse(any(k.startswith('restart-reservations/') for k in store.view()))

    def test_cached_operation_does_not_bypass_managed_launcher_verification(self):
        self.launch()
        intent = self.command('notice.restart.prepare', self.fresh(source='r2', attempt='cached', launcher='pi'),
                              'p:owner', 'client:boot:owner')['intent']
        args = self.fresh(intent=intent)
        self.command('notice.restart.reserve', args, 'extension:pi')
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.reserve', args, 'extension:pi', 'client:boot:other')

    def test_source_and_successor_must_be_actual_pi_runtime_providers(self):
        self.launch()
        self.ext.providers['pi-r2']['software']['name'] = 'vqro-bridge-codex'
        with self.assertRaises(fixture.PolicyError):
            self.reserve('r2')
        self.ext.providers['pi-r2']['software']['name'] = 'vqro-bridge-pi'
        reservation = self.reserve('r2')
        self.replace('r2', 'r4', 'r14')
        self.witness(reservation, 'r14')
        self.ext.providers['pi-r4']['software']['name'] = 'vqro-bridge-claude'
        with self.assertRaises(fixture.PolicyError):
            self.attest(reservation, 'r4')

    def test_never_attempted_notice_follows_parent_but_not_an_ordinary_message(self):
        receipt = self.launch()['receipt']
        arm = self.arm(receipt)['arm']
        self.native(1)
        sent = self.settled(receipt, arm, 1)
        args = self.fresh(submission='placeholder', to='r1', mode='start',content=[{'type':'text','text':'ordinary message'}])
        args['submission'] = args['op']
        ordinary = self.command('inbox.send', args, 'p:owner')['delivery']
        reservation = self.reserve('r1')
        self.replace('r1','r3','r13')
        self.witness(reservation,'r13')
        self.attest(reservation,'r3')
        self.assertEqual(self.service.engine.get(sent['delivery'])['to']['agent'],'r3')
        self.assertIsNone(self.service.engine.get(sent['delivery'])['attempt'])
        self.assertEqual(self.service.engine.get(ordinary)['to']['agent'],'r1')
        preview = self.service.engine.scope_preview('workspace')
        self.command('scope',self.fresh(action='resume',scope='workspace',expect=preview['expect']),'p:owner')
        self.service.engine.dispatch_one('r3')
        calls = [args for method,args in self.ext.vqro.calls if method == 'resource.invoke']
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0]['resource'],'r3')

    def test_typed_settlement_during_parent_hold_is_held_then_follows_successor(self):
        receipt = self.launch()['receipt']
        arm = self.arm(receipt)['arm']
        reservation = self.reserve('r1')
        self.replace('r1','r3','r13')
        self.native(1)
        sent = self.settled(receipt, arm, 1)
        self.assertEqual(sent['state'],'held')
        self.assertFalse(any(method == 'resource.invoke' for method,_ in self.ext.vqro.calls))
        self.witness(reservation,'r13')
        self.attest(reservation,'r3')
        self.assertEqual(self.service.engine.get(sent['delivery'])['to']['agent'],'r3')

    def test_attempted_notice_never_moves_or_replays(self):
        receipt = self.launch()['receipt']
        arm = self.arm(receipt)['arm']
        self.native(1)
        sent = self.settled(receipt, arm, 1)
        preview = self.service.engine.scope_preview('workspace')
        self.command('scope',self.fresh(action='resume',scope='workspace',expect=preview['expect']),'p:owner')
        self.service.engine.dispatch_one('r1')
        self.assertIsNotNone(self.service.engine.get(sent['delivery'])['attempt'])
        reservation = self.reserve('r1')
        self.replace('r1','r3','r13')
        self.witness(reservation,'r13')
        self.attest(reservation,'r3')
        self.assertEqual(self.service.engine.get(sent['delivery'])['to']['agent'],'r1')
        self.service.engine.dispatch_one('r3')
        self.assertEqual(sum(method == 'resource.invoke' for method,_ in self.ext.vqro.calls),1)

    def test_concurrent_child_ready_first_can_hold_a_new_typed_event_for_its_parent(self):
        receipt = self.launch()['receipt']
        original_arm = self.arm(receipt)['arm']
        parent, child = self.reserve('r1'), self.reserve('r2')
        self.replace('r1','r3','r13'); self.replace('r2','r4','r14')
        self.witness(child,'r14'); self.witness(parent,'r13')
        self.attest(child,'r4')
        current = self.service.engine.launch_notices.effective(receipt)
        resumed = self.command('notice.arm',self.fresh(receipt=receipt,**{'continue':current['continuity']}),
                               'extension:agent-notices','client:boot:notices')
        self.assertEqual(resumed['arm'],original_arm)
        native = self.ext.resources['r4']['data']['agent']
        native['settled'] = {'seq':1,'run':'new-run','session':native['session']['id'],
                             'reason':'end_turn','state':'idle','native':'agent_settled'}
        sent = self.settled(receipt,original_arm,1)
        self.assertEqual(sent['state'],'held')
        self.attest(parent,'r3')
        self.assertEqual(self.service.engine.get(sent['delivery'])['to']['agent'],'r3')
        self.assertIn('r4 settled',self.service.engine.get(sent['delivery'])['content'][0]['text'])

    def test_current_off_and_explicit_rearm_do_not_revive_a_migrated_notice(self):
        for control in ('off','rearm','extension-off','extension-off-on'):
            with self.subTest(control=control):
                self.setUp()
                receipt=self.launch()['receipt']; arm=self.arm(receipt)['arm']; self.native(1)
                sent=self.settled(receipt,arm,1)
                reservation=self.reserve('r1'); self.replace('r1','r3','r13'); self.witness(reservation,'r13'); self.attest(reservation,'r3')
                if control == 'off':
                    self.ext.entries['doc/agent-notices/config/resource-r2']={'version':1,'value':{'enabled':False}}
                elif control.startswith('extension-'):
                    self.ext.entries['extension/agent-notices']={'version':1,'value':{'enabled':False}}
                    if control == 'extension-off-on':
                        self.ext.entries['extension/agent-notices']={'version':2,'value':{'enabled':True}}
                else:
                    self.arm(receipt)  # explicit new baseline must revoke old fixed intent
                preview=self.service.engine.scope_preview('workspace')
                self.command('scope',self.fresh(action='resume',scope='workspace',expect=preview['expect']),'p:owner')
                self.service.engine.dispatch_one('r3')
                self.assertIsNone(self.service.engine.get(sent['delivery'])['attempt'])
                self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.vqro.calls))

    def test_migrated_notice_does_not_cross_an_unrelated_source_session_reset(self):
        receipt=self.launch()['receipt']; arm=self.arm(receipt)['arm']; self.native(1)
        sent=self.settled(receipt,arm,1)
        reservation=self.reserve('r1'); self.replace('r1','r3','r13'); self.witness(reservation,'r13'); self.attest(reservation,'r3')
        self.ext.resources['r2']['data']['agent']['session']['id']='unrelated-session'
        preview=self.service.engine.scope_preview('workspace')
        self.command('scope',self.fresh(action='resume',scope='workspace',expect=preview['expect']),'p:owner')
        self.service.engine.dispatch_one('r3')
        self.assertIsNone(self.service.engine.get(sent['delivery'])['attempt'])
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.vqro.calls))

    def test_continuation_requires_a_nonempty_one_shot_protected_marker(self):
        receipt=self.launch()['receipt']; self.arm(receipt)
        for marker in (None,'','not-an-activation'):
            with self.subTest(marker=marker), self.assertRaises(fixture.PolicyError):
                self.command('notice.arm',self.fresh(receipt=receipt,**{'continue':marker}),
                             'extension:agent-notices','client:boot:notices')

    def test_prospective_lineage_bound_refuses_before_another_stop(self):
        self.launch()
        with patch('coordination_restart_continuity.MAX_HOPS',3,create=True):
            old='r2'
            for index in (3,4):
                new='r'+str(index); host='r'+str(index+10)
                reservation=self.reserve(old); self.replace(old,new,host); self.witness(reservation,host); self.attest(reservation,new)
                old=new
            with self.assertRaises(fixture.PolicyError) as error:
                self.reserve(old)
            self.assertEqual(error.exception.kind,'quota')
            self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.vqro.calls))

    def test_cancelled_history_is_compact_bounded_and_does_not_consume_lifetime_capacity(self):
        self.launch()
        latest=None
        for _ in range(600):
            latest=self.reserve('r2')
            self.command('notice.restart.cancel',self.fresh(reservation=latest),'extension:pi')
        rows=self.service.engine.store.view()
        finals=[row['value'] for key,row in rows.items() if key.startswith(('restart-intents/','restart-reservations/'))]
        self.assertLessEqual(len(finals),64)
        self.assertTrue(all(row['state']=='cancelled' for row in finals))
        self.assertTrue(all('receipt_versions' not in row and 'slots' not in row for row in finals))
        current=self.command('notice.restart.get',{'reservation':latest},'extension:pi')
        self.assertEqual(current['state'],'cancelled')
        self.assertFalse(any(key.startswith('restart-sources/') for key in rows))

    def test_reload_reclaims_old_full_cancelled_rows_and_consumed_intents_in_bounded_batches(self):
        from coordination_engine import Working
        self.launch()
        with patch.object(self.service.engine.restart_continuity, 'reclaim'):
            for _ in range(70):
                reservation=self.reserve('r2')
                full=self.command('notice.restart.get',{'reservation':reservation},'extension:pi')
                intent=self.service.engine.store.get('restart-intents/'+full['intent'])['value']
                self.command('notice.restart.cancel',self.fresh(reservation=reservation),'extension:pi')
                work=Working(self.service.engine)
                work.put('restart-intents/'+full['intent'],intent)
                work.put('restart-reservations/'+reservation,dict(full,state='cancelled'))
                work.commit(control=True)
        self.service=fixture.CoordinationService(self.ext)
        for _ in range(8): self.service.engine.lifecycle_sweep()
        finals=[row['value'] for key,row in self.service.engine.store.view().items()
                if key.startswith(('restart-intents/','restart-reservations/'))]
        self.assertLessEqual(len(finals),64)
        self.assertTrue(all(row['state']=='cancelled' and 'slots' not in row and 'pin' not in row for row in finals))
        self.assertEqual(self.command('notice.restart.get',{'reservation':reservation},'extension:pi')['state'],'cancelled')

    def test_active_attestation_drops_unused_pre_stop_receipt_snapshot(self):
        self.launch(); reservation=self.reserve('r2')
        self.replace('r2','r4','r14'); self.witness(reservation,'r14'); self.attest(reservation,'r4')
        active=self.command('notice.restart.get',{'reservation':reservation},'extension:pi')
        self.assertNotIn('receipt_versions',active)

    def test_positive_relation_retirement_reclaims_final_restart_metadata_after_reload(self):
        receipt=self.launch()['receipt']; reservation=self.reserve('r2')
        self.replace('r2','r4','r14'); self.witness(reservation,'r14'); self.attest(reservation,'r4')
        self.ext.resources['r4']['state']='finished'; self.ext.resources['r4']['data']['agent']['lifecycle']='ended'
        self.ext.resources['r14']['state']='finished'
        self.service=fixture.CoordinationService(self.ext)
        for _ in range(4): self.service.engine.lifecycle_sweep()
        rows=self.service.engine.store.view()
        self.assertNotIn('launch-receipts/'+receipt,rows)
        self.assertFalse(any(key.startswith(('restart-intents/','restart-reservations/','restart-sources/','restart-heads/','launch-lineage/')) for key in rows))

    def test_cleanup_keeps_live_association_and_uncertain_stop_authority(self):
        receipt=self.launch()['receipt']; parent=self.reserve('r1')
        self.replace('r1','r3','r13'); self.witness(parent,'r13'); self.attest(parent,'r3')
        self.ext.resources['r2']['state']='finished'; self.ext.resources['r2']['data']['agent']['lifecycle']='ended'
        self.service.engine.lifecycle_sweep()
        self.assertNotIn('launch-receipts/'+receipt,self.service.engine.store.view())
        self.assertTrue(any(key.startswith('launch-lineage/') for key in self.service.engine.store.view()))
        held=self.reserve('r3')
        self.command('notice.restart.stop_admitted',self.fresh(reservation=held),'extension:pi')
        self.ext.resources['r3']['state']='finished'; self.ext.resources['r3']['data']['agent']['lifecycle']='ended'
        for _ in range(4): self.service.engine.lifecycle_sweep()
        self.assertEqual(self.command('notice.restart.get',{'reservation':held},'extension:pi')['state'],'stopping')

    def test_reclamation_keeps_predecessor_until_live_tail_ends_then_reclaims_chain(self):
        receipt=self.launch()['receipt']
        first=self.reserve('r2')
        self.replace('r2','r4','r14'); self.witness(first,'r14'); self.attest(first,'r4')
        second=self.reserve('r4')
        self.replace('r4','r5','r15'); self.witness(second,'r15'); self.attest(second,'r5')
        self.ext.resources['r1']['state']='finished'; self.ext.resources['r1']['data']['agent']['lifecycle']='ended'
        for _ in range(4): self.service.engine.lifecycle_sweep()
        self.assertNotIn('launch-receipts/'+receipt,self.service.engine.store.view())
        self.assertEqual(self.service.engine.restart_continuity.association('r2','p:child',self.ext.resources),'r5')
        self.ext.resources['r5']['state']='finished'; self.ext.resources['r5']['data']['agent']['lifecycle']='ended'
        self.ext.resources['r15']['state']='finished'
        for _ in range(4): self.service.engine.lifecycle_sweep()
        self.assertFalse(any(key.startswith('launch-lineage/') for key in self.service.engine.store.view()))

    def test_fixed_message_reference_retains_positively_retired_lineage(self):
        receipt=self.launch()['receipt']; reservation=self.reserve('r2')
        self.replace('r2','r4','r14'); self.witness(reservation,'r14')
        lineage=self.attest(reservation,'r4')['lineage']
        for field in ('continuity', 'continuity_reservations', 'funded_by'):
            with self.subTest(field=field):
                from coordination_engine import Working
                work=Working(self.service.engine)
                notice={'continuity':{'lineage':lineage}, 'continuity_reservations':[reservation],
                        'funded_by':reservation}
                work.put('message/reference-fixture',{'launch_notice':{field:notice[field]}})
                work.commit(control=True)
                self.ext.resources['r4']['state']='finished'; self.ext.resources['r4']['data']['agent']['lifecycle']='ended'
                self.ext.resources['r14']['state']='finished'
                self.service.engine.launch_notices.sweep()
                self.assertIn('launch-lineage/'+lineage,self.service.engine.store.view())
        work=Working(self.service.engine); work.delete('message/reference-fixture'); work.commit(control=True)
        self.service.engine.launch_notices.sweep()
        self.assertNotIn('launch-lineage/'+lineage,self.service.engine.store.view())

    def test_retained_prior_epoch_relation_isolates_fresh_owner_and_agent_launches(self):
        receipt = self.launch()['receipt']
        original = copy.deepcopy(self.ext.resources['r2'])
        reservation = self.reserve('r2')
        self.replace('r2', 'r4', 'r14')
        self.witness(reservation, 'r14')
        self.attest(reservation, 'r4')
        self.ext.resources.pop('r2')
        self.ext.providers['pi-r2'].update(connected=False, synced=False)
        self.ext.epoch = 'next-core'
        self.service = fixture.CoordinationService(self.ext)
        self.service.engine.lifecycle_sweep()
        saved = copy.deepcopy(self.service.engine.launch_notices.get(receipt))
        self.assertEqual(self.service.bootstrap_state, 'ready')
        for child, host, initiator in [('r5', 'r15', 'p:owner'), ('r6', 'r16', 'p:lead'),
                                       ('r7', 'r17', 'p:child')]:
            self.ext.resources[host] = dict(self.ext.resources['r10'], id=host, incarnation='host-' + host,
                                            principal='p:new-' + child)
            self.ext.resources[child] = existing.endpoint(child, 'p:new-' + child, host)
            self.ext.providers['pi-' + child] = {'role': 'runtime', 'software': {'name': 'vqro-bridge-pi'},
                                               'connected': True, 'synced': True, 'generation': 1}
            answer = self.command('notice.launch', self.fresh(child=child, spawn=host, effect='effect-' + child), initiator)
            self.assertEqual(answer['state'], 'recorded')
        self.assertEqual(self.service.engine.launch_notices.get(receipt), saved)
        with self.assertRaises(fixture.PolicyError):
            self.service.engine.launch_notices.effective(receipt)
        # The old original incarnation remains immutable even if observed again.
        self.ext.resources['r2'] = original
        with self.assertRaises(fixture.PolicyError):
            self.launch(child='r2', spawn='r10', effect='not-a-new-original')

    def test_cancel_historical_backlog_reserves_enclosing_transaction_bookkeeping(self):
        self.launch()
        with patch.object(self.service.engine.restart_continuity, 'reclaim'):
            for _ in range(90):
                reservation = self.reserve('r2')
                self.command('notice.restart.cancel', self.fresh(reservation=reservation), 'extension:pi')
        self.service = fixture.CoordinationService(self.ext)
        reservation = self.reserve('r2')
        result = self.command('notice.restart.cancel', self.fresh(reservation=reservation), 'extension:pi')
        self.assertEqual(result['state'], 'cancelled')
        self.assertFalse(any(key.startswith('restart-sources/') for key in self.service.engine.store.view()))
        intent = self.command('notice.restart.prepare', self.fresh(source='r2', attempt='no-reservation', launcher='pi'),
                              'p:owner', 'client:boot:owner')['intent']
        result = self.command('notice.restart.cancel', self.fresh(intent=intent), 'extension:pi')
        self.assertEqual(result['state'], 'cancelled')
        for _ in range(8):
            self.service.engine.lifecycle_sweep()
        finals = [row['value'] for key, row in self.service.engine.store.view().items()
                  if key.startswith(('restart-intents/', 'restart-reservations/'))]
        self.assertLessEqual(len(finals), 64)

    def test_owner_cannot_fabricate_immediate_launcher_spawn_witness(self):
        self.launch()
        reservation = self.reserve('r2')
        self.replace('r2', 'r4', 'r14')
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.spawn_observed', self.fresh(reservation=reservation, spawn='r14', effect='fake'),
                         'p:owner', 'client:boot:owner')
        with self.assertRaises(fixture.PolicyError):
            self.attest(reservation, 'r4')


if __name__ == '__main__':
    unittest.main()
