"""Changed Pi restart path against actual protected coordination handlers; fake native effects."""
import unittest
from unittest.mock import patch
import test_pi_restart_continuity as pipeline
from vqro_ext import VqroError
from coordination_policy import PolicyError


class PiLauncherRestart(unittest.TestCase):
    command = pipeline.PiContinuityPipelineTests.command
    launch = pipeline.PiContinuityPipelineTests.launch
    prepare = pipeline.PiContinuityPipelineTests.prepare

    def setUp(self):
        pipeline.PiContinuityPipelineTests.setUp(self)
        # This new-launch fixture publishes real-shaped nonempty identities;
        # retain the old fixtures' intentionally empty historical incarnations.
        for rid in ('r1', 'host', 'parent-host'):
            self.ext.resources[rid]['incarnation'] = 'launch-' + rid
        self.coordination.engine.lifecycle_sweep()
        window = self.command('inbox.window', {})['epoch']
        self.receipt = self.command('notice.launch', {'op': window + ':fresh-launch',
            'child': 'r1', 'spawn': 'host', 'effect': 'effect:fresh-launch'}, 'p:lead', 'p:lead')['receipt']
        self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'p:lead')

    def restart(self, **options):
        ticket = self.flow.prepare(dict(resource='r1', view='pane', **options))['ticket']
        with patch('pi_restart.launch', side_effect=self.launch):
            return self.flow.restart({'ticket': ticket, 'older_confirmed': options.get('allow_older') is True})

    def test_launcher_can_restart_exact_saved_child_without_owner_identity(self):
        result = self.restart()
        self.assertTrue(result['resumed'], result)
        self.assertTrue(result['bound'], result)
        stops = [args for method, args in self.ext.calls if method == 'resource.invoke']
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]['resource'], 'r1')
        self.assertEqual(result['agent'], 'r2')
        self.assertEqual(self.ext.caller()['principal'], 'p:lead')

    def test_parent_departure_after_admission_is_accepted_not_a_child_guard(self):
        invoke = self.ext.invoke
        def depart(name, args):
            answer = invoke(name, args)
            if name == 'coordination.notice.restart.stop_admitted':
                self.ext.resources['r3']['state'] = 'finished'
                self.ext.resources['r3']['data']['agent']['lifecycle'] = 'ended'
            return answer
        self.ext.invoke = depart
        result = self.restart()
        self.assertTrue(result['resumed'], result)
        self.assertEqual(sum(method == 'resource.invoke' for method, _ in self.ext.calls), 1)

    def test_parent_departure_before_admission_never_sends_native_stop(self):
        invoke = self.ext.invoke
        def depart(name, args):
            if name == 'coordination.notice.restart.stop_admitted':
                self.ext.resources['r3']['state'] = 'finished'
                self.ext.resources['r3']['data']['agent']['lifecycle'] = 'ended'
            return invoke(name, args)
        self.ext.invoke = depart
        result = self.restart()
        self.assertFalse(result.get('resumed'), result)
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_launcher_cannot_select_account_or_claim_human_idle(self):
        with self.assertRaises(VqroError):
            self.flow.prepare({'resource': 'r1', 'view': 'pane', 'target_account': 'other'})
        ticket = self.prepare()['ticket']
        with self.assertRaises(VqroError):
            self.flow.confirm_idle({'ticket': ticket})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_external_positive_idle_launcher_path_accepts_parent_departure_after_admission(self):
        self.native['commands'] = [{'name': 'get_state'}]
        self.native['caps']['agent.stop'] = {}
        invoke = self.ext.invoke
        def depart(name, args):
            answer = invoke(name, args)
            if name == 'coordination.notice.restart.stop_admitted':
                self.ext.resources['r3']['state'] = 'finished'
                self.ext.resources['r3']['data']['agent']['lifecycle'] = 'ended'
            return answer
        self.ext.invoke = depart
        result = self.restart(allow_older=True)
        self.assertTrue(result['resumed'], result)
        stops = [args for method, args in self.ext.calls if method == 'resource.invoke' and args['op'] == 'agent.stop']
        self.assertEqual(len(stops), 1)

    def test_legacy_publication_launcher_path_keeps_child_guard_after_parent_departure(self):
        import copy
        from agent_restart import AgentRestarts
        self.native['commands'] = []
        self.native['caps']['agent.stop'] = {'covers': ['foreground', 'queued']}
        self.native['caps']['agent.settled'] = {'v': 0}
        self.native['settled'] = {'seq': 1, 'run': 'baseline', 'session': self.native['session']['id'],
                                  'reason': 'end_turn', 'state': 'idle', 'native': 'agent_settled'}
        self.ext.providers['pi-native']['generation'] = 1
        agents = AgentRestarts(self.ext, asynchronous=False)
        invoke = self.ext.invoke
        def routed(name, args):
            if name == 'agents.restart.admission':
                before = self.ext.caller_record
                self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'extension:pi')
                try:
                    return agents.admission(args)
                finally:
                    self.ext.caller_record = before
            answer = invoke(name, args)
            if name == 'coordination.notice.restart.stop_admitted':
                parent = self.ext.resources['r3']
                parent['state'] = 'finished'
                parent['data']['agent']['lifecycle'] = 'ended'
                agents.event('resource', copy.deepcopy(parent))
            return answer
        self.ext.invoke = routed
        ticket = self.flow.prepare({'resource': 'r1', 'view': 'pane', 'allow_legacy': True})['ticket']
        self.flow.continuity.authorize({'ticket': ticket})
        self.flow.arm({'ticket': ticket})
        self.native['settled'] = dict(self.native['settled'], seq=2, run='next-live-settlement')
        agents.event('resource', copy.deepcopy(self.source))
        self.assertEqual(self.flow.inspect({'ticket': ticket})['state'], 'ready')
        with patch('pi_restart.launch', side_effect=self.launch):
            result = self.flow.restart({'ticket': ticket})
        self.assertTrue(result['resumed'], result)
        self.assertEqual(result['stop_actor'], 'extension:agents')
        self.assertEqual(sum(method == 'resource.invoke' and args['op'] == 'agent.stop'
                             for method, args in self.ext.calls), 1)

    def test_waiting_worker_continues_only_live_requesters_previously_authorized_attempt(self):
        ticket = self.prepare()['ticket']
        self.flow.continuity.authorize({'ticket': ticket})
        self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'extension:agents')
        with patch('pi_restart.launch', side_effect=self.launch):
            result = self.flow.restart({'ticket': ticket})
        self.assertTrue(result['resumed'], result)
        self.assertEqual(sum(method == 'fake.launch' for method, _ in self.ext.calls), 1)

    def test_waiting_worker_cannot_create_missing_launcher_authorization(self):
        ticket = self.prepare()['ticket']
        self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'extension:agents')
        with self.assertRaises((VqroError, PolicyError)):
            self.flow.restart({'ticket': ticket})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_delayed_launcher_finish_does_not_spawn_again(self):
        self.delayed = True
        first = self.restart()
        self.assertIn('finish_host', first)
        final = self.flow.finish({'host': first['finish_host']})
        self.assertTrue(final['bound'], final)
        self.assertEqual(sum(method == 'fake.launch' for method, _ in self.ext.calls), 1)

    def test_fresh_launcher_read_only_recovery_survives_parent_departure_without_replay(self):
        self.delayed = True
        first = self.restart()
        self.assertIn('finish_reservation', first)
        self.ext.resources['r3']['state'] = 'finished'
        self.ext.resources['r3']['data']['agent']['lifecycle'] = 'ended'
        self.coordination.engine.lifecycle_sweep()
        from pi_restart import PiRestarts
        recovered = PiRestarts(self.pi).continuity.recover({'reservation': first['finish_reservation']})
        self.assertTrue(recovered['bound'], recovered)
        self.assertEqual(sum(method == 'fake.launch' for method, _ in self.ext.calls), 1)

    def test_unrelated_requester_cannot_consume_copied_ticket(self):
        ticket = self.prepare()['ticket']
        self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'p:unrelated')
        with self.assertRaises(VqroError):
            self.flow.restart({'ticket': ticket})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))


if __name__ == '__main__':
    unittest.main()
