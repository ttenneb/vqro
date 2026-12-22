"""Unknown activity is not idle evidence; an exact live human click is authority."""
import copy
import unittest

import test_pi_restart as base
from agent_restart import AgentRestarts
from vqro_ext import VqroError


class UnknownPi(unittest.TestCase):
    setUp = base.Restart.setUp
    execute = base.Restart.execute

    def launch(self, ext, params, **kwargs):
        previous = self.native
        self.native = dict(copy.deepcopy(previous), queue=[], requests=[])
        try:
            return base.Restart.launch(self, ext, params, **kwargs)
        finally:
            self.native = previous

    def prepared(self):
        self.native.update(state='unknown', queue=None, requests=[])
        self.native['caps']['agent.stop'] = {'covers': ['foreground', 'queued'], 'waits': 'exit'}
        self.source['provider_generation'] = 1
        self.ext.providers['pi-native']['generation'] = 1
        self.agents = AgentRestarts(self.ext, asynchronous=False)
        invoke = self.ext.invoke
        def route(name, args):
            if name == 'agents.restart.admission':
                before = self.ext.caller_record
                self.ext.caller_record = dict.fromkeys(('principal', 'actor', 'initiator'), 'extension:pi')
                try:
                    return self.agents.admission(args)
                finally:
                    self.ext.caller_record = before
            return invoke(name, args)
        self.ext.invoke = route
        return self.flow.prepare({'resource': 'old', 'view': 'pane'})

    def test_unknown_native_path_offers_human_confirmation_without_idle_evidence(self):
        plan = self.prepared()
        self.assertEqual(plan['path'], 'native guarded')
        state = self.flow.inspect({'ticket': plan['ticket']})
        self.assertEqual(state['state'], 'waiting')
        self.assertTrue(state.get('human_available'))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))

    def test_human_confirmation_restarts_unknown_native_source_once(self):
        plan = self.prepared()
        answer = self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertEqual(answer['authorization']['kind'], 'human_confirmation')
        self.assertEqual(self.flow.inspect({'ticket': plan['ticket']})['state'], 'ready')
        self.ext.caller_record = dict.fromkeys(('principal', 'actor', 'initiator'), 'extension:agents')
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted', result)
        self.assertEqual(result['authorization']['kind'], 'human_confirmation')
        self.assertEqual(result['stop_actor'], 'extension:agents')
        stops = [args for name, args in self.ext.calls if name == 'resource.invoke']
        self.assertEqual([row['op'] for row in stops], ['agent.stop'])
        with self.assertRaises(VqroError):
            self.execute(plan['ticket'])

    def test_human_observed_fixed_stop_accepts_exact_signaled_death_and_keeps_session(self):
        plan = self.prepared()
        self.flow.confirm_idle({'ticket': plan['ticket']})
        call = self.ext.call
        def signaled(method, args):
            result = call(method, args)
            if method == 'resource.invoke' and args.get('op') == 'agent.stop':
                self.source['exit'] = {'success': False, 'code': 71}
                return {'outcome': 'observed', 'data': {'exit': {'code': None, 'observed': True, 'signal': True}}}
            return result
        self.ext.call = signaled
        original_session = copy.deepcopy(self.native['session'])
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted', result)
        self.assertTrue(result['forced_stop'])
        self.assertEqual(result['native_exit'], {'code': None, 'observed': True, 'signal': True})
        self.assertEqual(result['forced_stop_notice'], 'old was stopped forcibly; its saved session was kept.')
        self.assertEqual(self.native['session'], original_session)
        self.assertEqual(sum(name == 'resource.invoke' and args.get('op') == 'agent.stop'
                             for name, args in self.ext.calls), 1)

    def test_human_nonclean_exit_without_observed_fixed_stop_does_not_spawn(self):
        plan = self.prepared()
        self.flow.confirm_idle({'ticket': plan['ticket']})
        call = self.ext.call
        def unconfirmed(method, args):
            result = call(method, args)
            if method == 'resource.invoke' and args.get('op') == 'agent.stop':
                self.source['exit'] = {'success': False, 'code': 71}
                return {'outcome': 'accepted'}
            return result
        self.ext.call = unconfirmed
        result = self.execute(plan['ticket'])
        self.assertFalse(result['resumed'], result)
        self.assertFalse(result['stopped'], result)
        self.assertNotIn('forced_stop', result)
        self.assertNotIn('new', self.ext.resources)

    def test_failed_native_wait_or_missing_signal_proof_never_authorizes_spawn(self):
        for evidence in ({'code': None}, {'code': None, 'observed': False, 'signal': False}):
            with self.subTest(evidence=evidence):
                self.setUp()
                plan = self.prepared()
                self.flow.confirm_idle({'ticket': plan['ticket']})
                call = self.ext.call
                def lost_wait(method, args):
                    result = call(method, args)
                    if method == 'resource.invoke' and args.get('op') == 'agent.stop':
                        self.source['exit'] = {'success': False, 'code': None}
                        return {'outcome': 'observed', 'data': {'exit': copy.deepcopy(evidence)}}
                    return result
                self.ext.call = lost_wait
                result = self.execute(plan['ticket'])
                self.assertFalse(result['resumed'], result)
                self.assertFalse(result['stopped'], result)
                self.assertTrue(result['reason'].startswith('vqro could not confirm old stopped; nothing started. Check it before trying again.'))
                self.assertEqual(result['admission_release'], 'retained')
                self.assertNotIn('forced_stop', result)

    def test_worker_cannot_supply_human_authority_for_unknown(self):
        plan = self.prepared()
        self.ext.caller_record = dict.fromkeys(('principal', 'actor', 'initiator'), 'extension:agents')
        with self.assertRaises(VqroError):
            self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))

    def test_direct_human_click_freezes_event_seq_before_arm_accepts_the_call(self):
        plan = self.prepared()
        self.ext.seq = 11
        invoke = self.ext.invoke
        def changed(name, args):
            if name == 'agents.restart.admission' and args.get('action') == 'arm':
                for seq, state in ((12, 'running'), (13, 'unknown')):
                    self.ext.seq = seq
                    self.native['state'] = state
                    self.agents.event('resource', copy.deepcopy(self.source))
            return invoke(name, args)
        self.ext.invoke = changed
        with self.assertRaisesRegex(VqroError, 'changed after your confirmation'):
            self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_transient_activity_publications_during_arm_revoke_even_after_values_return(self):
        plan = self.prepared()
        invoke = self.ext.invoke
        def changed(name, args):
            result = invoke(name, args)
            if name == 'agents.restart.admission' and args.get('action') == 'arm':
                for state in ('running', 'unknown'):
                    self.native['state'] = state
                    self.agents.event('resource', copy.deepcopy(self.source))
            return result
        self.ext.invoke = changed
        with self.assertRaisesRegex(VqroError, 'changed after your confirmation'):
            self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_transient_activity_publications_during_drain_revoke_even_after_values_return(self):
        from unittest.mock import patch
        plan = self.prepared()
        self.agents.in_flight['old'] = 1
        def drained(timeout):
            for state in ('running', 'unknown'):
                self.native['state'] = state
                self.agents.event('resource', copy.deepcopy(self.source))
            self.agents.in_flight.pop('old')
        with patch.object(self.agents.admissions, 'wait', side_effect=drained), self.assertRaisesRegex(
                VqroError, 'changed after your confirmation'):
            self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_metadata_only_publications_do_not_revoke_human_authority(self):
        plan = self.prepared()
        self.flow.confirm_idle({'ticket': plan['ticket']})
        self.native['usage'] = {'at_ms': 123}
        self.agents.event('resource', copy.deepcopy(self.source))
        self.assertEqual(self.execute(plan['ticket'])['state'], 'restarted')

    def test_prearm_snapshot_missed_and_degraded_transitions_revoke_the_entire_click(self):
        for kind in ('snapshot', 'missed', 'degraded'):
            with self.subTest(kind=kind):
                self.setUp()
                plan = self.prepared()
                invoke = self.ext.invoke
                def gap(name, args):
                    if name == 'agents.restart.admission' and args.get('action') == 'arm':
                        if kind == 'degraded':
                            self.ext.degraded = 'known missing observations'
                        else:
                            self.agents.event(kind, {})
                    return invoke(name, args)
                self.ext.invoke = gap
                with self.assertRaisesRegex(VqroError, 'vqro lost track of old after your confirmation'):
                    self.flow.confirm_idle({'ticket': plan['ticket']})
                self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_frontend_generation_cut_rejects_prearm_gap_without_using_foreign_clock(self):
        plan = self.prepared()
        self.ext.caller_record.update(actor='extension:agents')
        generation = self.agents.legacy.continuity_cut()
        invoke = self.ext.invoke
        def gap(name, args):
            if name == 'agents.restart.admission' and args.get('action') == 'arm':
                self.assertNotIn('clicked_at_ns', args)
                self.agents.event('snapshot', {})
            return invoke(name, args)
        self.ext.invoke = gap
        with self.assertRaisesRegex(VqroError, 'vqro lost track of old after your confirmation'):
            self.flow.confirm_idle({'ticket': plan['ticket'], 'observation_generation': generation,
                                        'observation_instance': self.agents.admission_instance})
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_observer_restart_cannot_reset_generation_and_revive_the_old_click(self):
        for frontend in (False, True):
            with self.subTest(frontend=frontend):
                self.setUp()
                plan = self.prepared()
                args = {'ticket': plan['ticket']}
                if frontend:
                    self.ext.caller_record.update(actor='extension:agents')
                    args.update(observation_generation=self.agents.legacy.continuity_cut(),
                                observation_instance=self.agents.admission_instance)
                invoke = self.ext.invoke
                def restarted(name, params):
                    if name == 'agents.restart.admission' and params.get('action') == 'arm':
                        self.agents = AgentRestarts(self.ext, asynchronous=False)
                    return invoke(name, params)
                self.ext.invoke = restarted
                with self.assertRaisesRegex(VqroError, 'vqro lost track of old after your confirmation'):
                    self.flow.confirm_idle(args)
                self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_observation_gap_before_new_click_is_a_new_baseline_not_an_old_authority(self):
        plan = self.prepared()
        self.agents.event('snapshot', {})
        self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertEqual(self.execute(plan['ticket'])['state'], 'restarted')

    def test_gap_during_input_drain_cannot_be_resurrected_as_human_authority(self):
        from unittest.mock import patch
        plan = self.prepared()
        self.agents.in_flight['old'] = 1
        def drained(timeout):
            self.agents.event('missed', {})
            self.agents.in_flight.pop('old')
        with patch.object(self.agents.admissions, 'wait', side_effect=drained), self.assertRaisesRegex(
                VqroError, 'vqro lost track of old after your confirmation'):
            self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_snapshot_invalidation_is_not_counted_as_a_live_publication(self):
        plan = self.prepared()
        self.flow.confirm_idle({'ticket': plan['ticket']})
        before = dict(self.agents.legacy.publications)
        self.agents.event('snapshot', {})
        self.assertEqual(self.agents.legacy.publications, before)
        with self.assertRaises(VqroError):
            self.execute(plan['ticket'])
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_degraded_at_physical_send_cut_is_known_no_stop_and_releases_source(self):
        from unittest.mock import patch
        plan = self.prepared()
        self.flow.confirm_idle({'ticket': plan['ticket']})
        guarded = self.ext.guarded_call
        def lost(method, args, guard):
            self.ext.degraded = 'observation continuity lost before sendall'
            return guarded(method, args, guard)
        self.ext.guarded_call = lost
        with patch('pi_restart.EXIT_WAIT', 0):
            result = self.execute(plan['ticket'])
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))
        self.assertFalse(result['stop_requested'], result)
        self.assertIn('vqro lost track of old after your confirmation', result['reason'])
        self.assertNotIn('old', self.flow.sources)

    def test_activity_change_at_physical_send_cut_is_no_stop_not_a_retry(self):
        plan = self.prepared()
        self.flow.confirm_idle({'ticket': plan['ticket']})
        guarded = self.ext.guarded_call
        def changed(method, params, guard):
            self.native['queue'] = [{'pending': 'late-native-input'}]
            return guarded(method, params, guard)
        self.ext.guarded_call = changed
        result = self.execute(plan['ticket'])
        self.assertFalse(result.get('stop_requested'))
        self.assertIn('changed after your confirmation', result['reason'])
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_activity_change_while_owned_input_drains_revokes_the_click(self):
        from unittest.mock import patch
        plan = self.prepared()
        self.agents.in_flight['old'] = 1
        def drained(timeout):
            self.native['state'] = 'running'
            self.agents.in_flight.pop('old')
        with patch.object(self.agents.admissions, 'wait', side_effect=drained), self.assertRaisesRegex(
                VqroError, 'changed after your confirmation'):
            self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertNotIn('old', self.agents.blocked)
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_external_unknown_human_authority_does_not_recheck_native_idle(self):
        from unittest.mock import patch
        from agent_restart_text import EXTERNAL_PATH
        self.native['commands'] = [{'name': 'get_state'}]
        prepare = self.flow.prepare
        with patch.object(self.flow, 'prepare', side_effect=lambda args: prepare(dict(args, allow_older=True))):
            plan = self.prepared()
        self.assertEqual(plan['path'], EXTERNAL_PATH)
        self.flow.confirm_idle({'ticket': plan['ticket']})
        self.fresh_idle = False
        with patch('pi_restart.launch', side_effect=self.launch):
            result = self.flow.restart({'ticket': plan['ticket'], 'older_confirmed': True})
        self.assertTrue(result['stopped'], result)
        self.assertEqual([args['op'] for name, args in self.ext.calls if name == 'resource.invoke'], ['agent.command', 'agent.stop'])

    def test_external_human_unknown_or_failed_get_state_allows_but_positive_busy_refuses(self):
        from unittest.mock import patch
        for mode in ('unknown', 'unsupported', 'old bridge', 'busy'):
            with self.subTest(mode=mode):
                self.setUp()
                self.native['commands'] = [{'name': 'get_state'}]
                prepare = self.flow.prepare
                with patch.object(self.flow, 'prepare', side_effect=lambda args: prepare(dict(args, allow_older=True))):
                    plan = self.prepared()
                self.flow.confirm_idle({'ticket': plan['ticket']})
                call = self.ext.call
                def read(method, args):
                    if method == 'resource.invoke' and args.get('args', {}).get('name') == 'get_state':
                        if mode == 'unsupported':
                            raise VqroError('unsupported read', 'unsupported')
                        result = call(method, args)
                        result['data'].update(idle=False, queue_empty=False)
                        if mode in ('unknown', 'busy'):
                            result['data']['busy'] = True if mode == 'busy' else None
                        return result
                    return call(method, args)
                self.ext.call = read
                with patch('pi_restart.launch', side_effect=self.launch):
                    result = self.flow.restart({'ticket': plan['ticket'], 'older_confirmed': True})
                if mode == 'busy':
                    self.assertFalse(result['stop_requested'], result)
                    self.assertIn('old is busy; nothing stopped.', result['reason'])
                else:
                    self.assertTrue(result['stopped'], result)

    def test_positive_working_state_never_offers_human_override(self):
        plan = self.prepared()
        self.native['state'] = 'running'
        self.assertFalse(self.flow.inspect({'ticket': plan['ticket']}).get('human_available'))
        with self.assertRaises(VqroError):
            self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))

    def test_unknown_null_incarnation_needs_no_unsupported_get_state_roundtrip(self):
        self.source['incarnation'] = None
        plan = self.prepared()
        call = self.ext.call
        def unsupported(method, params):
            if method == 'resource.invoke' and params.get('args', {}).get('name') == 'get_state':
                raise AssertionError('old bridge cannot check the native session guard')
            return call(method, params)
        self.ext.call = unsupported
        self.flow.confirm_idle({'ticket': plan['ticket']})
        self.assertEqual(self.execute(plan['ticket'])['state'], 'restarted')
        self.assertEqual(sum(name == 'resource.invoke' for name, _ in self.ext.calls), 1)

    def test_new_activity_after_human_confirmation_revokes_stop(self):
        for change in ('state', 'queue', 'requests', 'settled', 'status'):
            with self.subTest(change=change):
                case = UnknownPi()
                case.setUp()
                try:
                    plan = case.prepared()
                    case.flow.confirm_idle({'ticket': plan['ticket']})
                    changed = {'state': 'running', 'queue': [{'pending': 'native'}],
                               'requests': [{'id': 'new-request'}], 'settled': {'seq': 1}, 'status': {'state': 'working'}}[change]
                    if change == 'status':
                        case.source['status'] = changed
                    else:
                        case.native[change] = changed
                    result = case.execute(plan['ticket'])
                    self.assertEqual(result['state'], 'skipped')
                    self.assertIn('changed after your confirmation', result['reason'])
                    self.assertFalse(result.get('stop_requested'))
                    self.assertFalse(any(method == 'resource.invoke' for method, _ in case.ext.calls))
                finally:
                    case.doCleanups()
