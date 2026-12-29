"""Managed restore needs positive host/backend evidence, not missing SDK rows."""
import copy
import unittest
from unittest.mock import patch

import test_agent_restore as restore_fixture
from agent_restore import PREFIX, Restore, restart_candidate


class ManagedReconnect(unittest.TestCase):
    def setUp(self):
        self.f = restore_fixture.Tests(methodName='runTest')
        self.f.setUp()
        self.ext, self.policy = self.f.ext, self.f.policy
        self.policy.schedule_terminal_retry = lambda: None  # explicit deterministic readiness wakes below
        self.f.resumed = True
        self.f.agent.update(available=True, stale=False)
        self.ext.providers = {'fake': {'name': 'fake', 'role': 'backend', 'connected': True,
            'synced': True, 'generation': 7, 'identity_persistence': {'state': 'ok'}}}
        self.host = dict(self.ext.resources['r1'], available=True, stale=False, provider_generation=7)
        self.ext.resources['r1'] = self.host
        self.actual = copy.deepcopy(self.ext.resources)
        original = self.ext.call
        self.snapshots = 0
        self.after_snapshot = None

        def call(method, args):
            if method == 'workspace.snapshot':
                self.snapshots += 1
                value = {'epoch': self.ext.epoch, 'providers': copy.deepcopy(self.ext.providers),
                         'resources': list(copy.deepcopy(self.actual).values())}
                if self.after_snapshot:
                    self.after_snapshot(self.snapshots)
                return value
            return original(method, args)
        self.ext.call = call
        self.f.done()

    def missing_agent(self, host=True):
        self.ext.resources.pop('r2', None)
        self.actual.pop('r2', None)
        if not host:
            self.ext.resources.pop('r1', None)
            self.actual.pop('r1', None)

    def decision(self):
        self.policy.reconcile()
        return self.f.attempts.get('agents-r2') or {}

    def test_missing_agent_with_live_host_never_dispatches_or_repoints(self):
        self.missing_agent()
        before = copy.deepcopy(self.ext.entries['view/agents-r2'])
        value = self.decision()
        self.assertEqual(value.get('state'), 'deferred')
        self.assertEqual(self.f.launches, [])
        self.assertEqual(self.ext.entries['view/agents-r2'], before)

    def test_connected_unsynced_backend_is_unknown_not_absent(self):
        self.missing_agent(host=False)
        self.ext.providers['fake']['synced'] = False
        self.assertEqual(self.decision().get('state'), 'deferred')
        self.assertEqual(self.f.launches, [])
        self.assertEqual(self.f.pauses, [])

    def test_provider_unknown_disconnected_or_identity_failure_never_proves_absence(self):
        for change in ({'connected': False}, {'role': 'runtime'}, {'identity_persistence': {'state': 'failed'}}, {'synced': False}):
            with self.subTest(change=change):
                self.setUp()
                self.missing_agent(host=False)
                self.ext.providers['fake'].update(change)
                self.assertEqual(self.decision().get('state'), 'deferred')
                self.assertFalse(self.f.launches)

    def test_fresh_inventory_live_host_wins_over_missing_event_cache(self):
        self.missing_agent(host=False)
        self.actual['r1'] = self.host
        self.assertEqual(self.decision().get('state'), 'deferred')
        self.assertFalse(self.f.launches)

    def test_delayed_original_reconnect_settles_without_a_native_resume(self):
        self.missing_agent()
        self.assertEqual(self.decision().get('state'), 'deferred')
        self.ext.resources['r2'] = self.f.agent
        self.actual['r2'] = self.f.agent
        value = self.decision()
        self.assertNotEqual(value.get('state'), 'deferred')
        self.assertFalse(self.f.launches)
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r2')

    def test_same_epoch_extension_restart_has_no_pending_worker_or_pause(self):
        self.missing_agent()
        self.decision()
        self.ext.resources['r2'] = self.f.agent
        self.actual['r2'] = self.f.agent
        self.decision()
        before = copy.deepcopy(self.ext.entries['view/agents-r2'])
        restarted = Restore(self.ext, self.f.attempts, asynchronous=False)
        restarted.schedule_terminal_retry = lambda: None
        with patch.object(restarted, 'run_pass', wraps=restarted.run_pass) as worker:
            restarted.reconcile()
        self.assertEqual(self.f.attempts.get('pass')['epoch'], self.ext.epoch)
        self.assertFalse(restarted.terminal_pending('agents-r2', self.ext.epoch))
        self.assertFalse(restart_candidate(self.ext.value(PREFIX + 'agents-r2'), self.ext.resources))
        worker.assert_not_called()
        self.assertFalse(self.f.launches)
        self.assertEqual(self.ext.entries['view/agents-r2'], before)

    def test_later_authoritative_host_absence_replans_once_without_replay(self):
        self.missing_agent(host=False)
        self.ext.providers['fake']['synced'] = False
        self.assertEqual(self.decision().get('state'), 'deferred')
        self.ext.providers['fake']['synced'] = True
        self.decision()
        self.assertEqual(len(self.f.launches), 1)
        self.decision()
        self.assertEqual(len(self.f.launches), 1)

    def test_positive_restart_end_allows_restore_but_user_exit_does_not(self):
        for reason, allowed in (('server_stop', True), ('holder_lost', True), ('killed', False), ('exited', False)):
            with self.subTest(reason=reason):
                self.setUp()
                self.missing_agent()
                ended = dict(self.host, state='finished', exit={'reason': reason})
                self.ext.resources['r1'] = ended
                self.actual['r1'] = ended
                self.decision()
                self.assertEqual(bool(self.f.launches), allowed)

    def test_stale_host_generation_and_unavailable_end_do_not_authorize(self):
        for change in ({'provider_generation': 6}, {'available': False}, {'stale': True}):
            with self.subTest(change=change):
                self.setUp()
                self.missing_agent()
                ended = dict(self.host, state='finished', exit={'reason': 'server_stop'}, **change)
                self.ext.resources['r1'] = ended
                self.actual['r1'] = ended
                self.assertEqual(self.decision().get('state'), 'deferred')
                self.assertFalse(self.f.launches)

    def first_neutral(self, state):
        self.missing_agent()
        if state == 'observed':
            self.actual['r2'] = copy.deepcopy(self.f.agent)
        else:
            self.actual['r1'].update(state='finished', exit={'reason': 'exited'})

    def test_first_neutral_observation_settles_without_repeat_worker_or_pause(self):
        for state in ('observed', 'ended'):
            with self.subTest(state=state):
                self.setUp()
                self.first_neutral(state)
                binding = copy.deepcopy(self.ext.entries['view/agents-r2'])
                self.assertEqual(self.decision().get('state'), 'source_' + state)
                self.assertFalse(self.policy.terminal_pending('agents-r2', self.ext.epoch))
                reads = self.snapshots
                self.decision()
                restarted = Restore(self.ext, self.f.attempts, asynchronous=False)
                restarted.schedule_terminal_retry = lambda: None
                with patch.object(restarted, 'run_pass', wraps=restarted.run_pass) as worker:
                    restarted.reconcile()
                worker.assert_not_called()
                self.assertEqual(self.snapshots, reads)
                self.assertEqual(self.ext.entries['view/agents-r2'], binding)
                self.assertFalse(self.f.launches)
                self.assertFalse(self.f.pauses)

    def test_first_neutral_cannot_overwrite_new_unknown(self):
        for state in ('observed', 'ended'):
            with self.subTest(state=state):
                self.setUp()
                self.first_neutral(state)
                unknown = {'epoch': self.ext.epoch, 'state': 'unknown', 'dispatch_phase': 'dispatched', 'source': 'r2'}
                self.after_snapshot = lambda count: self.f.attempts.put('agents-r2', unknown)
                self.decision()
                self.assertEqual(self.f.attempts.get('agents-r2'), unknown)
                self.assertFalse(self.f.launches)

    def test_first_neutral_preserves_unknown_arriving_during_proof_reads(self):
        for target in (PREFIX + 'agents-r2', 'view/agents-r2'):
            with self.subTest(target=target):
                self.setUp()
                self.first_neutral('ended')
                call = self.ext.call
                unknown = {'epoch': self.ext.epoch, 'source': 'r2', 'state': 'unknown', 'dispatch_phase': 'dispatched'}
                def race(method, args):
                    result = call(method, args)
                    if self.snapshots and method == 'workspace.get' and args.get('key') == target:
                        self.f.attempts.put('agents-r2', unknown)
                    return result
                self.ext.call = race
                self.decision()
                self.assertEqual(self.f.attempts.get('agents-r2'), unknown)
                self.assertFalse(self.f.launches)
                self.assertFalse(self.f.pauses)

    def test_first_neutral_cannot_settle_changed_record_or_binding(self):
        for target in ('record', 'binding'):
            with self.subTest(target=target):
                self.setUp()
                self.first_neutral('ended')
                key = PREFIX + 'agents-r2' if target == 'record' else 'view/agents-r2'
                def changed(count):
                    self.ext.entries[key]['value'] = dict(self.ext.entries[key]['value'], resource='human-resource')
                    self.ext.entries[key]['version'] += 1
                self.after_snapshot = changed
                self.decision()
                self.assertIsNone(self.f.attempts.get('agents-r2'))
                self.assertEqual(self.ext.entries[key]['value']['resource'], 'human-resource')
                self.assertFalse(self.f.launches)

    def test_first_neutral_cannot_publish_into_new_epoch(self):
        self.first_neutral('ended')
        unknown = {'epoch': 'new-core', 'state': 'unknown', 'dispatch_phase': 'dispatched', 'source': 'r2'}
        def changed(count):
            self.ext.epoch = 'new-core'
            self.f.attempts.put('agents-r2', unknown)
        self.after_snapshot = changed
        self.decision()
        self.assertEqual(self.f.attempts.get('agents-r2'), unknown)
        self.assertFalse(self.f.launches)

    def test_liveness_is_checked_again_immediately_before_native_dispatch(self):
        self.missing_agent(host=False)
        self.after_snapshot = lambda count: self.actual.update(r1=self.host) if count == 1 else None
        value = self.decision()
        self.assertGreaterEqual(self.snapshots, 2)
        self.assertFalse(self.f.launches)
        self.assertEqual(value.get('state'), 'deferred')
        self.assertEqual(value.get('dispatch_phase'), 'not_started')

    def test_first_deferral_cannot_overwrite_a_new_unknown_claim(self):
        self.missing_agent(host=False)
        self.ext.providers['fake']['synced'] = False
        unknown = {'epoch': self.ext.epoch, 'state': 'unknown', 'dispatch_phase': 'dispatched', 'source': 'r2'}
        self.after_snapshot = lambda count: self.f.attempts.put('agents-r2', unknown)
        value = self.decision()
        self.assertEqual(value.get('state'), 'unknown')
        self.assertEqual(value.get('dispatch_phase'), 'dispatched')
        self.assertFalse(self.f.launches)

    def test_final_deferral_cannot_overwrite_a_new_unknown_claim(self):
        self.missing_agent(host=False)
        unknown = {'epoch': self.ext.epoch, 'state': 'unknown', 'dispatch_phase': 'dispatched',
                   'source': 'r2', 'reason': 'independent unknown native outcome'}
        def changed(count):
            if count == 1:
                self.actual['r1'] = self.host
            if count == 2:
                self.f.attempts.put('agents-r2', unknown)
        self.after_snapshot = changed
        value = self.decision()
        self.assertEqual(value.get('state'), 'unknown')
        self.assertEqual(value.get('dispatch_phase'), 'dispatched')
        self.assertFalse(self.f.launches)

    def test_final_positive_inventory_cannot_override_a_changed_unknown_claim(self):
        self.missing_agent(host=False)
        unknown = {'epoch': self.ext.epoch, 'state': 'unknown', 'dispatch_phase': 'dispatched', 'source': 'r2'}
        self.after_snapshot = lambda count: self.f.attempts.put('agents-r2', unknown) if count == 2 else None
        value = self.decision()
        self.assertFalse(self.f.launches)
        self.assertEqual(value.get('state'), 'unknown')
        self.assertEqual(value.get('dispatch_phase'), 'dispatched')

    def test_epoch_cut_cannot_publish_an_old_deferral_over_a_new_claim(self):
        self.missing_agent(host=False)
        unknown = {'epoch': 'new-core', 'state': 'unknown', 'dispatch_phase': 'dispatched', 'source': 'r2'}
        def changed(count):
            self.ext.epoch = 'new-core'
            self.f.attempts.put('agents-r2', unknown)
        self.after_snapshot = changed
        self.decision()
        self.assertEqual(self.f.attempts.get('agents-r2'), unknown)
        self.assertFalse(self.f.launches)

    def test_malformed_snapshot_is_not_authoritative_absence(self):
        self.missing_agent(host=False)
        call = self.ext.call
        for bad in (None, {}, {'epoch': self.ext.epoch, 'providers': {}, 'resources': None}):
            self.ext.call = lambda method, args: bad if method == 'workspace.snapshot' else call(method, args)
            self.assertEqual(self.decision().get('state'), 'deferred')
        self.assertFalse(self.f.launches)

    def test_defer_never_resets_an_unknown_native_claim(self):
        self.missing_agent(host=False)
        original = {'epoch': self.ext.epoch, 'state': 'unknown', 'dispatch_phase': 'dispatched', 'reason': 'unknown native outcome'}
        self.f.attempts.put('agents-r2', original)
        self.decision()
        actual = self.f.attempts.get('agents-r2')
        for key, value in original.items():
            self.assertEqual(actual.get(key), value)
        self.assertFalse(self.f.launches)


if __name__ == '__main__':
    unittest.main()
