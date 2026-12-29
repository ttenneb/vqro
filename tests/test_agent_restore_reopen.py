"""Owner reopens an orphan saved Pi: no file import, replay or invented receipt."""
import copy
import unittest
import threading
from types import SimpleNamespace
from unittest import mock

import test_agent_restore as fixture
from agent_restore import PREFIX, Restore
from vqro_ext import VqroError


class ReopenTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.Tests()
        self.base.setUp()
        self.ext, self.policy, self.attempts = self.base.ext, self.base.policy, self.base.attempts
        self.view = 'agents-r2'
        self.key = PREFIX + self.view
        self.record = copy.deepcopy(self.ext.value(self.key))
        self.record.update(runtime='pi', configuration='Pi', provider='fake', principal='p:original', cwd='/work',
                           account=None, account_unknown=False, testing_enabled=True,
                           account_observation={'account': {}, 'credential': {}, 'login_ref': None})
        self.ext.entries[self.key] = {'version': 10025, 'value': copy.deepcopy(self.record)}
        self.ext.entries['doc/principals/owner'] = {'version': 3, 'value': 'p:owner'}
        self.ext.entries['layout/main'] = {'version': 7, 'value': {'tabs': [
            {'title': 'Existing', 'node': {'view': 'existing'}}], 'active': 0}}
        self.ext.entries['view/existing'] = {'version': 1, 'value': {'kind': 'panel', 'owner': 'fixture'}}
        self.ext.context_layout = lambda args: ('layout/main', self.ext.version('layout/main'),
                                                copy.deepcopy(self.ext.value('layout/main')))
        self.ext.cache_lock = threading.RLock()
        self.ext.retrying = lambda function: function()
        self.ext.entries.pop('view/' + self.view)
        self.ext.entries['doc/settings/pi'] = {'version': 6824, 'value': {'runtimes': [
            {'name': 'Pi', 'argv': ['pi', '--mode', 'rpc']},
            {'name': 'Other', 'argv': ['pi', '--mode', 'rpc', '--thinking', 'high']}]}}
        self.ext.resources = {}
        self.ext.providers = {'fake': {'name': 'fake', 'role': 'backend', 'connected': True, 'synced': True,
                                      'generation': 1, 'identity_persistence': {'state': 'ok'},
                                      'capabilities': {'terminal.spawn': {'env': True}}}}
        original_apply = self.ext.apply
        def apply(ops, note, *, preconditions=None):
            for condition in preconditions or []:
                if self.ext.version(condition['key']) != condition['expect']:
                    raise VqroError('Read-only version fence changed', 'conflict')
            return original_apply(ops, note)
        self.ext.apply = apply
        self.base.resumed = True
        self.original_call = self.ext.call
        self.ext.call = self.call
        self.snapshots = 0

    def call(self, name, args):
        if name == 'workspace.snapshot':
            self.snapshots += 1
            return {'epoch': self.ext.epoch, 'seq': self.snapshots,
                    'entries': copy.deepcopy(self.ext.entries),
                    'resources': copy.deepcopy(list(self.ext.resources.values())),
                    'providers': copy.deepcopy(self.ext.providers)}
        return self.original_call(name, args)

    def prepare(self):
        reply = self.policy.reopen({'view': self.view, 'context': {'layout': 'main'}})
        panel = next(content for view, content in reversed(self.ext.published)
                     if view == reply['client']['popup']['view'])
        actions = [item for item in panel['items'] if item.get('command')]
        self.assertEqual(actions[0]['text'], 'Cancel')
        self.assertEqual(actions[1]['text'], 'Reopen in vqro')
        return reply, actions[1]['args']

    def test_prepare_is_effect_free_cancel_default_and_explicit_about_outside_writer(self):
        reply, _ = self.prepare()
        panel = self.ext.published[-1][1]
        self.assertIn('Quit any other Pi using this session first', str(panel))
        self.assertFalse(self.base.launches)
        self.assertFalse(self.attempts.rows)
        self.assertNotIn('view/' + self.view, self.ext.entries)
        self.assertEqual(self.ext.version(self.key), 10025)
        self.assertIn('client', reply)

    def test_confirmation_popups_are_distinct_so_previous_reopen_selection_is_not_default(self):
        first, _ = self.prepare()
        second, _ = self.prepare()
        self.assertNotEqual(first['client']['popup']['view'], second['client']['popup']['view'])

    def test_abandoned_previews_cannot_exhaust_capacity_or_leave_old_tokens_usable(self):
        old = []
        for _ in range(16):
            _, args = self.prepare()  # Esc/q is client-local: no Cancel RPC follows.
            old.append(args)
        for args in old[:-1]:
            with self.assertRaises(VqroError):
                self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertFalse(self.attempts.rows)
        self.assertLessEqual(len(self.policy.reopen_previews), 1)

    def test_expired_unconfirmed_preview_cannot_start_or_release_a_protected_attempt(self):
        now = [10.0]
        self.policy.reopen_clock = lambda: now[0]
        _, args = self.prepare()
        now[0] += 601
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertFalse(self.attempts.rows)
        self.prepare()  # expiry does not strand a slot

    def test_reopen_real_builder_obeys_global_switch_and_preserves_saved_testing_selection(self):
        import pi_restore
        self.addCleanup(pi_restore._attempted.clear)
        for on, saved in ((on, saved) for on in (True, False) for saved in (True, False, None)):
            with self.subTest(global_on=on, saved=saved):
                pi_restore._attempted.clear()
                case = ReopenTests()
                case.setUp()
                case.ext.entries['extension/test-unit'] = {'version': 1, 'value': {'enabled': on}}
                if saved is None:
                    case.record.pop('testing_enabled', None)
                else:
                    case.record['testing_enabled'] = saved
                case.ext.entries[case.key]['value'] = copy.deepcopy(case.record)
                _, args = case.prepare()
                invoke = case.ext.invoke
                launches = []
                def launched(ext, params, **kwargs):
                    launches.append(copy.deepcopy(params))
                    native = copy.deepcopy(case.base.agent)
                    native.update(id='r3', available=True)
                    native['data']['agent']['state'] = 'idle'
                    case.ext.resources['r3'] = native
                    return {'host': 'r4', 'agent': 'r3'}
                def dispatch(name, payload):
                    if name == 'pi.restore':
                        return pi_restore.restore(SimpleNamespace(ext=case.ext, initialize_request_route=lambda _: {}), payload)
                    return invoke(name, payload)
                case.ext.invoke = dispatch
                def testing(ext, root, launcher, default, env):
                    return ['--testing-plugin', '/private/testing.ts'], dict(env, VQRO_TESTING_SOCKET='private')
                with mock.patch('pi_restore.launch', side_effect=launched), mock.patch(
                        'pi_testing.rpc_testing_launch', side_effect=testing):
                    result = case.policy.reopen_confirm(args)
                self.assertEqual(result['state'], 'resumed', result)
                self.assertEqual(len(launches), 1)
                self.assertEqual('--testing-plugin' in launches[0]['argv'], on and saved is True)
                self.assertEqual('VQRO_TESTING_SOCKET' in launches[0]['env'], on and saved is True)
                self.assertEqual(case.ext.value(case.key).get('testing_enabled'), saved)
                case.doCleanups()

    def test_confirmed_settings_version_reaches_real_pi_parameter_builder(self):
        import pi_restore
        _, args = self.prepare()
        invoke = self.ext.invoke
        launches = []
        def launched(ext, params, **kwargs):
            launches.append(copy.deepcopy(params))
            native = copy.deepcopy(self.base.agent)
            native.update(id='r3', available=True)
            native['data']['agent']['state'] = 'idle'
            self.ext.resources['r3'] = native
            return {'host': 'r4', 'agent': 'r3'}
        def edited(name, payload):
            if name == 'pi.restore':
                entry = self.ext.entries['doc/settings/pi']
                entry['version'] += 1  # after guarded placement, immediately before the real builder
                entry['value']['runtimes'][0]['argv'][0] = 'pi2'
                return pi_restore.restore(SimpleNamespace(ext=self.ext), payload)
            return invoke(name, payload)
        self.ext.invoke = edited
        with mock.patch('pi_restore.launch', side_effect=launched), mock.patch(
                'pi_testing.rpc_testing_launch', side_effect=lambda ext, extensions, launcher, default, env: ([], env)), mock.patch(
                'pi_restore.resume_parameters', wraps=pi_restore.resume_parameters) as builder:
            result = self.policy.reopen_confirm(args)
        builder.assert_called_once()
        self.assertEqual(builder.call_args.kwargs.get('settings_version'), 6824)
        self.assertEqual(launches, [], 'a later same-name runtime definition must never launch')
        self.assertNotEqual(result['state'], 'resumed')
        self.assertTrue(self.attempts.get(self.view)['reopen_token'])

    def test_cancel_does_not_claim_or_spawn_and_cancelled_token_cannot_confirm(self):
        _, args = self.prepare()
        self.policy.reopen_cancel(args)
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.attempts.rows)
        self.assertFalse(self.base.launches)

    def test_only_owner_can_prepare_confirm_or_cancel(self):
        _, args = self.prepare()
        self.ext.actor = 'p:worker'
        for method, payload in ((self.policy.reopen, {'view': self.view}),
                                (self.policy.reopen_confirm, args),
                                (self.policy.reopen_cancel, args)):
            with self.assertRaises(VqroError):
                method(payload)
        self.assertFalse(self.base.launches)
        self.assertFalse(self.attempts.rows)

    def test_fresh_owner_revocation_wins_even_if_extension_owner_cache_is_stale(self):
        _, args = self.prepare()
        self.ext.entries['doc/principals/owner'] = {'version': 4, 'value': 'p:other'}
        self.assertEqual(self.ext.owner(), 'p:owner')  # deliberately stale fixture cache
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertFalse(self.attempts.rows)

    def test_owner_revision_change_during_claim_ack_blocks_the_workspace_transaction(self):
        _, args = self.prepare()
        put = self.attempts.put
        def revoke(key, value):
            put(key, value)
            self.ext.entries['doc/principals/owner'] = {'version': 4, 'value': 'p:other'}
        self.attempts.put = revoke
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertNotIn('view/' + self.view, self.ext.entries)

    def test_picker_lists_missing_saved_pi_without_native_effect(self):
        reply = self.policy.reopen({})
        panel = self.ext.published[-1][1]
        self.assertIn(self.view, str(panel))
        self.assertIn('popup', reply['client'])
        self.assertFalse(self.base.launches)

    def test_live_or_unavailable_matching_managed_agent_refuses(self):
        for available in (True, False):
            with self.subTest(available=available):
                row = copy.deepcopy(self.base.agent)
                row.update(id='r9', available=available)
                self.ext.resources['r9'] = row
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertFalse(self.base.launches)

    def test_same_file_different_uuid_is_still_a_managed_holder(self):
        row = copy.deepcopy(self.base.agent)
        row['id'] = 'r9'
        row['data']['agent']['session']['id'] = 'different'
        self.ext.resources['r9'] = row
        with self.assertRaises(VqroError):
            self.prepare()
        self.assertFalse(self.base.launches)

    def test_holder_appearing_after_confirmation_preview_refuses(self):
        _, args = self.prepare()
        self.ext.resources['r9'] = dict(copy.deepcopy(self.base.agent), id='r9')
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)

    def test_stale_record_version_even_equal_value_refuses(self):
        _, args = self.prepare()
        self.ext.entries[self.key]['version'] += 1
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertNotIn('view/' + self.view, self.ext.entries)

    def test_view_created_after_preview_is_preserved(self):
        _, args = self.prepare()
        current = {'kind': 'panel', 'owner': 'other', 'items': [{'text': 'new work'}]}
        self.ext.entries['view/' + self.view] = {'value': current, 'version': 7}
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertEqual(self.ext.value('view/' + self.view), current)
        self.assertFalse(self.base.launches)

    def test_epoch_change_invalidates_preview(self):
        _, args = self.prepare()
        self.ext.epoch = 'new-core'
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)

    def test_owner_reopen_does_not_override_a_still_retained_host(self):
        self.ext.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'provider': 'fake',
            'state': 'finished', 'exit': {'reason': 'exited'}, 'available': True,
            'stale': False, 'provider_generation': 1}
        with self.assertRaises(VqroError):
            self.prepare()  # Existing reopen custody is stricter than automatic restart-end eligibility.
        self.assertFalse(self.base.launches)
        self.assertFalse(self.base.resumes)

    def test_confirm_reuses_driver_preserves_config_testing_and_leaves_confirmed_unpause(self):
        _, args = self.prepare()
        self.policy.reopen_confirm(args)
        self.assertEqual(len(self.base.launches), 1)
        saved = self.ext.value(self.key)
        self.assertEqual(saved['configuration'], self.record['configuration'])
        self.assertIs(saved['testing_enabled'], True)
        self.assertEqual(saved['account_observation'], self.record['account_observation'])
        self.assertEqual(saved['principal'], 'p:original')
        self.assertEqual(saved['session']['id'], self.record['session']['id'])
        self.assertEqual(saved['resource'], 'r3')
        self.assertEqual(self.attempts.get(self.view)['state'], 'resumed')
        self.assertFalse(self.base.resumes)
        self.policy.unpause({'view': self.view})
        self.assertTrue(self.base.resumes)
        self.assertFalse(any(name == 'agent.send' for name, _ in self.base.invokes))

    def test_no_managed_pause_grant_retains_confirmed_default_denied_normal_unpause(self):
        self.base.pause_granted = False
        _, args = self.prepare()
        self.policy.reopen_confirm(args)
        marker = self.attempts.get(self.view)
        self.assertIs(marker['confirmed_restore'], True)
        self.assertEqual(marker['resource'], 'r3')
        self.assertNotIn('r3', self.base.scope_gates)  # no fabricated pause receipt/grant
        self.assertFalse(self.base.resumes)
        self.policy.unpause({'view': self.view})
        self.assertTrue(self.base.resumes)
        self.assertIs(self.ext.value(self.key)['testing_enabled'], True)
        self.assertEqual(self.ext.value(self.key)['configuration'], 'Pi')

    def test_second_preview_cannot_replay_same_record_version(self):
        _, first = self.prepare()
        _, second = self.prepare()
        self.policy.reopen_confirm(second)
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(first)
        self.assertEqual(len(self.base.launches), 1)

    def test_unknown_protected_claim_ack_halts_before_native_and_survives_policy_restart(self):
        _, args = self.prepare()
        put = self.attempts.put
        def lost(key, value):
            put(key, value)
            raise VqroError('ACK lost', 'timeout')
        self.attempts.put = lost
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertNotIn('view/' + self.view, self.ext.entries)
        self.attempts.put = put
        replacement = Restore(self.ext, self.attempts, asynchronous=False)
        with self.assertRaises(VqroError):
            replacement.reopen({'view': self.view})
        self.assertFalse(self.base.launches)

    def test_prior_attempt_never_cleared_or_upgraded_by_owner_confirmation(self):
        for state in ('unknown', 'retry_dispatched', 'superseded', 'resumed'):
            with self.subTest(state=state):
                prior = {'epoch': 'old-core', 'state': state, 'source': 'r2'}
                self.attempts.put(self.view, prior)
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertEqual(self.attempts.get(self.view), prior)
                self.assertFalse(self.base.launches)

    def test_unavailable_provider_and_unknown_account_do_not_admit(self):
        for field in ('provider', 'account'):
            with self.subTest(field=field):
                self.setUp()
                if field == 'provider':
                    self.ext.providers['fake']['synced'] = False
                else:
                    self.ext.entries[self.key]['value']['account_unknown'] = True
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertFalse(self.base.launches)

    def test_delayed_old_view_event_cannot_downgrade_acknowledged_restore_record(self):
        _, args = self.prepare()
        self.policy.reopen_confirm(args)
        saved = copy.deepcopy(self.ext.entries[self.key])
        binding = copy.deepcopy(self.ext.entries['view/' + self.view])
        old = copy.deepcopy(binding)
        old['value']['resource'] = 'r2'
        old['version'] -= 1
        self.ext.entries['view/' + self.view] = old  # late pre-bind notification
        call = self.ext.call
        def authoritative(name, payload):
            if name == 'workspace.get' and payload['key'] == 'view/' + self.view:
                return copy.deepcopy(binding)
            return call(name, payload)
        self.ext.call = authoritative
        writes = len(self.ext.writes)
        followed = self.policy.follow_binding(self.view, saved['value'], old)
        self.assertEqual(followed, saved['value'])
        self.assertEqual(self.ext.entries[self.key], saved)
        self.assertEqual(len(self.ext.writes), writes)
        self.assertEqual(self.ext.value(self.key)['configuration'], 'Pi')
        self.assertIs(self.ext.value(self.key)['testing_enabled'], True)

    def test_existing_normal_restore_without_reopen_rejects_delayed_cached_binding(self):
        self.policy.menu(self.view, True)
        panel = {'kind': 'panel', 'owner': 'agents', 'resource': 'r2',
                 'agent_binding': True, 'publication_paused': True}
        self.ext.entries['view/' + self.view] = {'version': 8, 'value': panel}
        self.policy.restore_view(self.view, self.record, 10025, self.ext.entries['view/' + self.view],
                                 {'epoch': self.ext.epoch}, set())
        self.assertEqual(self.attempts.get(self.view)['state'], 'resumed')
        saved = copy.deepcopy(self.ext.entries[self.key])
        current = copy.deepcopy(self.ext.entries['view/' + self.view])
        stale = {'version': 8, 'value': panel}
        self.ext.entries['view/' + self.view] = stale
        call = self.ext.call
        def authoritative(name, payload):
            if name == 'workspace.get' and payload['key'] == 'view/' + self.view:
                return copy.deepcopy(current)
            return call(name, payload)
        self.ext.call = authoritative
        self.assertEqual(self.policy.follow_binding(self.view, saved['value'], stale), saved['value'])
        self.assertEqual(self.ext.entries[self.key], saved)
        self.assertEqual(self.ext.value(self.key)['configuration'], 'Pi')
        self.assertIs(self.ext.value(self.key)['testing_enabled'], True)
        self.assertFalse(any(key.startswith('reopen/') for key in self.attempts.rows))

    def test_delayed_old_record_event_cannot_replace_a_newer_core_record(self):
        _, args = self.prepare()
        self.policy.reopen_confirm(args)
        saved = copy.deepcopy(self.ext.entries[self.key])
        binding = copy.deepcopy(self.ext.entries['view/' + self.view])
        self.ext.entries[self.key] = {'version': 10025, 'value': copy.deepcopy(self.record)}
        call = self.ext.call
        def authoritative(name, payload):
            if name == 'workspace.get' and payload['key'] == self.key:
                return copy.deepcopy(saved)
            return call(name, payload)
        self.ext.call = authoritative
        writes = len(self.ext.writes)
        self.assertEqual(self.policy.follow_binding(self.view, self.record, binding), self.record)
        self.assertEqual(len(self.ext.writes), writes)

    def test_follow_binding_record_write_is_fenced_to_the_same_view_version(self):
        # A genuinely current human retarget can be followed, but not if a newer
        # binding wins after the read cut and before the descriptor transaction.
        panel = {'kind': 'panel', 'owner': 'agents', 'resource': 'r9', 'agent_binding': True}
        self.ext.entries['view/' + self.view] = {'version': 8, 'value': panel}
        apply = self.ext.apply
        def changed(ops, note, **kwargs):
            if any(op['key'] == self.key for op in ops):
                self.ext.entries['view/' + self.view]['version'] += 1
            return apply(ops, note, **kwargs)
        self.ext.apply = changed
        with self.assertRaises(VqroError):
            self.policy.follow_binding(self.view, self.record, self.ext.entries['view/' + self.view])
        self.assertEqual(self.ext.version(self.key), 10025)

    def test_view_and_new_tab_are_atomic_against_real_agents_stale_panel_pruner(self):
        from agents import Agents
        publisher = object.__new__(Agents)
        publisher.ext, publisher.lock = self.ext, threading.RLock()
        publisher.signature = 'fixture'
        publisher.current_signature = lambda: 'fixture'
        publisher.declarations = lambda: {}
        publisher.publish = lambda *args: None
        apply = self.ext.apply
        def pruned(ops, note, **kwargs):
            answer = apply(ops, note, **kwargs)
            if any(op['key'] == 'view/' + self.view and op['op'] == 'set' for op in ops):
                publisher.refresh(prune_views=True)
            return answer
        self.ext.apply = pruned
        _, args = self.prepare()
        result = self.policy.reopen_confirm(args)
        self.assertEqual(result['state'], 'resumed', result)
        self.assertEqual(len(self.base.launches), 1)
        self.assertIn(self.view, str(self.ext.value('layout/main')))
        self.assertIn('existing', str(self.ext.value('layout/main')))

    def test_placement_read_fence_is_not_silently_ignored_for_an_existing_popup(self):
        from vqro_placement import place
        with self.assertRaises(VqroError):
            place(self.ext, 'existing', 'Existing', None, {'placement': {'where': 'popup'}},
                  preconditions=[{'key': 'doc/principals/owner', 'expect': 99}])

    def test_layout_change_after_preview_refuses_before_any_native_launch(self):
        _, args = self.prepare()
        self.ext.entries['layout/main']['version'] += 1
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)

    def test_real_agents_declaration_fallback_does_not_supersede_our_new_paused_binding(self):
        from agents import Agents
        publisher = object.__new__(Agents)
        publisher.ext = self.ext
        apply = self.ext.apply
        def published(ops, note, **kwargs):
            answer = apply(ops, note, **kwargs)
            key = 'view/' + self.view
            current = self.ext.value(key)
            if current and not self.base.launches:
                canonical = publisher.declaration_fallback(key, current)
                if canonical != current:
                    apply([{'op': 'set', 'key': key, 'value': canonical,
                            'expect': self.ext.version(key)}], 'real Agents declaration arrives before RPC continuation')
            return answer
        self.ext.apply = published
        _, args = self.prepare()
        result = self.policy.reopen_confirm(args)
        self.assertEqual(result['state'], 'resumed', result)
        self.assertEqual(len(self.base.launches), 1)

    def test_production_handoff_uses_managed_thread_without_owner_callback(self):
        self.policy.asynchronous = True
        main_thread = threading.get_ident()
        self.ext.caller = lambda: {'principal': 'p:owner'} if threading.get_ident() == main_thread else None
        finished = threading.Event()
        seen = []
        worker = self.policy.reopen_worker
        invoke = self.ext.invoke
        def record(name, payload):
            if name == 'pi.restore':
                seen.append((threading.get_ident(), self.ext.caller()))
            return invoke(name, payload)
        self.ext.invoke = record
        def wrapped(*args):
            try:
                return worker(*args)
            finally:
                finished.set()
        self.policy.reopen_worker = wrapped
        _, args = self.prepare()
        answer = self.policy.reopen_confirm(args)
        self.assertEqual(answer['state'], 'starting')
        self.assertTrue(finished.wait(5))
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0][0], main_thread)
        self.assertIsNone(seen[0][1])
        self.assertEqual(self.attempts.get(self.view)['state'], 'resumed')

    def test_owner_revocation_after_handoff_prevents_managed_native_dispatch(self):
        self.policy.asynchronous = True
        main_thread = threading.get_ident()
        self.ext.caller = lambda: {'principal': 'p:owner'} if threading.get_ident() == main_thread else None
        ready, proceed, finished = threading.Event(), threading.Event(), threading.Event()
        worker = self.policy.reopen_worker
        def wrapped(*args):
            ready.set()
            try:
                self.assertTrue(proceed.wait(5))
                return worker(*args)
            finally:
                finished.set()
        self.policy.reopen_worker = wrapped
        _, args = self.prepare()
        self.policy.reopen_confirm(args)
        self.assertTrue(ready.wait(5))
        self.ext.entries['doc/principals/owner'] = {'version': 4, 'value': 'p:other'}
        proceed.set()
        self.assertTrue(finished.wait(5))
        self.assertFalse(self.base.launches)
        self.assertTrue(self.attempts.get(self.view)['reopen_token'])

    def test_unknown_native_ack_cannot_be_released_by_new_epoch_record_version_or_superseded_view(self):
        _, args = self.prepare()
        invoke = self.ext.invoke
        def lost(name, payload):
            if name == 'pi.restore':
                self.base.launches.append(copy.deepcopy(payload))
                raise VqroError('Native reply lost', 'timeout')
            return invoke(name, payload)
        self.ext.invoke = lost
        self.policy.reopen_confirm(args)
        self.assertEqual(len(self.base.launches), 1)
        self.assertTrue(self.attempts.get(self.view)['reopen_token'])
        self.ext.entries.pop('view/' + self.view)
        self.policy.superseded(self.view, self.record, self.ext.epoch)
        self.ext.entries[self.key]['version'] += 1
        self.ext.epoch = 'next-core'
        self.ext.entries['view/' + self.view] = {'version': 18, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'r2'}}
        replacement = Restore(self.ext, self.attempts, asynchronous=False)
        replacement.restore_view(self.view, self.record, self.ext.version(self.key),
            self.ext.entries['view/' + self.view], {'epoch': self.ext.epoch}, set())
        self.assertEqual(len(self.base.launches), 1)
        with self.assertRaises(VqroError):
            replacement.reopen({'view': self.view})

    def test_unknown_view_creation_ack_keeps_native_unstarted_and_fenced(self):
        _, args = self.prepare()
        apply = self.ext.apply
        def lost(ops, note, **kwargs):
            answer = apply(ops, note, **kwargs)
            if any(op['key'] == 'view/' + self.view for op in ops):
                raise VqroError('View commit reply lost', 'timeout')
            return answer
        self.ext.apply = lost
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertTrue(self.attempts.get(self.view)['reopen_token'])

    def test_semantic_file_or_force_overrides_are_not_accepted(self):
        with self.assertRaises(VqroError):
            self.policy.reopen({'view': self.view, 'file': '/other/session'})
        _, args = self.prepare()
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(dict(args, force=True))
        self.assertFalse(self.base.launches)

    def test_changed_runtime_definition_after_preview_refuses(self):
        _, args = self.prepare()
        self.ext.entries['doc/settings/pi']['version'] += 1
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)

    def test_declared_terminal_holding_file_also_refuses(self):
        self.ext.resources['r9'] = {'id': 'r9', 'kind': 'terminal', 'state': 'live', 'available': False}
        self.ext.entries['doc/agents/terminals/r9'] = {'version': 3, 'value': {
            'session': copy.deepcopy(self.record['session'])}}
        with self.assertRaises(VqroError):
            self.prepare()
        self.assertFalse(self.base.launches)

    def test_invalid_or_non_pi_descriptor_is_not_file_import(self):
        for field, value in (('runtime', 'codex'), ('configuration', None), ('principal', None)):
            with self.subTest(field=field):
                self.setUp()
                self.ext.entries[self.key]['value'][field] = value
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertFalse(self.base.launches)


if __name__ == '__main__':
    unittest.main()
