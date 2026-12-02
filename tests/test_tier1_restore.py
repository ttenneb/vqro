"""Tier-1 terminal restore policy; synthetic public primitives only."""
import copy
import threading
import unittest
from unittest.mock import patch

from test_agent_restore import Fake, MemoryAttempts
import agent_restore
from agent_restore import PREFIX, Restore, tier1_record_launch
from vqro_ext import VqroError


class TerminalRestore(unittest.TestCase):
    def setUp(self):
        self.ext = Fake()
        self.ext.entries.clear()
        self.ext.entries['view/pane'] = {'version': 1, 'value': {'kind': 'terminal', 'resource': 'old'}}
        self.ext.entries['layout/main'] = {'version': 1, 'value': {'view': 'pane'}}
        self.ext.resources['old'] = {'id': 'old', 'kind': 'terminal', 'state': 'live',
                                     'provider': 'fake', 'principal': 'p:old', 'cwd': '/work', 'available': True}
        self.ext.entries['doc/agents/terminals/old'] = {'version': 1, 'value': {
            'app': 'claude', 'pull': {'v': 0}, 'launch': 'old-launch',
            'launcher': {'argv': ['claude']}, 'session': {'id': 'native', 'cwd': '/work'}}}
        tier1_record_launch(self.ext, self.ext.resources['old'], 'pane', 'claude', ['claude'], '/launch')
        self.attempts = MemoryAttempts()
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.addCleanup(self.policy.cancel_terminal_retry)
        self.ext.invoke = self.invoke
        self.calls = []
        self.gates = {}
        self.outcome = 'resumed'
        self.shells = []
        self.saved_call = self.ext.call
        self.ext.call = self.call
        self.ext.providers = {'fake': {'connected': True, 'synced': True}}
        self.inventory_providers = copy.deepcopy(self.ext.providers)
        self.inventory_resources = None

    def call(self, name, args):
        if name == 'workspace.snapshot':
            return {'epoch': self.ext.epoch, 'providers': copy.deepcopy(self.inventory_providers),
                    'resources': copy.deepcopy(list((self.ext.resources if self.inventory_resources is None else self.inventory_resources).values()))}
        if name == 'command.list':
            return {'commands': [{'name': 'tier1.restore'}]}
        if name == 'resource.spawn':
            self.shells.append(copy.deepcopy(args))
            rid = 'shell-' + str(len(self.shells))
            resource = {'id': rid, 'kind': 'terminal', 'state': 'live', 'available': True}
            self.ext.resources[rid] = resource
            return {'outcome': 'observed', 'resource': resource}
        return self.saved_call(name, args)

    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        if name == 'coord.status':
            return {'state': 'ready'}
        if name == 'coord.grants':
            return {'state': 'accepted'}
        if name == 'coord.inbox.window':
            return {'epoch': 'window'}
        if name == 'coord.scope':
            rid = args['scope'].split(':', 1)[-1]
            if args['action'] == 'inspect':
                return {'expect': {'control_epoch': self.ext.epoch + ':coord'}, 'targets': [rid],
                        'gates': {rid: self.gates.get(rid, {'open': False, 'reason': 'default_closed'})}}
            if args['action'] == 'pause':
                self.gates[rid] = {'open': False, 'reason': 'restart', 'receipt': 'receipt',
                                   'principal': 'extension:agent-restore'}
                return {'state': 'accepted', 'receipt': 'receipt'}
            return {'state': 'accepted', 'targets': [rid]}
        if name == 'tier1.restore':
            # A protected session claim and pane claim must precede native spawn.
            self.assertEqual(self.attempts.get(args['view'])['state'], 'claimed')
            self.assertTrue(any(key.startswith('session-') for key in self.attempts.rows))
            if self.outcome == 'raise':
                raise VqroError('lost native reply', 'timeout')
            self.ext.resources['new'] = {'id': 'new', 'kind': 'terminal', 'state': 'live', 'available': True}
            self.ext.entries['doc/agents/terminals/new'] = {'version': 1, 'value': {
                'app': 'claude', 'pull': {'v': 0}, 'session': args['record']['session']}}
            return {'outcome': self.outcome, 'resource': 'new', 'principal': 'p:new'}
        raise AssertionError('Unexpected effect ' + name)

    def stopped(self):
        self.ext.resources['old'].update(state='finished', exit={'reason': 'stopped_by_restart'})
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'done': True}}

    def test_delayed_inventory_live_source_never_duplicates_or_uses_stale_cache(self):
        self.inventory_providers['fake']['synced'] = False
        self.ext.resources['old']['available'] = False
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'done': True}}
        self.policy.reconcile()
        self.assertFalse(any(name == 'tier1.restore' for name, _ in self.calls))
        self.inventory_providers['fake']['synced'] = True
        self.inventory_resources = {'old': dict(self.ext.resources['old'], available=True)}
        self.policy.reconcile('provider', {'name': 'fake'})
        self.ext.resources.pop('old')  # stale removal must not override fresh authoritative inventory
        self.policy.reconcile('resource.removed', {'id': 'old'})
        self.assertFalse(any(name == 'tier1.restore' for name, _ in self.calls))
        self.assertFalse(self.shells)
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')

    def test_delayed_finished_inventory_restores_once_after_sync_even_with_cached_live_source(self):
        self.inventory_providers['fake']['synced'] = False
        self.ext.resources['old']['available'] = False
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'done': True}}
        self.policy.reconcile()
        self.assertFalse(any(name == 'tier1.restore' for name, _ in self.calls))
        self.inventory_providers['fake']['synced'] = True
        self.inventory_resources = {'old': dict(self.ext.resources['old'], state='finished',
                                               exit={'reason': 'stopped_by_restart'})}
        self.policy.reconcile('provider', {'name': 'fake'})
        self.policy.reconcile('resource', {'id': 'old'})
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')

    def test_unknown_source_after_sync_is_deferred_until_authoritative_removal(self):
        self.ext.resources['old']['available'] = False
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'done': True}}
        self.policy.reconcile()
        self.inventory_resources = {}
        self.policy.reconcile('resource.removed', {'id': 'old'})
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')

    def test_provider_not_ready_before_dispatch_defers_without_a_permanent_fence(self):
        self.stopped()
        original = self.ext.invoke
        first = True

        def not_ready(name, args):
            nonlocal first
            if name == 'tier1.restore' and first:
                first = False
                raise VqroError('provider inventory is not ready; no spawn attempted', 'restore_provider_not_ready')
            return original(name, args)

        self.ext.invoke = not_ready
        self.policy.reconcile()
        self.assertFalse(self.shells)
        self.assertEqual(self.attempts.get('pane')['state'], 'deferred')
        claims = [value for key, value in self.attempts.rows.items() if key.startswith('session-')]
        self.assertEqual(claims[0]['state'], 'deferred')
        self.policy.reconcile('provider', {'name': 'fake'})
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')

    def test_unsynced_host_does_not_block_a_ready_independent_host(self):
        self.stopped()
        self.inventory_providers['fake']['synced'] = False
        self.inventory_providers['other'] = {'connected': True, 'synced': True}
        record = copy.deepcopy(self.ext.value(PREFIX + 'pane'))
        record.update(resource='other-old', host='other-old', provider='other', session={'id': 'other-native'})
        self.ext.entries[PREFIX + 'v2'] = {'version': 1, 'value': record}
        self.ext.entries['view/v2'] = {'version': 1, 'value': {'kind': 'terminal', 'resource': 'other-old'}}
        self.ext.resources['other-old'] = dict(self.ext.resources['old'], id='other-old', provider='other')
        self.policy.reconcile()
        self.assertEqual(self.ext.value('view/v2')['resource'], 'new')
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')
        self.assertFalse(self.shells)

    def test_old_frozen_plan_adds_only_unclaimed_terminal_views(self):
        self.stopped()
        self.attempts.put('pass', {'epoch': self.ext.epoch, 'views': [], 'sources': {}})
        self.policy.epoch = self.ext.epoch
        self.policy.reconcile('provider', {'name': 'fake'})
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        self.assertEqual(self.attempts.get('pass')['views'], ['pane'])
        self.policy.reconcile()
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)

    def test_provider_fact_arriving_during_worker_is_consumed_after_worker_not_lost(self):
        self.stopped()
        self.inventory_providers['fake']['synced'] = False
        original = self.ext.call
        first = True

        def arriving(name, args):
            nonlocal first
            result = original(name, args)
            if name == 'workspace.snapshot' and first:
                first = False
                self.inventory_providers['fake']['synced'] = True
                self.policy.reconcile('provider', {'name': 'fake'})
            return result

        self.ext.call = arriving
        self.policy.reconcile()
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)
        self.assertFalse(self.policy.running)

    def test_provider_events_cannot_create_overlapping_workers(self):
        self.stopped()
        self.policy.asynchronous = True
        with patch('agent_restore.threading.Thread') as worker:
            self.policy.reconcile()
            self.policy.reconcile('provider', {'name': 'fake'})
            self.policy.reconcile('resource', {'id': 'old'})
            self.assertEqual(worker.call_count, 1)
            invocation = worker.call_args.kwargs
            invocation['target'](*invocation['args'])
            self.assertEqual(worker.call_count, 1)
        self.assertFalse(self.policy.running)
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)

    def test_fallback_last_inventory_live_source_prevents_shell_and_rebind(self):
        self.stopped()
        self.ext.entries['doc/agents/terminals/old']['value']['session'] = {}
        self.ext.entries[PREFIX + 'pane']['value']['session'] = {}
        original = self.ext.call
        reads = 0

        def source_returns(name, args):
            nonlocal reads
            result = original(name, args)
            if name == 'workspace.snapshot':
                reads += 1
                if reads >= 2:
                    result['resources'] = [dict(self.ext.resources['old'], state='live', available=True, exit=None)]
            return result

        self.ext.call = source_returns
        self.policy.reconcile()
        self.assertGreaterEqual(reads, 2)
        self.assertFalse(self.shells)
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')
        self.assertEqual(self.attempts.get('pane')['state'], 'source_observed')

    def test_readiness_snapshot_transient_recovers_without_any_external_event(self):
        for failure in ('policy', 'helper'):
            with self.subTest(failure=failure):
                self.setUp()
                self.stopped()
                self.policy.retry_delay, self.policy.retry_next, self.policy.retry_max = .01, .01, .02
                original_call, original_invoke = self.ext.call, self.ext.invoke
                failed = False
                finished = threading.Event()
                original_pass = self.policy.run_pass

                def done(plan):
                    original_pass(plan)
                    if self.ext.value('view/pane')['resource'] == 'new':
                        finished.set()

                def transient_snapshot(name, args):
                    nonlocal failed
                    if failure == 'policy' and name == 'workspace.snapshot' and not failed:
                        failed = True
                        raise VqroError('transient snapshot timeout', 'timeout')
                    return original_call(name, args)

                def transient_helper(name, args):
                    nonlocal failed
                    if failure == 'helper' and name == 'tier1.restore' and not failed:
                        failed = True
                        raise VqroError('snapshot unavailable before dispatch', 'restore_provider_not_ready')
                    return original_invoke(name, args)

                self.ext.call, self.ext.invoke = transient_snapshot, transient_helper
                self.policy.run_pass = done
                self.policy.reconcile()  # the LAST external event; only scheduled readiness reads follow
                self.assertTrue(finished.wait(1), 'readiness retry must wake without another provider event')
                self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)
                self.assertEqual(self.attempts.get('pane')['state'], 'resumed')
                self.assertIsNone(self.policy.retry_timer)

    def test_readiness_retry_is_coalesced_and_uses_a_bounded_delay(self):
        self.stopped()
        self.inventory_providers['fake']['synced'] = False
        with patch('agent_restore.threading.Timer') as timer:
            self.policy.reconcile()
            self.policy.schedule_terminal_retry()
            self.policy.schedule_terminal_retry()
            self.assertEqual(timer.call_count, 1)
            self.assertLessEqual(timer.call_args.args[0], self.policy.retry_max)
            self.assertTrue(timer.return_value.daemon)
        self.policy.cancel_terminal_retry()

    def test_uncertain_dispatch_is_never_eligible_for_scheduled_readiness_retry(self):
        self.stopped()
        self.outcome = 'raise'
        with patch('agent_restore.threading.Timer') as timer:
            self.policy.reconcile()
            self.policy.schedule_terminal_retry()
            self.assertFalse(timer.called)
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.calls), 1)

    def test_windows_launch_and_adoption_cannot_create_restore_reservations(self):
        self.ext.entries.pop(PREFIX + 'pane')
        writes = len(self.ext.writes)
        with patch.object(agent_restore.sys, 'platform', 'win32'):
            tier1_record_launch(self.ext, self.ext.resources['old'], 'pane', 'claude', ['claude'], '/work')
            self.policy.reconcile()
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))
        self.assertEqual(len(self.ext.writes), writes)
        self.assertFalse(self.calls)

    def test_windows_existing_reservation_falls_back_with_exact_visible_refusal(self):
        self.stopped()
        self.ext.entries['menu/agent-restore.unpause.pane'] = {'version': 1, 'value': {
            'where': 'pane', 'label': 'Unpause', 'command': 'agent-restore.unpause'}}
        with patch.object(agent_restore.sys, 'platform', 'win32'):
            self.policy.reconcile()
        self.assertEqual(self.shells, [{'provider': 'fake', 'cwd': '/work'}])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'shell-1')
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))
        self.assertIsNone(self.ext.value('menu/agent-restore.unpause.pane'))
        self.assertFalse(any(name == 'tier1.restore' for name, _ in self.calls))
        self.assertIn(('tier-1 restore is not supported on Windows yet', 'warn'), self.ext.notices)

    def test_launch_reservation_and_first_report_are_durable_before_restart(self):
        self.assertEqual(self.ext.value(PREFIX + 'pane')['runtime'], 'tier1-claude')
        self.ext.entries['doc/agents/terminals/old']['value']['session'] = {'id': 'new-native', 'cwd': '/new'}
        self.policy.reconcile()
        self.assertEqual(self.ext.value(PREFIX + 'pane')['session']['id'], 'new-native')
        self.assertEqual(self.ext.value(PREFIX + 'pane')['cwd'], '/new')
        self.assertFalse(self.calls)

    def test_resume_uses_same_terminal_pane_after_shell_pass_and_stays_paused(self):
        self.stopped()
        self.ext.live.clear()
        self.policy.reconcile()
        self.assertFalse(self.calls)
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'done': True}}
        self.policy.reconcile()
        self.assertEqual(self.ext.value('view/pane'), {'kind': 'terminal', 'resource': 'new'})
        self.assertEqual(self.gates['new']['reason'], 'restart')
        self.assertEqual(self.attempts.get('pane')['state'], 'resumed')
        self.assertTrue(self.ext.value('menu/agent-restore.unpause.pane'))
        self.assertEqual([name for name, _ in self.calls].count('tier1.restore'), 1)
        self.assertFalse(self.shells)
        self.assertFalse(any('input' in name or name == 'agents.bind' for name, _ in self.calls))

    def test_same_epoch_extension_restart_never_replays(self):
        self.stopped()
        self.outcome = 'raise'
        self.policy.reconcile()
        Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual([name for name, _ in self.calls].count('tier1.restore'), 1)
        self.assertFalse(self.shells)

    def test_uncertain_native_and_shell_effects_are_fenced_across_core_epochs(self):
        for kind in ('native', 'shell'):
            with self.subTest(kind=kind):
                self.setUp()
                if kind == 'native':
                    self.outcome = 'raise'
                else:
                    self.ext.entries['doc/agents/terminals/old']['value']['session'] = {}
                    self.ext.entries[PREFIX + 'pane']['value']['session'] = {}
                    original = self.ext.call

                    def lost(name, args):
                        result = original(name, args)
                        if name == 'resource.spawn':
                            raise VqroError('lost shell spawn reply', 'timeout')
                        return result

                    self.ext.call = lost
                self.stopped()
                self.policy.reconcile()
                before = (len(self.shells), sum(name == 'tier1.restore' for name, _ in self.calls))
                self.ext.epoch = 'core-b'
                self.ext.live['restore.pass']['data']['epoch'] = 'core-b'
                Restore(self.ext, self.attempts, asynchronous=False).reconcile()
                self.assertEqual((len(self.shells), sum(name == 'tier1.restore' for name, _ in self.calls)), before)

    def test_duplicate_session_gets_one_native_resume_and_one_plain_shell(self):
        self.stopped()
        self.ext.entries['view/other'] = {'version': 1, 'value': {'kind': 'terminal', 'resource': 'old'}}
        self.ext.entries[PREFIX + 'other'] = copy.deepcopy(self.ext.entries[PREFIX + 'pane'])
        # Sort pane first so the test launch assertion matches.
        self.ext.entries['view/z-other'] = self.ext.entries.pop('view/other')
        self.ext.entries[PREFIX + 'z-other'] = self.ext.entries.pop(PREFIX + 'other')
        self.policy.reconcile()
        self.assertEqual([name for name, _ in self.calls].count('tier1.restore'), 1)
        self.assertEqual(len(self.shells), 1)
        self.assertEqual(self.ext.value('view/z-other')['resource'], 'shell-1')
        self.assertIsNone(self.ext.value(PREFIX + 'z-other'))

    def test_unknown_session_and_pi_without_file_get_plain_shell_without_note(self):
        for native, runtime in (({}, 'tier1-claude'), ({'id': 'ephemeral'}, 'tier1-pi')):
            with self.subTest(native=native):
                self.setUp()
                self.ext.entries['doc/agents/terminals/old']['value']['session'] = native
                self.ext.entries[PREFIX + 'pane']['value'].update(session=native, runtime=runtime)
                self.stopped()
                self.policy.reconcile()
                self.assertEqual(self.shells, [{'provider': 'fake', 'cwd': '/work', 'observation': True}])
                self.assertEqual(self.ext.value('view/pane')['resource'], 'shell-1')
                self.assertFalse(any(name == 'tier1.restore' for name, _ in self.calls))
                self.assertFalse(any(content for _, content in self.ext.published))

    def test_observed_resume_failure_falls_back_but_uncertainty_does_not(self):
        for outcome, shells in (('failed', 1), ('unknown', 0)):
            with self.subTest(outcome=outcome):
                self.setUp()
                self.stopped()
                self.outcome = outcome
                self.policy.reconcile()
                self.assertEqual(len(self.shells), shells)
                self.assertEqual(self.ext.value('view/pane')['resource'], 'shell-1' if shells else 'new')

    def test_adoption_uses_only_declared_live_terminal_native_facts(self):
        self.ext.entries.pop(PREFIX + 'pane')
        self.policy.reconcile()
        rec = self.ext.value(PREFIX + 'pane')
        self.assertEqual((rec['runtime'], rec['session']['id'], rec['argv']), ('tier1-claude', 'native', ['claude']))
        self.assertFalse(self.calls)

    def test_last_durable_report_survives_resource_disappearance(self):
        self.ext.entries['doc/agents/terminals/old']['value']['session']['id'] = 'last-native'
        self.ext.resources.pop('old')
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'done': True}}
        self.policy.reconcile()
        request = next(args for name, args in self.calls if name == 'tier1.restore')
        self.assertEqual(request['record']['session']['id'], 'last-native')

    def test_known_pre_spawn_account_refusal_falls_back_with_visible_reason(self):
        original = self.ext.invoke

        def refused(name, args):
            if name == 'tier1.restore':
                raise VqroError('Pi account b native account extension unavailable; nothing launched', 'restore_pre_spawn_refused')
            return original(name, args)

        self.ext.invoke = refused
        self.stopped()
        self.policy.reconcile()
        self.assertEqual(self.ext.value('view/pane')['resource'], 'shell-1')
        self.assertTrue(any('account b' in text for text, _ in self.ext.notices))
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))

    def test_missing_launcher_is_observed_before_any_native_command_and_gets_shell(self):
        original = self.ext.call

        def absent(name, args):
            return {'commands': []} if name == 'command.list' else original(name, args)

        self.ext.call = absent
        self.stopped()
        self.policy.reconcile()
        self.assertEqual(self.ext.value('view/pane')['resource'], 'shell-1')
        self.assertFalse(any(name == 'tier1.restore' for name, _ in self.calls))

    def test_generic_errors_never_assert_that_no_native_effect_happened(self):
        for kind in ('unavailable', 'unsupported', 'not_found', 'invalid', 'io', 'timeout'):
            with self.subTest(kind=kind):
                self.setUp()
                original = self.ext.invoke

                def uncertain(name, args):
                    if name == 'tier1.restore':
                        raise VqroError('native launch outcome not evidenced', kind)
                    return original(name, args)

                self.ext.invoke = uncertain
                self.stopped()
                self.policy.reconcile()
                self.assertFalse(self.shells)
                self.assertEqual(self.ext.value('view/pane')['resource'], 'old')
                self.assertEqual(self.attempts.get('pane')['state'], 'claimed')

    def test_missing_pause_grant_preserves_default_denied_and_explicit_unpause(self):
        original = self.ext.invoke

        def refused(name, args):
            if name == 'coord.scope' and args.get('action') == 'pause':
                raise VqroError('no pause grant', 'no_grant')
            return original(name, args)

        self.ext.invoke = refused
        self.stopped()
        self.policy.reconcile()
        self.assertEqual(self.attempts.get('pane')['reason'], 'default (restart pause not recorded)')
        self.assertEqual(self.attempts.get('pane')['state'], 'resumed')
        self.assertTrue(self.ext.value('menu/agent-restore.unpause.pane'))
        self.policy.unpause({'view': 'pane'})
        grants = [args for name, args in self.calls if name == 'coord.grants']
        self.assertEqual(grants[0]['value'], {'who': 'p:new', 'on': 'agent:new', 'can': ['receive']})

    def test_unknown_native_resume_cannot_be_unpaused(self):
        self.stopped()
        self.outcome = 'unknown'
        self.policy.reconcile()
        with self.assertRaises(VqroError):
            self.policy.unpause({'view': 'pane'})
        self.assertFalse(any(name == 'coord.grants' for name, _ in self.calls))

    def test_changed_terminal_pane_is_never_overwritten(self):
        self.stopped()
        original = self.ext.invoke

        def changed(name, args):
            result = original(name, args)
            if name == 'tier1.restore':
                self.ext.entries['view/pane'] = {'version': 2, 'value': {'kind': 'terminal', 'resource': 'human'}}
            return result

        self.ext.invoke = changed
        self.policy.reconcile()
        self.assertEqual(self.ext.value('view/pane')['resource'], 'human')
        self.assertEqual(self.attempts.get('pane')['state'], 'superseded')
        self.assertFalse(self.shells)

    def test_unpause_uses_same_terminal_session_and_never_agent_panel_binding(self):
        self.stopped()
        self.policy.reconcile()
        self.policy.unpause({'view': 'pane'})
        self.assertEqual(self.attempts.get('pane')['state'], 'unpaused')
        self.assertFalse(any(name == 'agents.bind' for name, _ in self.calls))
        self.assertIsNone(self.ext.value('menu/agent-restore.unpause.pane'))


if __name__ == '__main__':
    unittest.main()
