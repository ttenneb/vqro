"""Protected launch-receipt policy through public coordination handlers. No live core/native effects."""
import copy
import unittest
import test_coordination_service as fixture


def endpoint(rid, principal, host):
    return {'id': rid, 'kind': 'agent', 'provider': 'pi-' + rid, 'instance': 'runtime-' + rid,
            'provider_generation': 1, 'incarnation': 'i-' + rid, 'principal': principal, 'host': host,
            'available': True, 'state': 'live', 'data': {'agent': {'v': 0, 'state': 'idle', 'lifecycle': 'live',
                'epoch': 'epoch-' + rid, 'session': {'id': 'session-' + rid}, 'settled': None,
                'caps': {'agent.settled': {'v': 0}, 'agent.send': {'modes': {'start': {}},
                                                              'origin': [{'as': 'attributed_user'}]}}}}}


class LaunchNoticeTests(unittest.TestCase):
    def setUp(self):
        self.ext = fixture.FakeExtension()
        self.ext.resources = {'r1': endpoint('r1', 'p:lead', 'r11'), 'r2': endpoint('r2', 'p:child', 'r10')}
        for rid, principal in (('r10', 'p:child'), ('r11', 'p:lead')):
            self.ext.resources[rid] = {'id': rid, 'kind': 'terminal', 'provider': 'backend', 'instance': 'backend-boot',
                'provider_generation': 1, 'incarnation': 'host-' + rid, 'principal': principal,
                'available': True, 'state': 'live', 'bridge': True}
        self.clients = [dict(actual_author='client:boot:pi', actor='extension:pi', author='ext:pi'),
                        dict(actual_author='client:boot:notices', actor='extension:agent-notices', author='ext:agent-notices'),
                        dict(actual_author='client:boot:child', actor='p:child', author='client:3'),
                        dict(actual_author='client:boot:other', actor='p:other', author='client:4')]
        call = self.ext.vqro.call
        def rpc(method, args=None):
            if method == 'client.list': return {'clients': copy.deepcopy(self.clients)}
            return call(method, args)
        self.ext.vqro.call = rpc
        self.service = fixture.CoordinationService(self.ext)
        self.serial = 0
    def command(self, name, args, principal='p:lead', author='client:boot:pi'):
        # Match real core forwarding: a managed launch actor remains extension:pi;
        # principal/initiator represent the original command. notice_forwarding.rs
        # also drives this path with the actual Rust Attribution implementation.
        actor = 'extension:pi' if name == 'notice.launch' and author == 'client:boot:pi' else principal
        return self.service.handle('command.invoke', {'name': 'coordination.' + name, 'args': args,
            'principal': principal, 'actor': actor, 'initiator': principal, 'author': author, 'caller': author})
    def fresh(self, **extra):
        self.serial += 1
        window = self.command('inbox.window', {})['epoch']
        return dict(op=window + ':' + str(self.serial), **extra)
    def launch(self, **overrides):
        args = self.fresh(child='r2', spawn='r10', effect='e:spawn')
        args.update(overrides)
        return self.command('notice.launch', args)
    def arm(self, receipt):
        return self.command('notice.arm', self.fresh(receipt=receipt), 'extension:agent-notices', 'client:boot:notices')
    def settled(self, receipt, arm, seq, **extra):
        args = self.fresh(receipt=receipt, arm=arm, seq=seq, **extra)
        args['submission'] = args['op']
        return self.command('notice.settled', args, 'extension:agent-notices', 'client:boot:notices')
    def native(self, seq):
        native = self.ext.resources['r2']['data']['agent']
        native['settled'] = {'seq': seq, 'run': 'run' + str(seq), 'session': native['session']['id'],
                             'reason': 'end_turn', 'state': 'idle', 'native': 'agent_settled'}
    def test_child_and_third_party_cannot_create_or_edit_launch_receipt(self):
        for principal, author in (('p:child', 'client:boot:child'), ('p:other', 'client:boot:other')):
            with self.assertRaises(fixture.PolicyError):
                self.command('notice.launch', self.fresh(child='r2', spawn='r10', effect='e:spawn'), principal, author)
        receipt = self.launch()['receipt']
        original = copy.deepcopy(self.service.engine.launch_notices.get(receipt))
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.launch', self.fresh(child='r2', spawn='r10', effect='e:other'),
                         'p:child', 'client:boot:child')
        with self.assertRaises(fixture.PolicyError): self.launch(effect='e:replacement')
        self.assertEqual(self.service.engine.launch_notices.get(receipt), original)
    def test_spawn_host_binding_and_authenticated_initiator_not_argument(self):
        with self.assertRaises(fixture.PolicyError): self.launch(spawn='r11')
        with self.assertRaises(fixture.PolicyError): self.launch(launcher='r99')
        receipt = self.launch()['receipt']
        row = self.service.engine.launch_notices.get(receipt)
        self.assertEqual(row['launcher']['agent']['id'], 'r1')
        self.assertEqual(row['initiator'], 'p:lead')
        self.assertEqual(row['writer'], 'client:boot:pi')
        self.assertEqual(row['child']['host']['id'], 'r10')
        self.assertFalse(any(method == 'workspace.apply' for method, _ in self.ext.vqro.calls))
    def test_typed_settlement_uses_no_grant_and_cannot_carry_arbitrary_content(self):
        receipt = self.launch()['receipt']; arm = self.arm(receipt)['arm']; self.native(1)
        with self.assertRaises(fixture.PolicyError): self.settled(receipt, arm, 1, content=[{'type': 'text', 'text': 'not allowed'}])
        sent = self.settled(receipt, arm, 1)
        row = self.service.engine.get(sent['delivery'])
        self.assertEqual(row['from']['principal'], 'extension:agent-notices')
        self.assertEqual(row['to']['agent'], 'r1')
        self.assertIn('r2 settled', row['content'][0]['text'])
        self.assertIn('work completion not asserted', row['content'][0]['text'])
        self.assertFalse(any(k.startswith('doc/agents/grants/') for k in self.ext.entries))
        with self.assertRaises(fixture.PolicyError): self.settled(receipt, arm, 1)
        self.assertEqual(len(self.service.engine.records()), 1)
    def test_dispatch_rechecks_relation_without_a_grant_and_rearm_revokes_old_held_notice(self):
        receipt = self.launch()['receipt']; arm = self.arm(receipt)['arm']; self.native(1)
        sent = self.settled(receipt, arm, 1)
        preview = self.service.engine.scope_preview('workspace')
        self.command('scope', self.fresh(action='resume', scope='workspace', expect=preview['expect']), 'p:owner')
        self.service.engine.dispatch_one('r1')
        effects = [args for method, args in self.ext.vqro.calls if method == 'resource.invoke']
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0]['resource'], 'r1')
        self.assertEqual(self.service.engine.get(sent['delivery'])['result']['native']['stage'], 'admitted')
        # A different fixture keeps its original notice held until a new arm rotates the fence.
        self.setUp(); receipt = self.launch()['receipt']; arm = self.arm(receipt)['arm']; self.native(1)
        self.settled(receipt, arm, 1); self.arm(receipt)
        preview = self.service.engine.scope_preview('workspace')
        self.command('scope', self.fresh(action='resume', scope='workspace', expect=preview['expect']), 'p:owner')
        self.service.engine.dispatch_one('r1')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))
    def test_edited_notice_cannot_turn_relation_permission_into_arbitrary_input(self):
        receipt = self.launch()['receipt']; arm = self.arm(receipt)['arm']; self.native(1)
        sent = self.settled(receipt, arm, 1)
        record = self.service.engine.get(sent['delivery'])
        with self.assertRaises(fixture.PolicyError):
            self.command('inbox.edit', self.fresh(delivery=sent['delivery'], expect=record['revision'],
                content=[{'type': 'text', 'text': 'arbitrary task'}]), 'p:owner', 'client:boot:owner')
    def test_session_epoch_changes_need_new_baseline_and_new_incarnation_new_receipt(self):
        receipt = self.launch()['receipt']; old = self.arm(receipt)['arm']; self.native(1)
        native = self.ext.resources['r2']['data']['agent']; native['epoch'] = 'new'; native['session']['id'] = 'new-session'
        self.native(1)
        with self.assertRaises(fixture.PolicyError): self.settled(receipt, old, 1)
        current = self.arm(receipt)['arm']
        with self.assertRaises(fixture.PolicyError): self.settled(receipt, current, 1)
        self.native(2); self.settled(receipt, current, 2)
        self.ext.resources['r2']['incarnation'] = 'replacement'
        with self.assertRaises(fixture.PolicyError): self.arm(receipt)
        new_receipt = self.launch()['receipt']
        self.assertNotEqual(new_receipt, receipt)
    def test_ordinary_restore_document_is_never_notice_authority(self):
        self.ext.entries['doc/agent-restore/views/child'] = {'version': 1, 'value': {
            'resource': 'r2', 'notice_parent': {'agent': 'r1'}}}
        with self.assertRaises(fixture.PolicyError): self.arm('unregistered')
        self.assertEqual(self.service.engine.launch_notices.listing({'children': ['r2']})['receipts'], [])
    def test_owner_launch_is_workspace_visible_ui_notice_once_not_private_inbox(self):
        receipt = self.command('notice.launch', self.fresh(child='r2', spawn='r10', effect='e:spawn'), 'p:owner')['receipt']
        self.assertEqual(self.service.engine.launch_notices.get(receipt)['launcher']['kind'], 'owner')
        arm = self.arm(receipt)['arm']; self.native(1)
        self.settled(receipt, arm, 1)
        notifications = [args for method, args in self.ext.vqro.calls if method == 'ui.notify']
        self.assertEqual(len(notifications), 1)
        self.assertIn('every open window', notifications[0]['text'])
        self.assertFalse(self.service.engine.records())
        with self.assertRaises(fixture.PolicyError): self.settled(receipt, arm, 1)
        self.assertEqual(len([1 for method, _ in self.ext.vqro.calls if method == 'ui.notify']), 1)
    def test_native_busy_is_one_attempt_only_after_later_idle_events(self):
        receipt = self.launch()['receipt']; arm = self.arm(receipt)['arm']; self.native(1)
        sent = self.settled(receipt, arm, 1)
        call = self.ext.vqro.call
        attempts = []
        def busy(method, args=None):
            if method == 'resource.invoke':
                attempts.append(copy.deepcopy(args)); return {'outcome': 'rejected', 'error': {'kind': 'busy'}}
            return call(method, args)
        self.ext.vqro.call = busy
        preview = self.service.engine.scope_preview('workspace')
        self.command('scope', self.fresh(action='resume', scope='workspace', expect=preview['expect']), 'p:owner')
        self.service.engine.dispatch_one('r1')
        for n in range(3):
            self.ext.resources['r1']['data']['agent'].update(state='idle', completion={'id': 'later' + str(n)})
            self.service.engine.dispatch_one('r1')
        self.assertEqual(len(attempts), 1)
        row = self.service.engine.get(sent['delivery'])
        self.assertEqual(row['state'], 'rejected')
        self.assertIn('parent busy', row['result']['notice'])
    def test_observed_busy_or_pending_parent_is_skipped_not_queued(self):
        receipt = self.launch()['receipt']; arm = self.arm(receipt)['arm']; self.native(1)
        self.ext.resources['r1']['data']['agent']['state'] = 'running'
        result = self.settled(receipt, arm, 1)
        self.assertEqual(result['state'], 'skipped')
        self.assertEqual(result['reason'], 'notice skipped: parent busy')
        self.assertFalse(self.service.engine.records())
    def test_departure_removes_receipt_and_arm_and_fences_stale_registration(self):
        receipt = self.launch()['receipt']; self.arm(receipt)
        self.ext.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        self.service.engine.lifecycle_sweep()
        rows = self.service.engine.store.view()
        self.assertNotIn('launch-receipts/' + receipt, rows)
        self.assertNotIn('launch-notice-arms/' + receipt, rows)
        # Another endpoint reusing the principal cannot retarget the existing child incarnation.
        self.ext.resources['r1']['data']['agent']['lifecycle'] = 'live'
        with self.assertRaises(fixture.PolicyError): self.launch(effect='e:stale-result')
    def test_child_incarnation_cleanup_frees_capacity_for_a_real_new_incarnation(self):
        receipt = self.launch()['receipt']; self.arm(receipt)
        self.ext.resources['r2']['incarnation'] = 'new-incarnation'
        self.service.engine.lifecycle_sweep()
        self.assertNotIn('launch-receipts/' + receipt, self.service.engine.store.view())
        fresh = self.launch(effect='e:fresh-result')['receipt']
        self.assertNotEqual(receipt, fresh)
    def test_receipt_and_arm_caps_apply_per_launcher_and_in_total(self):
        from unittest.mock import patch
        self.launch()
        self.ext.resources['r4'] = endpoint('r4', 'p:four', 'r12')
        self.ext.resources['r12'] = dict(self.ext.resources['r10'], id='r12', incarnation='host-r12', principal='p:four')
        with patch('coordination_launch_notices.MAX_PER_LAUNCHER', 1, create=True):
            with self.assertRaises(fixture.PolicyError): self.launch(child='r4', spawn='r12')
        second = self.launch(child='r4', spawn='r12')['receipt']
        first = self.service.engine.launch_notices.listing({'children': ['r2']})['receipts'][0]['receipt']
        self.arm(first)
        with patch('coordination_launch_notices.MAX_NOTICE_ARMS', 1, create=True):
            with self.assertRaises(fixture.PolicyError): self.arm(second)
    def test_total_cap_and_confirmed_departure_reclaim_compact_fences(self):
        from unittest.mock import patch
        receipt = self.launch()['receipt']; self.arm(receipt)
        self.ext.resources['r4'] = endpoint('r4', 'p:four', 'r12')
        self.ext.resources['r12'] = dict(self.ext.resources['r10'], id='r12', incarnation='host-r12', principal='p:four')
        with patch('coordination_launch_notices.MAX_RECEIPTS', 1):
            with self.assertRaises(fixture.PolicyError): self.launch(child='r4', spawn='r12')
        self.ext.resources.pop('r1')
        self.service.on_event('resource.removed', {'id': 'r1', 'reason': {'reason': 'closed'}})
        self.service.engine.lifecycle_sweep()
        self.assertNotIn('launch-receipts/' + receipt, self.service.engine.store.view())
        self.assertIn('launch-retired/' + receipt, self.service.engine.store.view())
        self.ext.resources.pop('r2')
        self.service.on_event('resource.removed', {'id': 'r2', 'reason': {'reason': 'closed'}})
        self.service.engine.lifecycle_sweep()
        self.assertNotIn('launch-retired/' + receipt, self.service.engine.store.view())
    def test_departure_uses_the_same_lock_as_sweep_and_registration(self):
        from unittest.mock import patch
        notices = self.service.engine.launch_notices
        held = []
        class Lock:
            def __enter__(self): held.append(True)
            def __exit__(self, *_): held.pop()
        class Tracked(set):
            def __contains__(self, rid):
                self_test.assertTrue(held, 'departure reads shared tracking only under engine lock')
                return super().__contains__(rid)
        self_test = self
        notices.tracked = Tracked(['r2'])
        with patch.object(self.service.engine, 'lock', Lock()):
            notices.departure('r2', 'closed')
            notices.departure('untracked', 'closed')
        self.assertEqual(notices.removed, {'r2': True})
    def test_restart_departure_before_first_sweep_reclaims_persisted_receipt(self):
        for rid in ('r1', 'r11', 'r2', 'r10'):
            with self.subTest(rid=rid):
                self.setUp()
                receipt = self.launch()['receipt']; self.arm(receipt)
                restarted = fixture.CoordinationService(self.ext)
                self.ext.resources.pop(rid)
                restarted.on_event('resource.removed', {'id': rid, 'reason': {'reason': 'closed'}})
                restarted.engine.lifecycle_sweep()
                rows = restarted.engine.store.view()
                self.assertNotIn('launch-receipts/' + receipt, rows)
                self.assertNotIn('launch-notice-arms/' + receipt, rows)
                self.assertEqual('launch-retired/' + receipt in rows, rid in ('r1', 'r11'))
    def test_departure_during_bootstrap_is_not_lost_before_engine_publication(self):
        receipt = self.launch()['receipt']; self.arm(receipt)
        restarted = fixture.CoordinationService(self.ext, defer_bootstrap=True)
        self.ext.resources.pop('r2'); self.ext.resources.pop('r10')
        for rid in ('r2', 'r10'):
            restarted.on_event('resource.removed', {'id': rid, 'reason': {'reason': 'closed'}})
        restarted._bootstrap()
        self.assertIsNotNone(restarted.engine)
        restarted.engine.lifecycle_sweep()
        rows = restarted.engine.store.view()
        self.assertNotIn('launch-receipts/' + receipt, rows)
        self.assertNotIn('launch-notice-arms/' + receipt, rows)
        self.assertNotIn('launch-retired/' + receipt, rows)
    def test_bootstrap_removal_overflow_degrades_only_notice_cleanup_not_coordination(self):
        receipt = self.launch()['receipt']; self.arm(receipt)
        restarted = fixture.CoordinationService(self.ext, defer_bootstrap=True)
        for number in range(512):
            restarted.on_event('resource.removed', {'id': 'gone-' + str(number), 'reason': {'reason': 'closed'}})
        provider = self.ext.resources.pop('r2')['provider']
        restarted.on_event('resource.removed', {'id': 'r2', 'reason': {'reason': 'closed'}})
        self.assertEqual(len(restarted._notice_boot_removed), 512)
        restarted._bootstrap()
        self.assertIsNotNone(restarted.engine)
        self.assertIsNone(restarted.unavailable)
        status = restarted.handle('command.invoke', {'name': 'coordination.status', 'args': {}})
        self.assertEqual(status['state'], 'ready')
        warning = ('notice clean-up incomplete after restart: too many removals before load; '
                   'stale receipts are cleared when their providers resync')
        self.assertEqual(status['notice_cleanup'], {'state': 'degraded', 'reason': warning})
        self.assertEqual(sum(warning in str(row) for row in self.ext.logs), 1)
        restarted.engine.lifecycle_sweep()
        self.assertIn('launch-receipts/' + receipt, restarted.engine.store.view())
        self.ext.providers[provider] = {'connected': True, 'synced': True}
        restarted.engine.lifecycle_sweep()
        self.assertNotIn('launch-receipts/' + receipt, restarted.engine.store.view())
        self.assertNotIn('launch-notice-arms/' + receipt, restarted.engine.store.view())
        self.assertEqual(sum(warning in str(row) for row in self.ext.logs), 1)
        self.assertTrue(restarted.handle('command.invoke', {'name': 'coordination.inbox.window', 'args': {}})['epoch'])
    def test_degraded_inventory_cannot_turn_absence_into_retirement(self):
        receipt = self.launch()['receipt']; self.arm(receipt)
        provider = self.ext.resources.pop('r2')['provider']
        self.ext.providers[provider] = {'connected': True, 'synced': True}
        restarted = fixture.CoordinationService(self.ext)
        self.ext.degraded = 'resync required'
        restarted.engine.lifecycle_sweep()
        self.assertIn('launch-receipts/' + receipt, restarted.engine.store.view())
        self.ext.degraded = None
        restarted.engine.lifecycle_sweep()
        self.assertNotIn('launch-receipts/' + receipt, restarted.engine.store.view())
    def test_missing_resource_is_retired_only_after_owning_provider_complete_inventory(self):
        for rid in ('r1', 'r11', 'r2', 'r10'):
            with self.subTest(rid=rid):
                self.setUp()
                receipt = self.launch()['receipt']; self.arm(receipt)
                provider = self.ext.resources[rid]['provider']
                self.ext.resources.pop(rid)
                self.ext.providers[provider] = {'connected': False, 'synced': False}
                restarted = fixture.CoordinationService(self.ext)
                restarted.engine.lifecycle_sweep()
                self.assertIn('launch-receipts/' + receipt, restarted.engine.store.view())
                self.ext.providers['unrelated-provider'] = {'connected': True, 'synced': True}
                self.ext.providers[provider] = {'connected': True, 'synced': False}
                restarted.engine.lifecycle_sweep()
                self.assertIn('launch-receipts/' + receipt, restarted.engine.store.view())
                self.ext.providers[provider] = {'connected': True, 'synced': True}
                restarted.engine.lifecycle_sweep()
                rows = restarted.engine.store.view()
                self.assertNotIn('launch-receipts/' + receipt, rows)
                self.assertNotIn('launch-notice-arms/' + receipt, rows)
                self.assertEqual('launch-retired/' + receipt in rows, rid in ('r1', 'r11'))
    def test_restart_inventory_absence_is_unknown_not_departure(self):
        from coordination_engine import Coordinator
        receipt = self.launch()['receipt']
        resources = self.ext.resources
        restarted = Coordinator(self.service.engine.store, config=lambda: self.ext.entries,
                                resources=lambda: {}, core_epoch='new-core')
        restarted.launch_notices.sweep()
        self.assertIn('launch-receipts/' + receipt, restarted.store.view())
        self.assertTrue(resources)  # the prior inventory was not destroyed to infer an end
    def test_off_revokes_held_delivery_and_no_native_attempt_is_made(self):
        receipt = self.launch()['receipt']; arm = self.arm(receipt)['arm']; self.native(1)
        self.settled(receipt, arm, 1)
        self.command('notice.arm', self.fresh(receipt=receipt, off=True), 'extension:agent-notices', 'client:boot:notices')
        preview = self.service.engine.scope_preview('workspace')
        self.command('scope', self.fresh(action='resume', scope='workspace', expect=preview['expect']), 'p:owner')
        self.service.engine.dispatch_one('r1')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))
    def test_protected_child_principal_can_identify_the_next_launcher_without_guessing(self):
        # Pi's endpoint may carry the launch principal only on its owned bridge host.
        self.ext.resources['r2']['principal'] = None
        first = self.launch()['receipt']
        self.ext.resources['r3'] = endpoint('r3', 'p:grandchild', 'r12')
        self.ext.resources['r12'] = dict(self.ext.resources['r10'], id='r12', incarnation='host-r12', principal='p:grandchild')
        second = self.command('notice.launch', self.fresh(child='r3', spawn='r12', effect='e:next'), 'p:child')['receipt']
        row = self.service.engine.launch_notices.get(second)
        self.assertEqual(row['launcher']['agent']['id'], 'r2')
        self.assertEqual(self.service.engine.launch_notices.get(first)['child']['principal'], 'p:child')


if __name__ == '__main__': unittest.main()
