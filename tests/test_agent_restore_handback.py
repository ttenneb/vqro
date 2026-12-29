"""Reconnect presentation recovery only; no native runtime, input or gate effects."""
import copy
import os
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(os.environ.get(
    'VQRO_TEST_EXTENSIONS_DIR', pathlib.Path(__file__).resolve().parents[1] / 'extensions'))))
from agent_restore import PREFIX, MENU_PREFIX, Restore, record_launch
from vqro_ext import VqroError
from test_agent_restore import Fake, MemoryAttempts


class OriginalReconnect(unittest.TestCase):
    def setUp(self):
        self.view = 'agents-r134'
        self.ext = Fake()
        self.ext.entries = {'view/' + self.view: {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'r134', 'agent_binding': True}}}
        self.agent = {'id': 'r134', 'host': 'r133', 'kind': 'agent', 'state': 'live',
                      'available': True, 'name': 'Pi r134', 'data': {'agent': {
                          'session': {'id': 'native-original', 'native': {'file': '/native/saved'}}}}}
        self.ext.resources = {'r134': self.agent, 'r133': {
            'id': 'r133', 'kind': 'terminal', 'state': 'live', 'provider': 'fake'}}
        record_launch(self.ext, self.agent, self.view, 'pi')
        self.record = copy.deepcopy(self.ext.value(PREFIX + self.view))
        self.attempts = MemoryAttempts()
        self.calls = []
        self.ext.invoke = self.invoke
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.ext.resources.pop('r134')
        self.policy.notice(self.view, self.record, 'Original bridge disconnected')
        self.calls.clear()
        self.ext.published.clear()
        self.ext.writes.clear()

    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        if name != 'agents.bind':
            raise AssertionError('hand-back must not launch/input/grant/pause/focus: ' + name)
        key = 'view/' + args['view']
        value = copy.deepcopy(self.ext.value(key))
        if args.get('resource') is None:
            value['publication_paused'] = True
        else:
            value.update(resource=args['resource'], publication_paused=False, agent_binding=True,
                         agent_notice=args.get('notice_items', []))
        self.ext.apply([{'op': 'set', 'key': key, 'expect': args['expect'], 'value': value}], 'fake agents bind')
        return {'bound': args.get('resource') is not None, 'version': self.ext.version(key)}

    def reconnect(self):
        self.ext.resources['r134'] = self.agent

    def assert_stays(self):
        self.assertTrue(self.ext.value('view/' + self.view)['publication_paused'])
        self.assertFalse(self.calls)
        self.assertFalse(self.ext.published)
        self.assertFalse(self.ext.effects)

    def test_r134_original_reconnect_ends_card_and_returns_same_pane_without_unpause(self):
        self.reconnect()
        self.policy.reconcile()
        value = self.ext.value('view/' + self.view)
        self.assertFalse(value['publication_paused'])
        self.assertEqual(value['resource'], 'r134')
        self.assertNotIn(self.view, self.policy.cards)
        self.assertIsNone(self.ext.value(MENU_PREFIX + self.view))
        self.assertIn('reconnected; nothing to restore', value['agent_notice'][0]['text'])
        self.assertEqual(self.ext.published, [(self.view, None)])
        self.assertEqual([name for name, _ in self.calls], ['agents.bind'])
        self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'done')
        self.assertEqual(self.ext.value(PREFIX + self.view), self.record)
        self.policy.reconcile()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.ext.effects)

    def test_real_agents_publisher_adopts_only_after_restore_releases_card(self):
        from agents import Agents
        from agent_fixture import FakeCore
        self.reconnect()
        core = FakeCore()
        core.add_agent()
        core.entries, core.resources = self.ext.entries, self.ext.resources
        owners = {self.view: 'agent-restore'}
        publications = []
        def publish(author, view, content):
            if owners.get(view) not in (None, author):
                raise VqroError('another author owns live content', 'conflict')
            if content is None:
                owners.pop(view, None)
            else:
                owners[view] = author
            publications.append((author, view, content))
        core.publish = lambda view, content: publish('agents', view, content)
        controller = Agents(core)
        self.ext.publish = lambda view, content: publish('agent-restore', view, content)
        self.ext.invoke = lambda name, args: controller.bind(args) if name == 'agents.bind' else self.invoke(name, args)
        self.policy.reconcile()
        self.assertEqual(owners[self.view], 'agents')
        release = next(index for index, item in enumerate(publications)
                       if item == ('agent-restore', self.view, None))
        adopted = next(index for index, (author, view, content) in enumerate(publications)
                       if index > release and author == 'agents' and view == self.view and content is not None)
        self.assertLess(release, adopted)
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])

    def test_reconnect_survives_restore_extension_restart(self):
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.reconnect()
        self.policy.reconcile()
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])

    def test_presentation_only_reservation_is_not_a_launch_claim(self):
        self.attempts.put(self.view, {'epoch': self.ext.epoch,
            'binding_version': self.ext.version('view/' + self.view),
            'reason': 'Session already reserved; use Start fresh.'})
        self.reconnect()
        self.policy.reconcile()
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])

    def test_launch_claim_or_confirmed_restore_never_hands_back(self):
        for extra in ({'source': 'r134', 'reason': 'Restore attempted; no automatic replay.'},
                      {'state': 'resumed'}, {'confirmed_restore': True},
                      {'source': 'r134', 'epoch': 'older-core'}, {'state': 'unpaused'},
                      {'state': 'unknown'}, {'pause_receipt': 'known-pause'}, {'future_marker': True}):
            with self.subTest(extra=extra):
                self.setUp()
                self.attempts.put(self.view, {'epoch': self.ext.epoch, **extra})
                self.reconnect()
                self.policy.reconcile()
                self.assert_stays()

    def test_different_resource_and_host_same_native_session_is_not_original(self):
        self.ext.resources['r201'] = dict(copy.deepcopy(self.agent), id='r201', host='r200')
        self.policy.reconcile()
        self.assert_stays()

    def test_different_resource_even_same_recorded_host_is_running_elsewhere(self):
        self.ext.resources['r201'] = dict(copy.deepcopy(self.agent), id='r201')
        self.policy.reconcile()
        self.assert_stays()

    def test_native_ended_original_is_not_live_even_if_endpoint_is_connected(self):
        self.agent['data']['agent']['lifecycle'] = 'ended'
        self.reconnect()
        self.policy.reconcile()
        self.assert_stays()

    def test_unknown_bind_ack_is_reconciled_from_fresh_binding_not_replayed(self):
        self.reconnect()
        invoke = self.ext.invoke
        def lost_ack(name, args):
            result = invoke(name, args)
            raise VqroError('ACK lost', 'indeterminate')
        self.ext.invoke = lost_ack
        self.policy.reconcile()
        self.assertIsNone(self.attempts.get(self.view))
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])
        self.ext.invoke = invoke
        self.policy.reconcile()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'done')
        self.assertIsNone(self.ext.value(MENU_PREFIX + self.view))

    def test_ended_or_unavailable_original_stays_paused(self):
        for state, available in [('finished', True), ('live', False)]:
            with self.subTest(state=state, available=available):
                self.setUp()
                self.agent.update(state=state, available=available)
                self.reconnect()
                self.policy.reconcile()
                self.assert_stays()

    def test_changed_native_session_never_becomes_original_after_repeated_refresh(self):
        self.agent['data']['agent']['session']['id'] = 'different-native-session'
        self.reconnect()
        self.policy.reconcile()
        self.policy.reconcile()
        self.assert_stays()
        self.assertEqual(self.ext.value(PREFIX + self.view)['session']['id'], 'native-original')

    def test_new_launch_claim_during_fresh_resource_read_prevents_release(self):
        self.reconnect()
        old_call = self.ext.call
        def call(name, args):
            if name == 'resource.list':
                self.attempts.put(self.view, {'epoch': self.ext.epoch, 'source': 'r134'})
            return old_call(name, args)
        self.ext.call = call
        self.policy.reconcile()
        self.assert_stays()

    def test_human_rebind_during_resource_read_is_not_overwritten(self):
        self.reconnect()
        old_call = self.ext.call
        def call(name, args):
            if name == 'resource.list':
                key = 'view/' + self.view
                value = dict(self.ext.value(key), resource='r201', publication_paused=False)
                self.ext.apply([{'op': 'set', 'key': key, 'value': value}], 'human rebind')
            return old_call(name, args)
        self.ext.call = call
        self.policy.reconcile()
        self.assertFalse(self.calls)
        self.assertFalse(self.ext.published)
        self.assertEqual(self.ext.value('view/' + self.view)['resource'], 'r201')

    def test_changed_record_during_resource_read_is_not_used_for_handback(self):
        self.reconnect()
        old_call = self.ext.call
        def call(name, args):
            if name == 'resource.list':
                key = PREFIX + self.view
                value = dict(self.ext.value(key), session={'id': 'human-selected-other'})
                self.ext.apply([{'op': 'set', 'key': key, 'value': value}], 'changed record')
            return old_call(name, args)
        self.ext.call = call
        self.policy.reconcile()
        self.assert_stays()
        self.assertEqual(self.ext.value(PREFIX + self.view)['session']['id'], 'human-selected-other')

    def stale_cache_fixture(self, outcome):
        # Fresh core RPC has the live original while the event cache still misses it.
        old_call, old_invoke = self.ext.call, self.ext.invoke
        launches = []
        def call(name, args):
            if name == 'resource.list' and args.get('id') == 'r134':
                return {'resources': [copy.deepcopy(self.agent)]}
            return old_call(name, args)
        def invoke(name, args):
            if name == 'coord.status': return {'state': 'ready'}
            if name == 'coord.scope' and args == {'action': 'inspect', 'scope': 'workspace'}:
                return {'expect': {'control_epoch': self.ext.epoch + ':owner'}}
            if name == 'coord.inbox.window': return {'epoch': 'private-window'}
            if name == 'pi.restore':
                launches.append(copy.deepcopy(args))
                return {'outcome': 'refused', 'reason': 'already running'}
            if name == 'agents.bind' and args.get('resource') == 'r134':
                if outcome == 'unknown':
                    old_invoke(name, args)
                    raise VqroError('ACK lost', 'indeterminate')
                raise VqroError('CAS changed', 'conflict')
            return old_invoke(name, args)
        self.ext.call, self.ext.invoke = call, invoke
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'done': True}}
        return launches

    def test_fresh_live_missing_cache_unknown_bind_never_launches_in_first_or_later_epoch(self):
        launches = self.stale_cache_fixture('unknown')
        self.policy.reconcile()
        self.assertEqual(launches, [])
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])
        self.assertEqual(len([args for name, args in self.calls if name == 'agents.bind']), 1)
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.policy.reconcile()
        self.ext.epoch = 'another-core'
        self.ext.live['restore.pass']['data']['epoch'] = self.ext.epoch
        self.policy.reconcile()
        self.assertEqual(launches, [])
        self.assertEqual(len([args for name, args in self.calls if name == 'agents.bind']), 1)

    def test_fresh_live_missing_cache_bind_conflict_remains_pending_without_rebind(self):
        launches = self.stale_cache_fixture('conflict')
        self.policy.reconcile()
        self.policy.reconcile()
        self.assertEqual(launches, [])
        self.assertTrue(self.ext.value('view/' + self.view)['publication_paused'])
        self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'pending')
        self.assertFalse(self.calls)  # conflict stub never applies; no notice(None) reclaim either

    def test_final_rpc_claim_or_epoch_change_never_binds_or_overwrites_launch_receipt(self):
        for mutation in ('claim', 'epoch'):
            with self.subTest(mutation=mutation):
                self.setUp()
                self.reconnect()
                call = self.ext.call
                reads = [0]
                def changed(name, args):
                    result = call(name, args)
                    if name == 'workspace.get' and args.get('key') == 'view/' + self.view:
                        reads[0] += 1
                        if reads[0] == 2:
                            if mutation == 'claim':
                                self.attempts.put(self.view, {'epoch': self.ext.epoch, 'source': 'r134'})
                            else:
                                self.ext.epoch = 'new-core'
                    return result
                self.ext.call = changed
                self.policy.reconcile()
                self.assertFalse(self.calls)
                self.assertFalse(self.ext.published)
                if mutation == 'claim':
                    self.assertEqual(self.attempts.get(self.view)['source'], 'r134')

    def test_claim_or_epoch_during_bind_ack_keeps_independent_pending_receipt(self):
        for mutation in ('claim', 'epoch'):
            with self.subTest(mutation=mutation):
                self.setUp()
                self.reconnect()
                invoke = self.ext.invoke
                marker = {'epoch': self.ext.epoch, 'source': 'r134', 'state': 'claimed'}
                def changed(name, args):
                    result = invoke(name, args)
                    if mutation == 'claim':
                        self.attempts.put(self.view, marker)
                    else:
                        self.ext.epoch = 'next-core'
                    return result
                self.ext.invoke = changed
                self.policy.reconcile()
                self.assertIn(self.view, self.policy.cards)
                self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'pending')
                if mutation == 'claim':
                    self.assertEqual(self.attempts.get(self.view), marker)

    def test_successful_handback_keeps_fresh_account_observation_with_missing_cache(self):
        self.agent['data']['agent']['account'] = {'id': 'changed-account', 'native_provider': 'native-provider'}
        call = self.ext.call
        def fresh(name, args):
            if name == 'resource.list' and args.get('id') == 'r134':
                return {'resources': [copy.deepcopy(self.agent)]}
            return call(name, args)
        self.ext.call = fresh
        self.policy.reconcile()
        record = self.ext.value(PREFIX + self.view)
        self.assertTrue(record['account_unknown'])
        self.assertEqual(record['account_observation']['account']['id'], 'changed-account')
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])

    def test_pending_fence_only_clears_on_fresh_absent_or_ended_proof(self):
        launches = self.stale_cache_fixture('conflict')
        self.policy.reconcile()
        self.assertEqual(launches, [])
        self.agent['available'] = False
        self.policy.reconcile()
        self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'pending')
        self.agent['state'] = 'finished'
        self.policy.reconcile()
        self.assertFalse(self.attempts.get('handback/' + self.view))

    def test_pending_survives_failed_malformed_or_different_session_fresh_inventory(self):
        self.stale_cache_fixture('conflict')
        self.policy.reconcile()
        call = self.ext.call
        for result in (None, {'resources': None}, {'resources': [{'id': 'r134', 'state': 'live',
                           'data': {'agent': {'lifecycle': 'ended', 'session': {'id': 'other-native'}}}}]}):
            def unavailable(name, args):
                if name == 'resource.list': return result
                return call(name, args)
            self.ext.call = unavailable
            self.policy.reconcile()
            self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'pending')
        def failed(name, args):
            if name == 'resource.list': raise VqroError('read unconfirmed', 'indeterminate')
            return call(name, args)
        self.ext.call = failed
        self.policy.reconcile()
        self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'pending')

    def test_pending_clears_only_on_authoritative_host_absence_not_fresh_sdk_absence(self):
        self.stale_cache_fixture('conflict')
        self.policy.reconcile()
        call = self.ext.call
        def absent(name, args):
            if name == 'resource.list': return {'resources': []}
            return call(name, args)
        self.ext.call = absent
        self.policy.reconcile()
        self.assertEqual((self.attempts.get('handback/' + self.view) or {}).get('state'), 'pending',
                         'fresh resource.list==[] does not prove the still-live original host ended')
        self.ext.resources.pop('r133')  # recorded backend is positively connected+synced
        self.policy.reconcile()
        self.assertFalse(self.attempts.get('handback/' + self.view))
        self.assertFalse(self.policy.handback_fenced(self.view, self.record))

    def test_completed_active_pane_tracks_new_native_session_again(self):
        self.reconnect()
        self.policy.reconcile()
        self.agent['data']['agent']['session']['id'] = 'new-native-session'
        self.policy.reconcile()
        self.assertEqual(self.ext.value(PREFIX + self.view)['session']['id'], 'new-native-session')
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])
        self.assertEqual(len(self.calls), 1)

    def test_done_after_new_session_still_blocks_restore_with_missing_cache_in_new_epoch(self):
        launches = self.stale_cache_fixture('unknown')
        self.policy.reconcile()
        self.policy.reconcile()  # fresh active binding confirms lost ACK, completion retires freeze
        self.ext.resources['r134'] = self.agent
        self.agent['data']['agent']['session']['id'] = 'new-native-session'
        self.policy.reconcile()
        self.assertEqual(self.ext.value(PREFIX + self.view)['session']['id'], 'new-native-session')
        self.ext.resources.pop('r134')
        self.ext.epoch = 'new-core-after-completion'
        self.ext.live['restore.pass']['data']['epoch'] = self.ext.epoch
        self.policy.reconcile()
        self.assertEqual(launches, [])
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])
        self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'done')

    def test_account_update_uses_changed_fresh_record_body_not_old_cached_body(self):
        self.reconnect()
        self.agent['data']['agent']['account'] = {'id': 'changed-account', 'native_provider': 'native-provider'}
        old_call = self.ext.call
        reads = [0]
        def changed(name, args):
            if name == 'workspace.get' and args.get('key') == PREFIX + self.view:
                reads[0] += 1
                if reads[0] == 2:
                    key = PREFIX + self.view
                    value = dict(self.ext.value(key), title='newer human title', session={'id': 'human-kept-session'})
                    self.ext.apply([{'op': 'set', 'key': key, 'value': value}], 'human changed record')
            return old_call(name, args)
        self.ext.call = changed
        self.policy.reconcile()
        record = self.ext.value(PREFIX + self.view)
        self.assertEqual(record['title'], 'newer human title')
        self.assertEqual(record['session']['id'], 'human-kept-session')
        self.assertTrue(record['account_unknown'])

    def test_account_observation_conflict_rereads_current_body_before_retry(self):
        self.reconnect()
        self.agent['data']['agent']['account'] = {'id': 'changed-account', 'native_provider': 'native-provider'}
        old_apply = self.ext.apply
        conflicted = [False]
        def changed(ops, note):
            if note == 'agent-restore: launch/session changed' and not conflicted[0]:
                conflicted[0] = True
                key = PREFIX + self.view
                old_apply([{'op': 'set', 'key': key, 'value': dict(self.ext.value(key), title='newer at CAS')}], 'human race')
            return old_apply(ops, note)
        self.ext.apply = changed
        self.policy.reconcile()
        self.assertTrue(conflicted[0])
        record = self.ext.value(PREFIX + self.view)
        self.assertEqual(record['title'], 'newer at CAS')
        self.assertTrue(record['account_unknown'])

    def test_clear_ack_epoch_claim_record_or_live_cut_change_never_retires_fence(self):
        for mutation in ('epoch', 'claim', 'record', 'live'):
            for lost in (False, True):
                with self.subTest(mutation=mutation, lost=lost):
                    self.setUp()
                    self.ext.resources.pop('r133')  # positive backend-end cut before racing its clear ACK
                    key = 'handback/' + self.view
                    self.attempts.put(key, {'epoch': self.ext.epoch, 'resource': 'r134',
                                           'session': 'native-original', 'state': 'pending'})
                    self.policy.handbacks[self.view] = ('r134', 'native-original')
                    put = self.attempts.put
                    def changed(k, value):
                        put(k, value)
                        if k == key and value == {}:
                            if mutation == 'epoch': self.ext.epoch = 'new-core'
                            if mutation == 'claim': put(self.view, {'epoch': self.ext.epoch, 'source': 'r134'})
                            if mutation == 'record':
                                self.ext.apply([{'op': 'set', 'key': PREFIX + self.view,
                                    'value': dict(self.record, title='newer at clear ACK')}], 'human updated record')
                            if mutation == 'live': self.reconnect()
                            if lost: raise VqroError('clear committed; ACK unknown', 'indeterminate')
                    self.attempts.put = changed
                    deferred, _ = self.policy.hand_back_original(self.view, copy.deepcopy(self.record),
                                                                  copy.deepcopy(self.ext.entries['view/' + self.view]))
                    self.assertTrue(deferred)
                    self.assertTrue(self.policy.handback_fenced(self.view, self.record))
                    self.assertFalse(self.calls)

    def test_done_clear_epoch_cut_keeps_dispatch_safety_without_freezing_active_new_session(self):
        self.reconnect()
        self.policy.reconcile()
        self.ext.resources.pop('r134')
        self.ext.resources.pop('r133')  # authoritative old-host absence, not just missing registration
        put = self.attempts.put
        def changed(key, value):
            put(key, value)
            if key == 'handback/' + self.view and value == {}:
                self.ext.epoch = 'new-core'
                self.agent['data']['agent']['session']['id'] = 'new-native-session'
                self.reconnect()
        self.attempts.put = changed
        self.assertTrue(self.policy.defer_original_restore(self.view, self.ext.value(PREFIX + self.view)))
        self.attempts.put = put
        self.policy.reconcile()
        current = self.ext.value(PREFIX + self.view)
        self.assertEqual(current['session']['id'], 'new-native-session')
        self.assertTrue(self.policy.handback_fenced(self.view, current))
        self.assertTrue(self.policy.defer_original_restore(self.view, current))
        self.assertFalse(self.ext.value('view/' + self.view)['publication_paused'])
        self.assertEqual(len(self.calls), 1)

    def real_attempts_fixture(self, lose=()):
        from agent_restore import Attempts, ATTEMPTS
        rows, lost = {}, set()
        call = self.ext.call
        def operational(name, args):
            if name == 'operational.register': return {}
            if name == 'operational.snapshot': return {'entries': copy.deepcopy(rows)}
            if name == 'operational.get':
                return {'epoch': self.ext.epoch, 'entry': copy.deepcopy(rows.get(args['key']))}
            if name == 'operational.apply':
                changes = []
                for op in args['ops']:
                    version = rows.get(op['key'], {}).get('version', 0)
                    if op['expect'] != version:
                        raise VqroError('private CAS changed', 'conflict')
                    rows[op['key']] = {'version': version + 1, 'value': copy.deepcopy(op['value'])}
                    changes.append({'key': op['key'], 'version': version + 1})
                    state = op['value'].get('state', 'cleared')
                    if op['key'] == ATTEMPTS + 'handback/' + self.view and state in lose and state not in lost:
                        lost.add(state)
                        raise VqroError('private write committed; ACK lost before local cache update', 'indeterminate')
                return {'changes': changes}
            return call(name, args)
        self.ext.call = operational
        self.attempts = Attempts(self.ext)
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        return rows

    def test_real_attempts_lost_done_ack_refreshes_and_retires_memory_before_fresh_absence(self):
        self.real_attempts_fixture(('done',))
        self.reconnect()
        self.policy.reconcile()
        self.policy.reconcile()
        self.assertFalse(self.policy.handback_fenced(self.view, self.ext.value(PREFIX + self.view)))
        self.ext.resources.pop('r134')
        self.ext.resources.pop('r133')  # authoritative host absence allows retiring presentation-only custody
        self.ext.epoch = 'next-core'
        self.assertFalse(self.policy.defer_original_restore(self.view, self.ext.value(PREFIX + self.view)))
        self.assertEqual(len(self.calls), 1)  # no bind replay

    def test_real_attempts_lost_clear_ack_readback_confirms_without_repeat_write(self):
        rows = self.real_attempts_fixture(('cleared',))
        self.reconnect()
        self.policy.reconcile()
        self.ext.resources.pop('r134')
        self.ext.resources.pop('r133')  # completed backend inventory positively removed original host
        record = self.ext.value(PREFIX + self.view)
        self.assertFalse(self.policy.defer_original_restore(self.view, record))
        versions = {key: row['version'] for key, row in rows.items()}
        self.assertFalse(self.policy.defer_original_restore(self.view, record))
        self.assertEqual(versions, {key: row['version'] for key, row in rows.items()})

    def test_real_attempts_fresh_claim_during_bind_ack_keeps_pending_not_done(self):
        from agent_restore import ATTEMPTS
        rows = self.real_attempts_fixture()
        self.reconnect()
        invoke = self.ext.invoke
        claim = {'epoch': self.ext.epoch, 'source': 'r134', 'state': 'claimed'}
        def changed(name, args):
            result = invoke(name, args)
            rows[ATTEMPTS + self.view] = {'version': 1, 'value': copy.deepcopy(claim)}
            return result
        self.ext.invoke = changed
        self.policy.reconcile()
        self.assertEqual(rows[ATTEMPTS + self.view]['value'], claim)
        self.assertEqual(self.attempts.get('handback/' + self.view)['state'], 'pending')
        self.assertTrue(self.policy.owns_restart_card(self.view, self.ext.entries['view/' + self.view]))

    def test_stale_unpause_action_cannot_open_a_gate_after_handback(self):
        self.reconnect()
        self.policy.reconcile()
        before = copy.deepcopy(self.calls)
        with self.assertRaises(VqroError):
            self.policy.unpause({'view': self.view})
        self.assertEqual(self.calls, before)


if __name__ == '__main__':
    unittest.main()
