"""Real Pi/admission/protected coordinator composition; only fake native effects."""
import copy
import unittest
from agent_restart import AgentRestarts
from pi_restart import PiRestarts
from vqro_ext import VqroError
import test_pi_restart_continuity as fixture


class LegacyNoticeComposition(unittest.TestCase):
    setUp = fixture.PiContinuityPipelineTests.setUp
    command = fixture.PiContinuityPipelineTests.command
    prepare = fixture.PiContinuityPipelineTests.prepare
    launch = fixture.PiContinuityPipelineTests.launch
    execute = fixture.PiContinuityPipelineTests.execute

    def legacy(self):
        self.native['commands'] = []
        self.native['caps'].update({'agent.stop': {}, 'agent.settled': {'v': 0}})
        self.source['provider_generation'] = 1
        self.ext.providers['pi-native']['generation'] = 1
        self.agents = AgentRestarts(self.ext, asynchronous=False)
        invoke = self.ext.invoke
        self.order = []
        def route(name, args):
            self.order.append((name, copy.deepcopy(args)))
            if name == 'agents.restart.admission':
                before = self.ext.caller_record
                self.ext.caller_record = dict.fromkeys(('principal', 'actor', 'initiator'), 'extension:pi')
                try:
                    return self.agents.admission(args)
                finally:
                    self.ext.caller_record = before
            return invoke(name, args)
        self.ext.invoke = route
        return self.flow.prepare({'resource': 'r1', 'view': 'pane', 'allow_older': True, 'allow_legacy': True})

    def authorize(self, plan, human):
        self.flow.arm({'ticket': plan['ticket']})
        if human:
            self.flow.confirm_idle({'ticket': plan['ticket']})
        else:
            self.native['settled'] = {'seq': 1, 'run': 'run1', 'session': self.native['session']['id'],
                                      'state': 'idle', 'native': 'agent_settled'}
            self.agents.event('resource', copy.deepcopy(self.source))

    def test_both_legacy_routes_activate_exact_original_relation_with_honest_actor(self):
        for human in (False, True):
            with self.subTest(human=human):
                self.setUp()
                plan = self.legacy()
                self.authorize(plan, human)
                self.ext.caller_record = dict.fromkeys(('principal', 'actor', 'initiator'), 'extension:agents')
                result = self.execute(plan['ticket'])
                self.assertEqual(result['state'], 'restarted')
                self.assertEqual(result['notices']['state'], 'active')
                self.assertEqual(result['stop_actor'], 'extension:agents')
                self.assertEqual(self.coordination.engine.launch_notices.get(self.receipt), self.original_receipt)
                self.assertEqual(self.coordination.engine.launch_notices.effective(self.receipt)['child']['id'], 'r2')
                native = [args for name, args in self.ext.calls if name == 'resource.invoke']
                self.assertEqual([args['op'] for args in native], ['agent.stop'])
                journal = next(iter(self.operational.values()))['value']
                self.assertEqual(journal['stop_actor'], 'extension:agents')
                self.assertEqual(journal['authorization']['kind'], 'human_confirmation' if human else 'bridge_publication')

    def test_owner_ticket_refresh_preserves_exact_legacy_authorization_in_journal(self):
        plan = self.legacy()
        self.authorize(plan, False)
        # Refresh after loss of only the local alias reuses the acknowledged
        # intent receipt: never create a replacement intent for this ticket.
        intent = self.flow.tickets[plan['ticket']].pop('continuity_intent')
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted')
        journal = next(iter(self.operational.values()))['value']
        self.assertEqual(journal['authorization']['kind'], 'bridge_publication')
        self.assertEqual(journal['authorization']['settlement']['seq'], 1)
        self.assertEqual(journal['continuity_intent'], intent)
        self.assertEqual(sum(name == 'coordination.notice.restart.prepare' for name, _ in self.order), 1)
        self.assertEqual(journal['stop_actor'], 'extension:agents')
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_direct_arm_records_live_owner_intent_before_arming_any_legacy_watch(self):
        plan = self.legacy()
        self.flow.arm({'ticket': plan['ticket']})
        prepare = next(i for i, (name, _) in enumerate(self.order) if name == 'coordination.notice.restart.prepare')
        arm = next(i for i, (name, args) in enumerate(self.order)
                   if name == 'agents.restart.admission' and args.get('action') == 'arm')
        self.assertLess(prepare, arm)
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_both_routes_carry_nothing_when_watch_revokes_at_physical_stop_write(self):
        for human in (False, True):
            with self.subTest(human=human):
                self.setUp()
                plan = self.legacy()
                self.authorize(plan, human)
                guarded = self.ext.guarded_call
                def revoke(method, params, guard):
                    self.agents.event('missed', {})
                    return guarded(method, params, guard)
                self.ext.guarded_call = revoke
                result = self.execute(plan['ticket'])
                self.assertFalse(result.get('stop_requested'))
                self.assertEqual(result['notices']['state'], 'cancelled')
                self.assertEqual(self.coordination.engine.launch_notices.get(self.receipt), self.original_receipt)
                self.assertFalse(any(key.startswith('launch-lineage/') for key in self.coordination.engine.store.view()))
                self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in self.ext.calls))
                self.assertNotIn('r1', self.agents.blocked)

    def test_recovering_compact_cancelled_audit_cannot_replay_any_effect(self):
        call = self.ext.call
        def refuse(method, args):
            if method == 'resource.invoke':
                raise VqroError('native busy', 'busy', data={'outcome': 'rejected'})
            return call(method, args)
        self.ext.call = refuse
        result = self.execute(self.prepare()['ticket'])
        reservation = result['notices']['reservation']
        self.flow = PiRestarts(self.pi)
        recovered = self.flow.finish({'reservation': reservation})
        self.assertFalse(recovered['stop_requested'])
        self.assertEqual(recovered['resource'], 'r1')
        self.assertEqual(recovered['notices']['state'], 'cancelled')
        self.assertFalse(any(name == 'fake.launch' for name, _ in self.ext.calls))

    def test_unplaced_offer_dispatches_no_placement_during_delayed_finish(self):
        self.ext.entries['layout/main']['value'] = {'tabs': []}
        self.skip_witness = True
        invoke = self.ext.invoke
        attempts = []
        def uncertain(name, args):
            if name == 'tabs.show_unplaced':
                attempts.append(copy.deepcopy(args))
                raise VqroError('placement reply lost', 'indeterminate')
            return invoke(name, args)
        self.ext.invoke = uncertain
        result = self.execute(self.prepare()['ticket'])
        self.assertTrue(result['bound'])
        self.assertEqual(result['pane_placement'], 'offered')
        self.assertEqual(result['running_agent'], 'r2')
        self.flow.finish({'host': result['host']})
        self.assertEqual(len(attempts), 0)
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_fresh_recovery_with_recorded_testing_setting_has_a_visible_notice(self):
        self.record['testing_enabled'] = False
        self.delayed = True
        result = self.execute(self.prepare()['ticket'])
        self.flow = PiRestarts(self.pi)
        recovered = self.flow.finish({'reservation': result['notices']['reservation']})
        self.assertEqual(recovered['state'], 'restarted')
        self.assertTrue(recovered['bound'])
        self.assertIsInstance(recovered['notice'], str)
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_fresh_recovery_offers_unplaced_successor_without_a_placement_effect(self):
        self.ext.entries['layout/main']['value'] = {'tabs': []}
        self.delayed = True
        result = self.execute(self.prepare()['ticket'])
        self.flow = PiRestarts(self.pi)
        recovered = self.flow.finish({'reservation': result['notices']['reservation']})
        self.assertTrue(recovered['bound'])
        self.assertEqual(recovered['pane_placement'], 'offered')
        self.assertEqual(recovered['running_agent'], 'r2')
        self.assertFalse(any(name == 'tabs.show_unplaced' for name, _ in self.ext.calls))
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)


if __name__ == '__main__':
    unittest.main()
