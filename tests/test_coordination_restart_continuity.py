"""Protected restart continuity through real handlers; no native/core effects."""
import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import test_coordination_launch_notices as existing
import test_coordination_service as fixture


class RestartContinuityTests(unittest.TestCase):
    setUp = existing.LaunchNoticeTests.setUp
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

    def replace(self, old, new, host):
        original = self.ext.resources[old]
        self.ext.resources[host] = dict(self.ext.resources[original['host']], id=host, incarnation='host-' + host)
        child = existing.endpoint(new, original['principal'], host)
        child['data']['agent']['session'] = copy.deepcopy(original['data']['agent']['session'])
        self.ext.resources[new] = child
        original['state'] = 'finished'
        original['data']['agent']['lifecycle'] = 'ended'
        return new

    def witness(self, reservation, host):
        return self.command('notice.restart.spawn_observed', self.fresh(reservation=reservation, spawn=host, effect='effect-' + host), 'extension:pi')

    def attest(self, reservation, child):
        return self.command('notice.restart.attest', self.fresh(reservation=reservation, child=child), 'extension:pi')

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
