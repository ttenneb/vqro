"""Delayed restart recovery; only fake core/runtime facts, no native process."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import test_pi_restart as fixture
from agent_restore import adopt_live_views
from vqro_ext import VqroError


class RestartRegistration(unittest.TestCase):
    setUp = fixture.Restart.setUp
    prepare = fixture.Restart.prepare
    launch = fixture.Restart.launch

    def pending_with_adopted_replacement(self):
        prepared = self.prepare()
        with patch('pi_restart.launch', return_value={'outcome': 'observed', 'host': 'new-host', 'ready': False}):
            result = self.flow.restart({'ticket': prepared['ticket']})
        self.assertEqual(result['finish_host'], 'new-host')
        self.launch(self.ext, {}, show_agent=lambda _: {})
        self.ext.resources['new-host'] = {'id': 'new-host', 'kind': 'terminal', 'state': 'live', 'available': True}
        self.ext.providers['new-provider']['software'] = {'name': 'vqro-bridge-pi'}
        self.ext.entries['view/agents-new'] = {'version': 10, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'new'}}
        adopt_live_views(self.ext, set())
        adopted = copy.deepcopy(self.ext.entries['doc/agent-restore/views/agents-new'])
        self.assertTrue(adopted['value']['adopted'])
        self.assertIsNone(adopted['value']['configuration'])
        self.ext._agent_launches = SimpleNamespace(finish=lambda _args: {
            'outcome': 'observed', 'agent': 'new', 'host': 'new-host', 'ready': True})
        return adopted

    def test_finish_rebinds_original_pane_despite_separate_adopted_record_without_native_replay(self):
        adopted = self.pending_with_adopted_replacement()
        before = copy.deepcopy(self.ext.calls)
        result = self.flow.finish({'host': 'new-host'})
        self.assertEqual(result['state'], 'restarted')
        self.assertTrue(result['bound'])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        self.assertEqual(self.ext.value('doc/agent-restore/views/pane')['resource'], 'new')
        self.assertEqual(self.ext.entries['doc/agent-restore/views/agents-new'], adopted)
        self.assertEqual(self.ext.value('view/agents-new')['resource'], 'new')
        self.assertFalse(any(name in ('resource.invoke', 'resource.spawn', 'fake.launch')
                             for name, _ in self.ext.calls[len(before):]))
        with self.assertRaises(VqroError):
            self.flow.finish({'host': 'new-host'})

    def test_finish_uses_observed_agent_from_archived_partial_setup_without_replaying_setup(self):
        self.pending_with_adopted_replacement()
        from agent_launch_wait import Launches
        driver = Launches(self.ext)
        host = copy.deepcopy(self.ext.resources['new-host'])
        record = {'host': host, 'principal': 'owner', 'initiator': 'owner', 'stage': 'partial', 'terminal': None}
        with driver.changed:
            driver._archive(record, {'outcome': 'observed', 'host': 'new-host', 'agent': 'new',
                'ready': False, 'setup_confirmed': False, 'state': 'partial',
                'notice': 'Setup cut short (timeout); no setup effect will be replayed.'})
        self.ext._agent_launches = driver
        before = len(self.ext.calls)
        result = self.flow.finish({'host': 'new-host'})
        self.assertEqual(result['state'], 'restarted')
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        self.assertFalse(any(name in ('resource.invoke', 'resource.spawn', 'fake.launch')
                             for name, _ in self.ext.calls[before:]))
        self.assertFalse(result.get('setup_confirmed', True))

    def test_busy_replacement_does_not_consume_pure_readback_recovery(self):
        self.pending_with_adopted_replacement()
        native = self.ext.resources['new']['data']['agent']
        native['state'] = 'running'
        first = self.flow.finish({'host': 'new-host'})
        self.assertEqual(first['state'], 'pending')
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')
        native['state'] = 'idle'
        second = self.flow.finish({'host': 'new-host'})
        self.assertEqual(second['state'], 'restarted')
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_restart_does_not_initialize_a_new_launch_route_under_worker_identity(self):
        from unittest.mock import Mock
        self.pi.initialize_request_route = Mock(side_effect=VqroError('worker has no configure grant', 'no_grant'))
        def observed(ext, params, **kwargs):
            self.assertIsNone(kwargs['initialize_route']('new'))
            return self.launch(ext, params, **kwargs)
        with patch('pi_restart.launch', side_effect=observed):
            result = self.flow.restart({'ticket': self.prepare()['ticket']})
        self.assertEqual(result['state'], 'restarted')
        self.pi.initialize_request_route.assert_not_called()

    def test_terminal_shared_launch_finishes_with_no_impossible_retry(self):
        self.pending_with_adopted_replacement()
        from agent_launch_wait import Launches
        driver = Launches(self.ext)
        self.ext.resources['new-host']['state'] = 'finished'
        self.ext.resources['new']['data']['agent']['lifecycle'] = 'ended'
        record = {'host': copy.deepcopy(self.ext.resources['new-host']), 'principal': 'owner',
                  'initiator': 'owner', 'stage': 'retired', 'terminal': 'ended'}
        with driver.changed:
            driver._archive(record, {'host': 'new-host', 'ready': False, 'state': 'ended',
                'notice': 'Host new-host ended; setup was not replayed.'})
        self.ext._agent_launches = driver
        result = self.flow.finish({'host': 'new-host'})
        self.assertNotEqual(result['state'], 'pending')
        self.assertNotIn('finish_host', result)
        self.assertNotIn('new-host', self.flow.pending)
        self.assertIn('saved conversation', result['reason'])

    def test_initial_terminal_startup_never_installs_a_finish_plan(self):
        for state in ('ended', 'replaced', 'lost', 'ambiguous'):
            with self.subTest(state=state):
                self.setUp()
                reply = {'outcome': 'observed', 'host': 'new-host', 'ready': False, 'state': state,
                         'notice': 'Original startup diagnostic: ' + state}
                with patch('pi_restart.launch', return_value=reply):
                    result = self.flow.restart({'ticket': self.prepare()['ticket']})
                self.assertNotEqual(result['state'], 'pending')
                self.assertNotIn('finish_host', result)
                self.assertFalse(self.flow.pending)
                self.assertEqual(result['startup']['notice'], reply['notice'])

    def test_uncertain_binding_write_is_not_reoffered_as_readback_recovery(self):
        self.pending_with_adopted_replacement()
        apply = self.ext.apply
        def lost_reply(ops, note, **kwargs):
            result = apply(ops, note, **kwargs)
            if note == 'pi: exact-session restart in original pane':
                raise VqroError('binding reply lost', 'timeout')
            return result
        self.ext.apply = lost_reply
        result = self.flow.finish({'host': 'new-host'})
        self.assertEqual(result['state'], 'restarted')
        self.assertTrue(result['bound'])
        self.assertFalse(result.get('reconnection_unconfirmed'))
        self.assertTrue(result['binding_attempted'])
        self.assertNotIn('finish_host', result)
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        with self.assertRaises(VqroError):
            self.flow.finish({'host': 'new-host'})

    def test_finish_never_overwrites_newer_human_binding_after_adoption(self):
        self.pending_with_adopted_replacement()
        self.ext.entries['view/pane'] = {'version': 99, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'human-choice'}}
        result = self.flow.finish({'host': 'new-host'})
        self.assertEqual(result['state'], 'restarted')
        self.assertTrue(result['reconnection_unconfirmed'])
        self.assertFalse(result['bound'])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'human-choice')
        self.assertEqual(self.ext.resources['new']['data']['agent']['lifecycle'], 'live')
