"""Reboot restore fakes: exact session, account/backend fences, no input replay."""
import copy
import unittest
from unittest.mock import patch
from test_codex_launcher import Core
from codex import Codex


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.core = Core()
        self.launcher = Codex(self.core)
        self.record = {'runtime': 'codex', 'configuration': 'codex', 'resource': 'old-agent',
                       'host': 'old-host', 'provider': 'backend', 'session': {'id': 'saved-thread'},
                       'cwd': '/project', 'account': None, 'principal': 'p:recorded', 'title': 'Saved'}
        self.core.providers = {'backend': {'connected': True, 'capabilities': {'terminal.spawn': {'env': True}}}}
        self.core.apply([{'op': 'set', 'key': 'doc/agent-restore/views/saved', 'value': self.record}], 'fixture')

    def restore(self, record=None):
        return self.launcher.restorer.restore({'view': 'saved', 'record': copy.deepcopy(record or self.record)})

    def test_unknown_account_after_switch_refuses_direct_restore(self):
        self.record['account_unknown'] = True
        self.core.apply([{'op': 'set', 'key': 'doc/agent-restore/views/saved', 'value': self.record}], 'fixture')
        with patch('codex_restore.launch') as launch:
            result = self.restore()
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertIn('account binding unknown after a switch', result['reason'])
        launch.assert_not_called()

    def test_prompt_resume_and_unknown_configured_argv_never_spawn(self):
        from codex import SETTINGS
        for argv in (['codex', 'exec', 'fixture prompt'],
                     ['codex', 'resume', 'other-session'],
                     ['codex', 'app-server', 'fixture prompt'],
                     ['codex', '--unknown-option', 'app-server', '--stdio']):
            with self.subTest(argv=argv):
                self.setUp()
                self.core.apply([{'op': 'set', 'key': SETTINGS,
                                  'value': {'runtimes': [{'name': 'codex', 'argv': argv}]}}], 'changed runtime fixture')
                with patch('codex_restore.launch') as spawn:
                    result = self.restore()
                    self.assertEqual(result['outcome'], 'could_not_resume')
                    self.assertIn('argv', result['reason'])
                    spawn.assert_not_called()
                self.assertNotIn('saved-thread', self.launcher.restorer.attempted)

    def test_mismatched_durable_record_never_spawns(self):
        record = dict(self.record, cwd='/different')
        self.assertEqual(self.restore(record)['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.core.calls))

    def test_unavailable_backend_never_relocates(self):
        self.core.providers['backend']['connected'] = False
        self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.core.calls))

    def test_account_revision_change_never_spawns(self):
        self.record['account'] = {'account': 'missing', 'revision': 999, 'ref': {'login_ref': {'sessionId': 'x', 'accountId': 'y'}}}
        self.core.apply([{'op': 'set', 'key': 'doc/agent-restore/views/saved', 'value': self.record}], 'fixture')
        self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.core.calls))

    def test_observed_launch_failure_is_not_replayed(self):
        from vqro_ext import VqroError
        with patch('codex_restore.launch', side_effect=VqroError('lost acknowledgement', 'indeterminate')) as spawn:
            self.assertEqual(self.restore()['outcome'], 'could_not_resume')
            self.assertEqual(self.restore()['outcome'], 'could_not_resume')
            self.assertEqual(spawn.call_count, 1)

    def test_unavailable_matching_session_may_still_run_and_never_spawns(self):
        self.core.add_agent()
        row = self.core.resources['r2']
        row['available'] = False
        row['data']['agent']['session'] = {'id': 'saved-thread'}
        row['data']['agent']['lifecycle'] = 'disconnected'
        with patch('codex_restore.launch') as spawn:
            result = self.restore()
            self.assertEqual(result['outcome'], 'could_not_resume')
            self.assertIn('may still be running elsewhere', result['reason'])
            spawn.assert_not_called()
        self.assertNotIn('saved-thread', self.launcher.restorer.attempted)

    def test_proven_ended_matching_session_does_not_block_restore(self):
        from vqro_ext import VqroError
        self.core.add_agent()
        row = self.core.resources['r2']
        row['available'] = False
        row['data']['agent']['session'] = {'id': 'saved-thread'}
        row['data']['agent']['lifecycle'] = 'ended'
        with patch('codex_restore.launch', side_effect=VqroError('fixture launch reached', 'unavailable')) as spawn:
            self.assertIn('fixture launch reached', self.restore()['reason'])
            spawn.assert_called_once()

    def test_existing_session_never_spawns(self):
        self.core.add_agent()
        self.core.resources['r2']['data']['agent']['session'] = {'id': 'saved-thread'}
        self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.core.calls))

    def test_exact_resume_no_prompt_and_attempt_is_not_replayed(self):
        calls = []
        original = self.core.call
        def native(method, args):
            if method == 'resource.invoke' and args.get('op') == 'agent.session':
                calls.append(args)
                return {'outcome': 'observed', 'data': {'session': {'id': 'saved-thread'}}}
            return original(method, args)
        def launch(ext, params, **kwargs):
            self.assertEqual(params['provider'], 'backend')
            self.assertEqual(params['env']['VQRO_PRINCIPAL'], 'p:recorded')
            self.assertEqual(params['cwd'], '/project')
            self.assertEqual(params['argv'][-3:], ['codex', 'app-server', '--stdio'])
            ext.add_agent()
            kwargs['initialize_route']('r2')
            self.assertEqual(kwargs['show_agent']('r2'), {})
            return {'outcome': 'observed', 'agent': 'r2', 'host': 'r1'}
        with patch.object(self.core, 'call', side_effect=native), patch('codex_restore.launch', side_effect=launch) as spawn:
            result = self.restore()
            self.assertEqual(result, {'outcome': 'resumed', 'resource': 'r2', 'host': 'r1'})
            self.assertEqual(self.restore()['outcome'], 'could_not_resume')
            self.assertEqual(spawn.call_count, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['args']['action'], 'resume')
        self.assertEqual(calls[0]['args']['session'], 'saved-thread')
        self.assertFalse(any(m in ('agents.show', 'coord.scope') for m, _ in self.core.calls))


if __name__ == '__main__': unittest.main()
