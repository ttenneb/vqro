"""Protected restart continuity through real handlers; no native/core effects."""
import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import test_coordination_launch_notices as existing
import test_coordination_service as fixture


class RestartContinuityTests(unittest.TestCase):
    def setUp(self):
        existing.LaunchNoticeTests.setUp(self)
        self.ext.providers.update({row['provider']: {'id': row['provider'], 'role': 'runtime',
            'software': {'name': 'vqro-bridge-pi'}, 'connected': True, 'synced': True}
            for row in self.ext.resources.values() if row.get('kind') == 'agent'})

    fresh = existing.LaunchNoticeTests.fresh
    launch = existing.LaunchNoticeTests.launch
    arm = existing.LaunchNoticeTests.arm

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
            'software': {'name': 'vqro-bridge-pi'}, 'connected': True, 'synced': True}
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
