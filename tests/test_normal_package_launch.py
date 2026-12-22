"""Actual normal prepare/spawn + backend guard, PRIVATE fake workspace/no native CLI."""
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import tier1
import tier1_run
from package_restore_fixture import installed_cut
import plugin_testing_context as testing
from vqro_ext import VqroError


class NormalLaunch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cut, self.state = installed_cut(self.root, 'pi', {'testing': True})
        self.snapshot = self.cut['installed']
        self.snapshot['features']['testing']['admitted'] = True  # SYNTHETIC qualification only
        self.registry = {'version': 7, 'value': {'v': 2, 'profiles': [self.cut['profile']]}}
        self.calls, self.ops, self.grants, self.notices = [], [], [], []
        self.global_testing = True
        def call(method, args):
            self.calls.append((method, copy.deepcopy(args)))
            if method == 'workspace.get':
                if args.get('key') == 'extension/test-unit':
                    return {'version': 1, 'value': {'enabled': self.global_testing}}
                return copy.deepcopy(self.registry)
            if method == 'resource.spawn': return {'outcome': 'spawned', 'resource': {'id': 'new'}}
            raise AssertionError(method)
        self.launcher = tier1.Tier1.__new__(tier1.Tier1)
        self.launcher.ext = SimpleNamespace(vqro=SimpleNamespace(call=call), info={'state_dir': str(self.state), 'socket': '/private/core.sock'},
            notify=lambda *args: self.notices.append(args), apply=lambda *args: self.ops.append(args),
            caller=lambda: {'principal': 'owner'}, owner=lambda: 'owner')
        self.launcher.coord = lambda *args: self.grants.append(args)
        self.extensions = self.root / 'backend'
        self.extensions.mkdir()
        # Stage code comes from real HERE; testing helpers are verified in-place,
        # so put their exact private copies in a separate selected backend root.
        for name in testing.FILES:
            path = self.extensions / name; path.write_bytes(b'private helper, NOT executed'); path.chmod(0o600)
        self.context = testing.capture(self.launcher.ext, self.extensions)

    def launch(self):
        with mock.patch('agent_integrations_assets.Assets', return_value=SimpleNamespace(installed=lambda *args, **kwargs: copy.deepcopy(self.snapshot))), \
             mock.patch.object(testing, 'capture', return_value=self.context):
            return self.launcher.spawn('pi', self.cut['profile']['executable_argv'], {}, self.cut['selection']['session']['cwd'], None)

    def test_global_off_refuses_testing_profile_before_spawn_without_reapproving_package(self):
        before = copy.deepcopy(self.snapshot)
        self.global_testing = False
        with self.assertRaisesRegex(VqroError, 'Testing is off'):
            self.launch()
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.calls))
        self.assertEqual(self.snapshot, before)
        self.assertEqual(self.ops, [])
        self.assertEqual(self.grants, [])

    def test_global_off_refuses_identity_resume_of_testing_profile_before_staging(self):
        self.global_testing = False
        with self.assertRaisesRegex(VqroError, 'Testing is off'):
            self.launcher.prepare_package_identity(self.cut, self.state, 'private-nonce')
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.calls))
        self.assertEqual(self.ops, [])

    def test_actual_caller_carries_verified_backend_selectors_and_package_origin_without_inbox_grant(self):
        self.launch()
        params = [args for method, args in self.calls if method == 'resource.spawn'][0]
        self.assertNotIn('_plugin_context', params)
        self.assertNotIn('-e', params['argv'])
        env = dict(params['env'], VQRO_SOCKET='/private/core.sock')
        command = params['argv'][params['argv'].index('--') + 1:]
        result = tier1_run.verify_installed_launch(env['VQRO_PLUGIN_LAUNCH_MANIFEST'], env['VQRO_PLUGIN_LAUNCH_SHA256'],
            env['VQRO_TIER1_LAUNCH'], native_command=command, native_env=env, native_cwd=params['cwd'])
        self.assertTrue(result['client_features']['testing'])
        self.assertEqual(env['VQRO_TESTING_EXTENSIONS_DIR'], str(self.extensions))
        declaration = self.ops[0][0][0]['value']
        self.assertEqual(declaration['plugin_binding'], self.cut['plugin_binding'])
        self.assertNotIn('pull', declaration)
        self.assertEqual(self.grants, [])

    def test_native_overrides_choose_actual_plain_caller_without_asset_reads_or_authority(self):
        for suffix in (['--session', '/private/file'], ['--mode', 'rpc'], ['--no-extensions'],
                       ['--extension', '/private/shadow.ts'], ['-r'], ['-c'], ['-ne'], ['--session-id=private']):
            with self.subTest(suffix=suffix):
                self.calls.clear(); self.ops.clear(); self.notices.clear()
                with mock.patch('agent_integrations_assets.Assets', side_effect=AssertionError('plain must not snapshot/load package')):
                    self.launcher.spawn('pi', self.cut['profile']['executable_argv'] + suffix, {}, self.cut['selection']['session']['cwd'], None)
                params = [args for method, args in self.calls if method == 'resource.spawn'][0]
                self.assertEqual(params['env']['VQRO_PLUGIN_PLAIN'], '1')
                self.assertNotIn('VQRO_PLUGIN_LAUNCH_MANIFEST', params['env'])
                self.assertNotIn('VQRO_PRINCIPAL', params['env']); self.assertEqual(self.grants, [])
                self.assertEqual(params['argv'][-len(suffix):], suffix)
                self.assertIn('not a fresh', self.notices[0][0])
                self.assertIn('plugin_binding', self.ops[0][0][0]['value'])

    def test_registry_change_after_preparation_prevents_any_dispatch(self):
        original = self.launcher.ext.vqro.call
        reads = 0
        def changed(method, args):
            nonlocal reads
            result = original(method, args)
            if method == 'workspace.get':
                reads += 1
                if reads > 1: result['version'] += 1
            return result
        self.launcher.ext.vqro.call = changed
        with self.assertRaises(VqroError): self.launch()
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.calls))

    def test_inactive_profile_does_not_turn_into_legacy_injection(self):
        self.cut['profile']['enabled'] = False
        with mock.patch('agent_integrations_assets.Assets', return_value=SimpleNamespace(installed=mock.Mock(side_effect=ValueError('disabled')))):
            self.launcher.spawn('pi', self.cut['profile']['executable_argv'], {}, self.cut['selection']['session']['cwd'], None)
        params = [args for method, args in self.calls if method == 'resource.spawn'][0]
        self.assertEqual(params['env']['VQRO_PLUGIN_PLAIN'], '1')
        self.assertNotIn('-e', params['argv']); self.assertEqual(self.grants, [])
        self.assertIn('plugin_binding', self.ops[0][0][0]['value'])

    def test_ambiguous_profiles_start_plain_without_injection_principal_or_grant(self):
        other = copy.deepcopy(self.cut['profile']); other.update(id='other', enabled=False)
        self.registry['value']['profiles'].append(other)
        self.launch()
        params = [args for method, args in self.calls if method == 'resource.spawn'][0]
        self.assertEqual(params['env']['VQRO_PLUGIN_PLAIN'], '1')
        self.assertNotIn('VQRO_PRINCIPAL', params['env']); self.assertNotIn('-e', params['argv'])
        self.assertEqual(self.grants, [])
        self.assertIn('several vqro plugin profiles', self.notices[0][0])


if __name__ == '__main__': unittest.main()
