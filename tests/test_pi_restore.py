"""Reboot resume fakes: exact native session, no UI creation or input replay."""
import copy
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from pi_restore import restore, _attempted


class Restore(unittest.TestCase):
    def setUp(self):
        _attempted.clear()
        self.record = {'runtime': 'pi', 'configuration': 'pi', 'provider': 'herdr',
                       'session': {'id': 'native', 'native': {'file': '/native/history.jsonl'}},
                       'cwd': '/work', 'principal': 'p:original', 'account': None,
                       'model': {'id': 'model', 'effort': 'high'}, 'testing_enabled': False}
        self.actual_model = copy.deepcopy(self.record['model'])
        self.calls = []
        self.rows = []
        self.global_testing = True
        self.ext = SimpleNamespace(vqro=SimpleNamespace(call=self.call), cache_lock=threading.Lock(),
                                   providers={'herdr': {'connected': True, 'capabilities': {'terminal.spawn': {'env': True}}}})
        self.pi = SimpleNamespace(ext=self.ext, initialize_request_route=lambda _: {})

    def call(self, method, args):
        self.calls.append((method, args))
        if method == 'workspace.get':
            if args['key'] == 'extension/test-unit':
                return {'value': {'enabled': self.global_testing}, 'version': 1}
            if args['key'].startswith('doc/agent-restore/'):
                return {'value': copy.deepcopy(self.record), 'version': 1}
            return {'value': {'runtimes': [{'name': 'pi', 'argv': ['pi', '--mode', 'rpc']}]}, 'version': 1}
        if method == 'resource.list':
            if args.get('id') == 'new':
                observed = copy.deepcopy(self.record['session'])
                observed['model'] = copy.deepcopy(self.actual_model)
                return {'resources': [{'id': 'new', 'available': True, 'data': {'agent': {'state': 'idle', 'session': observed}}}]}
            return {'resources': self.rows}
        raise AssertionError(method)

    def test_unknown_account_after_switch_refuses_direct_restore(self):
        self.record['account_unknown'] = True
        with patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertIn('account binding unknown after a switch', result['reason'])
        launch.assert_not_called()

    def test_exact_session_no_input_no_extra_tab(self):
        with patch('pi_restore.launch', return_value={'agent': 'new', 'host': 'terminal'}) as launch:
            result = restore(self.pi, {'view': 'agent-pane', 'record': self.record})
        self.assertEqual(result, {'outcome': 'resumed', 'resource': 'new', 'host': 'terminal'})
        params = launch.call_args.args[1]
        self.assertEqual(params['provider'], 'herdr')
        self.assertEqual(params['env']['VQRO_PRINCIPAL'], 'p:original')
        self.assertEqual(params['argv'][-6:], ['--session', '/native/history.jsonl', '--model', 'model', '--thinking', 'high'])
        self.assertEqual(launch.call_args.kwargs['show_agent']('new'), {})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.calls))

    def test_saved_empty_incarnation_metadata_loads_without_retagging_or_replay(self):
        self.record['incarnation'] = ''
        before = copy.deepcopy(self.record)
        self.test_exact_session_no_input_no_extra_tab()
        self.assertEqual(self.record, before)
        self.assertEqual(self.record['incarnation'], '')

    def test_restore_preserves_only_the_original_testing_selection(self):
        for global_on, original in ((on, saved) for on in (True, False) for saved in (True, False, None)):
            with self.subTest(global_on=global_on, original=original):
                self.global_testing = global_on
                _attempted.clear()
                if original is None:
                    self.record.pop('testing_enabled', None)
                else:
                    self.record['testing_enabled'] = original
                def testing(_ext, _root, _launcher, _default, env):
                    return ['--testing-plugin', '/installed/testing.ts'], dict(
                        env, VQRO_TESTING_SOCKET='private.sock', VQRO_TESTING_STATE_DIR='/private/state')
                with patch('pi_testing.rpc_testing_launch', side_effect=testing) as select, patch(
                        'pi_restore.launch', return_value={'agent': 'new', 'host': 'terminal'}) as launch:
                    result = restore(self.pi, {'view': 'agent-pane', 'record': self.record})
                self.assertEqual(result['outcome'], 'resumed')
                params = launch.call_args.args[1]
                expected = global_on and original is True
                self.assertEqual('--testing-plugin' in params['argv'], expected)
                self.assertEqual('VQRO_TESTING_SOCKET' in params['env'], expected)
                self.assertEqual(select.call_count, int(expected))
                if not global_on:
                    self.assertEqual(result.get('notice'), 'Testing is off; hooks not restored')
                    self.assertNotIn('testing_plugin', result)
                elif original is None:
                    self.assertEqual(result['notice'], 'testing hooks not restored: original setting unknown')
                self.assertEqual(self.record.get('testing_enabled'), original)

    def test_off_prepared_on_dispatched_restore_reports_not_attempted_not_unverified(self):
        self.record['testing_enabled'] = True
        self.global_testing = False
        dispatches = []
        def handoff(ext, params, **kwargs):
            self.global_testing = True
            kwargs['before_spawn']()
            dispatches.append(copy.deepcopy(params))
            return {'agent': 'new', 'host': 'terminal'}
        with patch('pi_testing.rpc_testing_launch') as selection, patch('pi_restore.launch', side_effect=handoff):
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result['outcome'], 'resumed')
        self.assertEqual(len(dispatches), 1)
        self.assertNotIn('--testing-plugin', dispatches[0]['argv'])
        selection.assert_not_called()
        self.assertNotIn('testing_plugin', result)
        self.assertEqual(result['notice'], 'Testing was off when this launch was prepared; restart to load testing hooks.')
        self.assertIs(self.record['testing_enabled'], True)

    def test_testing_toggle_in_restore_handoff_refuses_before_native_dispatch(self):
        self.record['testing_enabled'] = True
        dispatches = []
        def handoff(ext, params, **kwargs):
            self.global_testing = False
            kwargs.get('before_spawn', lambda: None)()
            dispatches.append(copy.deepcopy(params))
            return {'agent': 'new', 'host': 'terminal'}
        with patch('pi_testing.rpc_testing_launch', side_effect=lambda _ext, _root, _launcher, _default, env:
                   (['--testing-plugin', '/installed/testing.ts'], dict(env, VQRO_TESTING_SOCKET='private'))), patch(
                'pi_restore.launch', side_effect=handoff):
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertIn('Testing settings changed', result['reason'])
        self.assertEqual(dispatches, [])

    def test_normal_login_restore_qualifies_the_observed_model_provider(self):
        self.record['model']['native'] = {'provider':'observed-provider'}
        self.actual_model['native'] = {'provider':'observed-provider'}
        with patch('pi_restore.launch', return_value={'agent':'new','host':'terminal'}) as launch:
            result = restore(self.pi, {'view':'agent-pane','record':self.record})
        self.assertEqual(result['outcome'], 'resumed')
        argv = launch.call_args.args[1]['argv']
        self.assertEqual(argv[argv.index('--model') + 1], 'observed-provider/model')

    def test_real_launch_helper_accepts_restore_presenter_without_opening_ui(self):
        from agent_fixture import FakeCore
        call, providers = self.call, self.ext.providers
        self.ext = FakeCore('pi')
        self.ext.providers = providers
        self.pi.ext = self.ext
        self.ext.resources = {'terminal': {'id': 'terminal', 'kind': 'terminal', 'available': True, 'state': 'live'},
                              'new': {'id': 'new', 'kind': 'agent', 'host': 'terminal', 'available': True}}
        self.ext.vqro = SimpleNamespace(call=call)
        def native(method, args):
            if method == 'resource.spawn':
                self.calls.append((method, args))
                return {'outcome': 'observed', 'resource': {'id': 'terminal'}}
            if method == 'resource.list' and args.get('id') == 'terminal':
                return {'resources': [copy.deepcopy(self.ext.resources['terminal'])]}
            if method == 'resource.list' and args.get('host') == 'terminal':
                return {'resources': [copy.deepcopy(self.ext.resources['new'])]}
            return call(method, args)
        self.ext.vqro.call = native
        # No launch mock: this catches missing/incompatible shared helper signatures.
        result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result, {'outcome': 'resumed', 'resource': 'new', 'host': 'terminal'})
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in self.calls), 1)

    def test_uncertain_launch_is_not_replayed(self):
        from vqro_ext import VqroError
        with patch('pi_restore.launch', side_effect=VqroError('unknown spawn outcome', 'indeterminate')) as launch:
            first = restore(self.pi, {'view': 'pane', 'record': self.record})
            second = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(first['outcome'], 'could_not_resume')
        self.assertIn('already attempted', second['reason'])
        self.assertEqual(launch.call_count, 1)

    def test_tampered_record_refuses_before_launch(self):
        changed = dict(self.record, cwd='/elsewhere')
        with patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': changed})
        self.assertEqual(result['outcome'], 'could_not_resume')
        launch.assert_not_called()

    def test_live_duplicate_refused(self):
        self.rows = [{'available': True, 'status': {'app': 'pi'}, 'data': {'agent': {'session': {'id': 'native'}}}}]
        with patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertIn('may still be running elsewhere', result['reason'])
        launch.assert_not_called()

    def test_bound_account_uses_recorded_reference(self):
        account = {'id': 'dedicated', 'label': 'Dedicated', 'runtime': 'pi', 'kind': 'subscription',
                   'provider': 'anthropic', 'native_provider': 'alias-dedicated'}
        self.record['account'] = {'account': 'dedicated', 'ref': {'native_provider': 'alias-dedicated'}, 'revision': 9}
        with patch('pi_restore.snapshot', return_value=([account], 9)), patch('pi_restore.launch', return_value={'agent': 'new', 'host': 'terminal'}) as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result['outcome'], 'resumed')
        import json
        params = launch.call_args.args[1]
        self.assertEqual(json.loads(params['env']['VQRO_ACCOUNT'])['id'], 'dedicated')
        self.assertEqual(json.loads(params['env']['VQRO_PI_ACCOUNT'])['native_provider'], 'alias-dedicated')
        self.assertIn('--provider', params['argv'])

    def test_changed_account_ref_refuses_without_fallback(self):
        account = {'id': 'dedicated', 'label': 'Dedicated', 'runtime': 'pi', 'kind': 'subscription',
                   'provider': 'anthropic', 'native_provider': 'new-alias'}
        self.record['account'] = {'account': 'dedicated', 'ref': {'native_provider': 'old-alias'}, 'revision': 9}
        with patch('pi_restore.snapshot', return_value=([account], 9)), patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result['outcome'], 'could_not_resume')
        launch.assert_not_called()

    def test_wrong_native_readback_reports_failure(self):
        call = self.call
        def wrong(method, args):
            answer = call(method, args)
            if method == 'resource.list' and args.get('id') == 'new':
                answer['resources'][0]['data']['agent']['session']['id'] = 'different'
            return answer
        self.ext.vqro.call = wrong
        with patch('pi_restore.launch', return_value={'agent': 'new', 'host': 'terminal'}):
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertEqual(result['host'], 'terminal')

    def test_disconnected_endpoint_is_not_proof_of_native_exit(self):
        self.rows = [{'available': False, 'state': 'live', 'status': {'app': 'pi'},
                      'data': {'agent': {'lifecycle': 'live', 'session': {'id': 'native'}}}}]
        with patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertIn('may still be running elsewhere', result['reason'])
        launch.assert_not_called()

    def test_original_host_not_proven_ended_refuses(self):
        self.record['host'] = 'original-host'
        self.rows = [{'id': 'original-host', 'available': False, 'state': 'unknown'}]
        with patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertIn('may still be running elsewhere', result['reason'])
        launch.assert_not_called()

    def test_confirmed_finished_original_host_allows_reboot_restore(self):
        for available in (False, True):
            with self.subTest(available=available):
                _attempted.clear()
                self.record['host'] = 'original-host'
                self.rows = [{'id': 'original-host', 'available': available, 'state': 'finished'}]
                with patch('pi_restore.launch', return_value={'agent': 'new', 'host': 'terminal'}):
                    result = restore(self.pi, {'view': 'pane', 'record': self.record})
                self.assertEqual(result['outcome'], 'resumed')

    def test_fresh_running_original_host_still_blocks_restore(self):
        self.record['host'] = 'original-host'
        self.rows = [{'id': 'original-host', 'available': True, 'state': 'running'}]
        with patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertIn('may still be running elsewhere', result['reason'])
        launch.assert_not_called()

    def test_unknown_endpoint_lifetime_is_not_proof_of_exit(self):
        self.rows = [{'available': False, 'data': {'agent': {'session': {'id': 'native'}}}}]
        with patch('pi_restore.launch') as launch:
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertIn('may still be running elsewhere', result['reason'])
        launch.assert_not_called()

    def test_native_path_relocation_preserves_exact_session_identity(self):
        call = self.call
        def relocated(method, args):
            answer = call(method, args)
            if method == 'resource.list' and args.get('id') == 'new':
                answer['resources'][0]['data']['agent']['session']['native']['file'] = '/native/canonical.jsonl'
            return answer
        self.ext.vqro.call = relocated
        with patch('pi_restore.launch', return_value={'agent': 'new', 'host': 'terminal'}):
            result = restore(self.pi, {'view': 'pane', 'record': self.record})
        self.assertEqual(result['outcome'], 'resumed')
        # Shared pass binds the observed resource; its observer persists native.file changes.

    def test_disconnected_backend_refused(self):
        self.ext.providers['herdr']['connected'] = False
        with patch('pi_restore.launch') as launch:
            self.assertEqual(restore(self.pi, {'view': 'pane', 'record': self.record})['outcome'], 'could_not_resume')
        launch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
