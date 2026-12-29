"""Relay122c policy B: protected direct-launch relation, AS6 attribution, one admission."""
import copy
import unittest
from test_coordination_engine import open_gates
import test_coordination_restart_continuity as existing
import test_coordination_service as fixture


class LauncherRestartAuthority(existing.RestartContinuityTests):
    def prepared(self):
        return self.command('notice.restart.prepare',
            self.fresh(source='r2', attempt='launcher-attempt', launcher='pi'))

    def held(self):
        prepared = self.prepared()
        return self.command('notice.restart.reserve', self.fresh(intent=prepared['intent']), 'extension:pi')['reservation']

    def test_direct_launcher_can_prepare_without_a_notice_arm(self):
        receipt = self.launch()['receipt']
        self.assertFalse(any(key.startswith('launch-notice-arms/') for key in self.service.engine.store.view()))
        prepared = self.prepared()
        record = self.command('notice.restart.get', {'intent': prepared['intent']}, 'extension:pi')
        self.assertEqual(record['v'], 2)
        self.assertEqual(record['authority']['kind'], 'launching_principal')
        self.assertEqual(record['authority']['receipt'], receipt)
        self.assertEqual(record['authority']['principal'], 'p:lead')
        self.assertEqual(record['authority']['native_pin_origin'], 'restart_prepare')
        self.assertEqual(record['authority']['parent_pin']['session'], 'session-r1')
        self.assertEqual(record['pin']['session'], 'session-r2')

    def requested_launch(self):
        parent = self.command('notice.parent', {})
        return self.launch(requested_finish={key: copy.deepcopy(parent[key]) for key in ('parent', 'pin')})

    def test_launcher_restart_hold_revokes_typed_finish_without_revoking_direct_launch_relation(self):
        receipt = self.requested_launch()['receipt']
        notices = self.service.engine.launch_notices
        self.assertEqual(notices.pair_status(notices.effective(receipt))['state'], 'eligible')
        self.assertEqual(self.command('notice.restart.check', {'source': 'r2'})['receipt'], receipt)
        reservation = self.held()
        self.assertEqual(notices.pair_status(notices.effective(receipt))['reason'], 'restart_continuity')
        self.assertNotIn(receipt, notices.requested_pairs)
        self.command('notice.restart.cancel', self.fresh(reservation=reservation), 'extension:pi')
        self.assertEqual(notices.pair_status(notices.effective(receipt))['reason'], 'volatile_permission_absent')
        self.assertEqual(self.command('notice.restart.check', {'source': 'r2'})['kind'], 'launching_principal')
        self.assertFalse(open_gates(self.service.engine), 'restart authority never opens the general inbox gate')

    def test_policy_b_survives_parent_departure_without_reconstructing_typed_finish_permission(self):
        receipt = self.requested_launch()['receipt']
        notices = self.service.engine.launch_notices
        reservation = self.held()
        self.assertEqual(notices.pair_status(notices.effective(receipt))['state'], 'blocked')
        self.command('notice.restart.stop_admitted', self.fresh(reservation=reservation), 'extension:pi')
        self.ext.resources['r1']['state'] = 'finished'
        self.ext.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        self.service.engine.lifecycle_sweep()
        self.replace('r2', 'r4', 'r14', admitted=False)
        self.witness(reservation, 'r14')
        self.assertEqual(self.attest(reservation, 'r4')['state'], 'active')
        self.assertNotIn(receipt, notices.requested_pairs)
        self.assertEqual(notices.pair_status(notices.effective(receipt))['reason'], 'volatile_permission_absent')
        self.assertFalse(open_gates(self.service.engine))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))

    def test_owner_notice_repair_preserves_original_launcher_not_typed_consent(self):
        from test_coordination_notice_repair import ProtectedNoticeRepair
        repaired = ProtectedNoticeRepair()
        repaired.setUp()
        repaired.base.ext.providers.update(copy.deepcopy(self.ext.providers))
        receipt = repaired.repair(repaired.origin(), 'p:owner')['receipt']
        checked = repaired.base.command('notice.restart.check', {'source': 'r2'})
        self.assertEqual(checked['kind'], 'launching_principal')
        self.assertEqual(checked['principal'], 'p:lead')
        self.assertEqual(checked['receipt'], receipt)
        with self.assertRaises(fixture.PolicyError):
            repaired.base.command('notice.restart.check', {'source': 'r2'}, 'p:other')
        self.assertFalse(repaired.engine.launch_notices.requested_pairs)
        self.assertFalse(open_gates(repaired.engine))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in repaired.base.ext.vqro.calls))

    def test_preview_is_read_only_and_not_a_dispatch_grant(self):
        self.launch()
        before = copy.deepcopy(self.service.engine.store.snapshot())
        checked = self.command('notice.restart.check', {'source': 'r2'})
        self.assertEqual(checked['kind'], 'launching_principal')
        self.assertEqual(self.service.engine.store.snapshot(), before)
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.stop_admitted', self.fresh(reservation='invented'), 'extension:pi')

    def test_no_receipt_or_unrelated_principal_is_not_permission(self):
        with self.assertRaises(fixture.PolicyError):
            self.prepared()
        self.launch()
        for principal in ('p:child', 'p:other', 'extension:pi'):
            with self.subTest(principal=principal), self.assertRaises(fixture.PolicyError):
                self.command('notice.restart.prepare',
                    self.fresh(source='r2', attempt='unrelated', launcher='pi'), principal)

    def test_parent_pin_change_before_reservation_refuses(self):
        self.launch()
        prepared = self.prepared()
        self.ext.resources['r1']['data']['agent']['epoch'] = 'changed-parent'
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.reserve', self.fresh(intent=prepared['intent']), 'extension:pi')

    def test_parent_change_immediately_before_admission_refuses(self):
        self.launch()
        reservation = self.held()
        self.ext.resources['r1']['incarnation'] = 'replacement-parent'
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.stop_admitted', self.fresh(reservation=reservation), 'extension:pi')

    def test_policy_b_parent_departure_after_admission_does_not_revoke_child_attempt(self):
        self.launch()
        reservation = self.held()
        admitted = self.command('notice.restart.stop_admitted', self.fresh(reservation=reservation), 'extension:pi')
        self.assertEqual(admitted['state'], 'stopping')
        self.ext.resources['r1']['state'] = 'finished'
        self.ext.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        self.service.engine.lifecycle_sweep()
        self.replace('r2', 'r4', 'r14', admitted=False)
        self.witness(reservation, 'r14')
        self.assertEqual(self.attest(reservation, 'r4')['state'], 'active')
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.stop_admitted', self.fresh(reservation=reservation), 'extension:pi')

    def test_new_current_native_session_before_prepare_is_not_historical_launch_evidence(self):
        self.launch()
        self.ext.resources['r1']['data']['agent']['session']['id'] = 'current-not-launch-session'
        prepared = self.prepared()
        record = self.command('notice.restart.get', {'intent': prepared['intent']}, 'extension:pi')
        self.assertEqual(record['authority']['parent_pin']['session'], 'current-not-launch-session')
        self.assertEqual(record['authority']['relationship_evidence'], 'launch_descriptor')

    def test_empty_incarnation_fails_closed_even_if_original_receipt_permitted_it(self):
        self.ext.resources['r1']['incarnation'] = ''
        self.launch()
        with self.assertRaises(fixture.PolicyError):
            self.prepared()

    def test_original_old_core_receipt_is_not_backfilled_from_current_inventory(self):
        receipt = self.launch()['receipt']
        engine = self.service.engine
        row = engine.store.get('launch-receipts/' + receipt)
        # Fixture corruption only: production receipt writers are immutable/protected.
        value = copy.deepcopy(row['value'])
        value['core_epoch'] = 'prior-core'
        from coordination_engine import Working
        work = Working(engine)
        work.put('launch-receipts/' + receipt, value)
        work.commit(control=True)
        with self.assertRaises(fixture.PolicyError):
            self.prepared()

    def test_parent_hold_before_admission_refuses(self):
        self.launch()
        child = self.held()
        self.reserve('r1')
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.stop_admitted', self.fresh(reservation=child), 'extension:pi')

    def test_policy_b_parent_hold_or_restarted_lineage_after_admission_is_accepted(self):
        for change in ('hold', 'restart'):
            with self.subTest(change=change):
                self.setUp()
                self.launch()
                child = self.held()
                self.command('notice.restart.stop_admitted', self.fresh(reservation=child), 'extension:pi')
                parent = self.reserve('r1')
                if change == 'restart':
                    self.replace('r1', 'r3', 'r13')
                    self.witness(parent, 'r13')
                    self.attest(parent, 'r3')
                self.replace('r2', 'r4', 'r14', admitted=False)
                self.witness(child, 'r14')
                self.assertEqual(self.attest(child, 'r4')['state'], 'active')

    def test_new_request_follows_protected_parent_or_child_successor_pins(self):
        for role in ('parent', 'child'):
            with self.subTest(role=role):
                self.setUp()
                self.launch()
                old, new, host = ('r1', 'r3', 'r13') if role == 'parent' else ('r2', 'r4', 'r14')
                reservation = self.reserve(old)
                self.replace(old, new, host)
                self.witness(reservation, host)
                self.attest(reservation, new)
                target = 'r2' if role == 'parent' else 'r4'
                checked = self.command('notice.restart.check', {'source': target})
                self.assertEqual(checked['kind'], 'launching_principal')
                # A current sample cannot overwrite the protected terminal after_pin.
                self.ext.resources[new]['data']['agent']['epoch'] = 'not-the-recorded-successor'
                with self.assertRaises(fixture.PolicyError):
                    self.command('notice.restart.check', {'source': target})

    def test_missed_observation_before_admission_invalidates_unadmitted_scope(self):
        self.launch()
        child = self.held()
        self.service.on_event('missed', {'reason': 'test gap; inventory now recovered'})
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.stop_admitted', self.fresh(reservation=child), 'extension:pi')

    def test_same_principal_on_two_observed_endpoints_is_ambiguous(self):
        self.launch()
        from test_coordination_launch_notices import endpoint
        self.ext.resources['r9'] = endpoint('r9', 'p:lead', 'r11')
        with self.assertRaises(fixture.PolicyError):
            self.prepared()

    def test_existing_host_principal_binding_remains_valid_without_endpoint_duplicate(self):
        self.launch()
        self.ext.resources['r1'].pop('principal')
        self.assertEqual(self.prepared()['state'], 'prepared')

    def test_contradictory_observed_launcher_association_does_not_disappear_from_uniqueness_check(self):
        self.launch()
        from test_coordination_launch_notices import endpoint
        self.ext.resources['r9'] = endpoint('r9', 'p:lead', 'r11')
        self.ext.resources['r9']['data']['agent']['principal'] = 'p:other'
        with self.assertRaises(fixture.PolicyError):
            self.prepared()

    def test_unknown_v2_authority_policy_never_defaults_to_owner_or_launcher_permission(self):
        self.launch()
        prepared = self.prepared()
        from coordination_engine import Working
        work = Working(self.service.engine)
        key = 'restart-intents/' + prepared['intent']
        value = copy.deepcopy(work.get(key))
        value['authority_policy'] = 'future-unknown'
        work.put(key, value)
        work.commit(control=True)
        with self.assertRaises(fixture.PolicyError):
            self.command('notice.restart.reserve', self.fresh(intent=prepared['intent']), 'extension:pi')

    def test_as6_second_configured_client_is_not_process_authentication(self):
        self.launch()
        self.clients.append({'actual_author': 'client:boot:lead-copy', 'actor': 'p:lead', 'author': 'client:copy'})
        answer = self.command('notice.restart.prepare',
            self.fresh(source='r2', attempt='configured-principal-copy', launcher='pi'), 'p:lead', 'client:boot:lead-copy')
        self.assertEqual(answer['state'], 'prepared')


if __name__ == '__main__':
    unittest.main()
