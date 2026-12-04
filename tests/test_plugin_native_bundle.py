"""Real private bundle reads + fake byte images; no native CLI/core/config/credential access."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import tier1_run as runner
import test_plugin_installed_snapshot as installed_fixture
from plugin_installed_backend import descriptor
from identity_saved_file import capture as saved_capture
from tier1_assets import stage_bundle
from native_executable_identity import capture, NativeIdentityError

HERE = Path(__file__).resolve().parents[1] / 'extensions'
FILES = {name: HERE / name for name in ('tier1_run.py', 'vqro_transport.py', 'vqro_plugin.py', 'vqro_plugin_plan.py',
                                       'native_executable_identity.py', 'tier1_assets.py', 'plugin_installed_backend.py',
                                       'agent_integrations_files.py', 'identity_saved_file.py', 'identity_restore_runtime.py')}


class SealedNativeGuard(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.loader, self.script = self.root / 'loader', self.root / 'script'
        self.loader.write_bytes(b'private loader bytes, never executed')
        self.script.write_bytes(b'private script bytes, never executed')
        self.prefix = [str(self.loader), str(self.script)]
        package = installed_fixture.InstalledPackage()
        package.executable_prefix, package.image_facts = self.prefix, capture(self.prefix)
        package.setUp()
        self.addCleanup(package.doCleanups)
        snapshot = package.snapshot()
        self.metadata = {'plugin_contract': 1, 'integration': 'identity-only',
            'plugin_binding': snapshot['binding'],
            'native_guard': {'runtime': 'pi', 'prefix': self.prefix, 'executable_identity': capture(self.prefix)},
            'installed_package': descriptor(snapshot)}
        self.native_file = package.root / 'exact-native-session'
        self.native_file.write_bytes(b'private saved bytes, not parsed'); self.native_file.chmod(0o600)
        self.command = [*self.prefix, '--session', str(self.native_file)]
        self.native_env = {'PI_CODING_AGENT_DIR': snapshot['profile']['config_dir']}
        self.native_cwd = str(package.root)
        self.metadata['native_saved_file'] = saved_capture(snapshot['profile'],
            {'id': 'native-id', 'file': str(self.native_file), 'cwd': self.native_cwd})
        self.metadata['native_resume'] = {'argv': self.command, 'env': self.native_env, 'cwd': self.native_cwd}
        self.bundle = stage_bundle(package.root / 'state', 'private-nonce', FILES, metadata=self.metadata)

    def verify(self, **kwargs):
        if kwargs.get('native_command') is not None:
            kwargs['native_env'] = dict(self.native_env, **kwargs.get('native_env', {}))
            kwargs.setdefault('native_cwd', self.native_cwd)
        return runner.verify_bundle(str(self.bundle['manifest']), self.bundle['manifest_sha256'], 'private-nonce', **kwargs)

    def rewrite(self, change):
        value = json.loads(self.bundle['manifest'].read_bytes())
        change(value)
        raw = json.dumps(value).encode()
        self.bundle['manifest'].write_bytes(raw)
        self.bundle['manifest_sha256'] = hashlib.sha256(raw).hexdigest()

    def test_frontend_validates_data_backend_verifies_images_without_process(self):
        with patch('native_executable_identity.capture', side_effect=AssertionError('frontend must not inspect backend image')):
            self.assertEqual(self.verify()['launch'], 'private-nonce')
        self.assertEqual(self.verify(native_command=self.command, native_env={}, identity_lane=True)['launch'], 'private-nonce')

    def test_backend_script_change_never_executes_or_contacts_core(self):
        self.script.write_bytes(b'changed')
        env = {'VQRO_TIER1_RESTORE': '1', 'VQRO_IDENTITY_RESTORE': '1', 'VQRO_TIER1_LAUNCH': 'private-nonce',
               'VQRO_TIER1_MANIFEST': str(self.bundle['manifest']),
               'VQRO_TIER1_MANIFEST_SHA256': self.bundle['manifest_sha256'], 'VQRO_PRINCIPAL': 'must-not-use'}
        stderr = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(runner.os, 'execvpe') as execute, \
             patch.object(runner, 'Core', side_effect=AssertionError('no authority fallback')), contextlib.redirect_stderr(stderr):
            self.assertEqual(runner.main(['--', *self.command]), 2)
        execute.assert_not_called()
        self.assertIn('runtime changed since install, re-verify', stderr.getvalue())

    def test_identity_manifest_cannot_select_full_lane_by_omitting_flag(self):
        with self.assertRaisesRegex(ValueError, 'full principal lane'):
            self.verify(native_command=self.command, native_env={}, identity_lane=False)

    def test_missing_whole_package_descriptor_refuses_even_with_native_images(self):
        del self.metadata['installed_package']
        bundle = stage_bundle(self.root, 'missing-package', FILES, metadata=self.metadata)
        with self.assertRaises(ValueError):
            runner.verify_bundle(str(bundle['manifest']), bundle['manifest_sha256'], 'missing-package')

    def test_whole_package_marker_cannot_downgrade_to_legacy_bundle(self):
        bundle = stage_bundle(self.root, 'legacy-package-marker', FILES)
        path = Path(bundle['manifest'])
        value = json.loads(path.read_text()); value['installed_package'] = {}
        path.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            runner.verify_bundle(str(path), hashlib.sha256(path.read_bytes()).hexdigest(), 'legacy-package-marker')

    def test_missing_guard_and_legacy_downgrade_refuse(self):
        self.rewrite(lambda value: value.pop('native_guard'))
        with self.assertRaises(ValueError): self.verify(native_command=self.command, identity_lane=True)
        self.rewrite(lambda value: value.update(v=1))
        with self.assertRaisesRegex(ValueError, 'downgrade'): self.verify()

    def test_command_prefix_and_every_image_are_sealed(self):
        with self.assertRaisesRegex(ValueError, 'sealed prefix'):
            self.verify(native_command=[str(self.script), 'resume', 'native-id'], identity_lane=True)
        self.metadata['native_guard']['executable_identity'].pop()
        self.rewrite(lambda value: value.update(native_guard=self.metadata['native_guard']))
        with self.assertRaises(NativeIdentityError): self.verify()

    def test_unhashed_metadata_tamper_is_not_accepted(self):
        value = json.loads(self.bundle['manifest'].read_bytes())
        value['native_guard']['prefix'] = [str(self.loader)]
        self.bundle['manifest'].write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, 'manifest differs'): self.verify()

    def test_restore_manifest_presence_cannot_opt_out_of_restore_checks(self):
        env = {'VQRO_TIER1_MANIFEST': str(self.bundle['manifest']), 'VQRO_TIER1_LAUNCH': 'private-nonce'}
        with patch.dict(os.environ, env, clear=True), patch.object(runner.os, 'execvpe') as execute, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.main(['--', *self.command]), 2)
        execute.assert_not_called()

    def test_reserved_manifest_fields_cannot_be_replaced_by_metadata(self):
        with self.assertRaisesRegex(ValueError, 'reserved bundle metadata'):
            stage_bundle(self.root, 'another', FILES, metadata={'v': 1})


if __name__ == '__main__':
    unittest.main()
