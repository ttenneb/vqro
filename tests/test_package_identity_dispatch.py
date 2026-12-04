"""Common private byte guard + FAKE workspace dispatch, never a native process."""
import copy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import tier1
import identity_restore
import tier1_run
from vqro_ext import VqroError
from package_restore_fixture import installed_cut


class Dispatch(unittest.TestCase):
    def setup_runtime(self, runtime):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.cut, self.state = installed_cut(Path(temp.name).resolve(), runtime)
        self.record = identity_restore.launch_record({'id': 'old', 'provider': 'p'}, self.cut)
        self.saved = {'version': 3, 'value': copy.deepcopy(self.record)}
        self.view = {'version': 8, 'value': {'kind': 'terminal', 'resource': 'old'}}
        self.calls, self.applied = [], []
        def call(method, args):
            self.calls.append((method, copy.deepcopy(args)))
            if method == 'workspace.get':
                return copy.deepcopy(self.saved if args['key'] == 'doc/agent-restore/views/v' else self.view)
            if method == 'resource.spawn': return {'resource': {'id': 'new'}}
            raise AssertionError('unexpected authority/effect: ' + method)
        self.launcher = tier1.Tier1.__new__(tier1.Tier1)
        self.launcher.ext = SimpleNamespace(vqro=SimpleNamespace(call=call), apply=lambda *args: self.applied.append(args))
        self.launcher.restore_lock = threading.Lock(); self.launcher.restore_attempted = set()
        self.launcher.restore_context = mock.Mock(return_value=(self.state, {'resources': [], 'entries': {}}))
        self.launcher.confirm_identity = mock.Mock(return_value={'outcome': 'unknown'})

    def run_restore(self):
        with mock.patch.object(identity_restore, 'unchanged', return_value=self.cut), \
             mock.patch.object(self.launcher, 'prepare_spawn', side_effect=AssertionError('no full plugin prepare')):
            return self.launcher.restore_identity({'view': 'v', 'record': self.record, 'identity': self.cut})

    def test_four_real_bundle_paths_and_actual_backend_bytes_before_one_fake_dispatch(self):
        for runtime in ('pi', 'pi1', 'claude', 'codex'):
            with self.subTest(runtime=runtime):
                self.setup_runtime(runtime)
                result = self.run_restore(); self.assertEqual(result['outcome'], 'unknown')
                params = [args for method, args in self.calls if method == 'resource.spawn'][0]
                marker = params['argv'].index('--'); command = params['argv'][marker + 1:]
                session = self.cut['selection']['session']
                target = session['file'] if runtime in ('pi', 'pi1') else session['id']
                self.assertEqual(command[-1], target)
                self.assertNotIn('--no-extensions', command); self.assertNotIn('-e', command)
                env = params['env']
                self.assertNotIn('VQRO_AGENT', env); self.assertNotIn('VQRO_PRINCIPAL', env)
                proof = tier1_run.verify_bundle(env['VQRO_TIER1_MANIFEST'], env['VQRO_TIER1_MANIFEST_SHA256'],
                    env['VQRO_TIER1_LAUNCH'], native_command=command, native_env=env,
                    native_cwd=params['cwd'], identity_lane=True)
                self.assertTrue(proof['package_verified'])
                self.assertEqual(json.loads(env['VQRO_PLUGIN_SELECTION'])['source'], 'installed')
                with self.assertRaises(VqroError): self.run_restore()  # UNKNOWN never spawns twice
                self.assertEqual(sum(method == 'resource.spawn' for method, _ in self.calls), 1)

    def test_missing_real_saved_descriptor_or_durable_binding_refuses_before_dispatch(self):
        for mutation in ('saved', 'binding'):
            self.setup_runtime('claude')
            if mutation == 'saved': self.cut['native_saved_file'] = None
            else: self.record.pop('plugin_binding'); self.saved['value'] = copy.deepcopy(self.record)
            with self.assertRaises(VqroError): self.run_restore()
            self.assertFalse(any(method == 'resource.spawn' for method, _ in self.calls))

    def test_backend_saved_file_argv_environment_or_cwd_drift_refuses(self):
        self.setup_runtime('claude')
        self.run_restore()
        params = [args for method, args in self.calls if method == 'resource.spawn'][0]
        env = params['env']; command = params['argv'][params['argv'].index('--') + 1:]
        def verify(argv=command, native_env=env, cwd=params['cwd']):
            return tier1_run.verify_bundle(env['VQRO_TIER1_MANIFEST'], env['VQRO_TIER1_MANIFEST_SHA256'],
                env['VQRO_TIER1_LAUNCH'], native_command=argv, native_env=native_env, native_cwd=cwd, identity_lane=True)
        for changed in (lambda: verify(argv=command[:-1] + ['different']),
                        lambda: verify(native_env=dict(env, CLAUDE_CONFIG_DIR='/foreign')),
                        lambda: verify(cwd='/foreign')):
            with self.assertRaises(ValueError): changed()
        Path(self.cut['selection']['session']['file']).write_bytes(b'changed saved native bytes')
        with self.assertRaises(ValueError): verify()

    def test_actual_wrapper_keeps_identity_only_lane_and_strips_inherited_authority(self):
        self.setup_runtime('pi1'); self.run_restore()
        params = [args for method, args in self.calls if method == 'resource.spawn'][0]
        env = dict(params['env'], VQRO_SOCKET='/private/endpoint', VQRO_OBSERVATION_CONTEXT='purpose-only',
                   VQRO_PRINCIPAL='must-not-inherit', VQRO_EXTENSION_TOKEN='must-not-inherit')
        command = params['argv'][params['argv'].index('--') + 1:]
        with mock.patch.dict(tier1_run.os.environ, env, clear=True), \
             mock.patch.object(tier1_run.os, 'getcwd', return_value=params['cwd']), \
             mock.patch.object(tier1_run, 'identity_binding') as binding, \
             mock.patch.object(tier1_run, 'Core', side_effect=AssertionError('no full Core/principal lane')), \
             mock.patch.object(tier1_run, 'verify_installed_asset', side_effect=AssertionError('no v1 fallback')), \
             mock.patch.object(tier1_run.os, 'execvpe') as execute:
            tier1_run.main(['--', *command])
        binding.assert_called_once_with('/private/endpoint', 'purpose-only')
        execute.assert_called_once()
        actual = execute.call_args.args[2]
        self.assertNotIn('VQRO_PRINCIPAL', actual); self.assertNotIn('VQRO_AGENT', actual)
        self.assertNotIn('VQRO_EXTENSION_TOKEN', actual)
        self.assertEqual(set(json.loads(actual['VQRO_TIER1_ARTIFACTS'])), {'v', 'launch', 'bundle_sha256'})

    def test_post_dispatch_error_is_indeterminate_and_never_replayed(self):
        self.setup_runtime('codex')
        original = self.launcher.ext.vqro.call
        attempted = []
        def uncertain(method, args):
            if method == 'resource.spawn':
                attempted.append(copy.deepcopy(args))
                raise VqroError('unknown provider result', tier1.PROVIDER_NOT_READY)
            return original(method, args)
        self.launcher.ext.vqro.call = uncertain
        with self.assertRaises(VqroError) as error: self.run_restore()
        self.assertEqual(error.exception.kind, 'indeterminate')
        with self.assertRaises(VqroError): self.run_restore()
        self.assertEqual(len(attempted), 1)

    def test_final_cut_rejection_after_stage_never_dispatches(self):
        self.setup_runtime('codex')
        with mock.patch.object(identity_restore, 'unchanged', side_effect=VqroError('changed', 'restore_pre_spawn_refused')):
            with self.assertRaises(VqroError):
                self.launcher.restore_identity({'view': 'v', 'record': self.record, 'identity': self.cut})
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.calls))


if __name__ == '__main__': unittest.main()
