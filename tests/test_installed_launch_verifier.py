"""One verifier with disjoint sealed purposes; private bytes, no native execution."""
from pathlib import Path
import tempfile
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from package_restore_fixture import installed_cut
from agent_integrations_installed import launch_metadata
from tier1_assets import stage_bundle
import tier1_run as runner

HERE = Path(__file__).resolve().parents[1] / 'extensions'
FILES = {name: HERE / name for name in ('tier1_run.py', 'vqro_transport.py', 'vqro_plugin.py', 'vqro_plugin_plan.py',
    'native_executable_identity.py', 'tier1_assets.py', 'plugin_installed_backend.py', 'agent_integrations_files.py', 'plugin_testing_context.py', 'plugin_launch_selection.py')}


class LaunchVerifier(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.cut, self.state = installed_cut(Path(temp.name).resolve(), 'pi')
        self.metadata = launch_metadata(self.cut['installed'])
        self.command = self.cut['profile']['executable_argv'] + ['--model', 'private-placeholder']
        self.metadata['native_argv'] = list(self.command)
        self.bundle = stage_bundle(self.state, 'fresh', FILES, metadata=self.metadata, purpose='installed-launch')
        self.env = {'PI_CODING_AGENT_DIR': self.cut['profile']['config_dir'], 'VQRO_SOCKET': '/private/core.sock'}

    def verify(self, bundle=None, **kwargs):
        bundle = bundle or self.bundle
        return runner.verify_installed_launch(str(bundle['manifest']), bundle['manifest_sha256'],
            bundle['manifest'].parent.name, **kwargs)

    def test_same_actual_package_and_images_verified_for_fresh_launch_without_saved_proof(self):
        self.verify()
        result = self.verify(native_command=self.command, native_env=self.env, native_cwd=str(self.state))
        self.assertTrue(result['package_verified'])
        self.assertFalse(result['client_features']['testing'])
        self.assertNotIn('native_saved_file', self.metadata)

    def test_v2_and_v3_cannot_cross_restore_launch_entrypoints(self):
        with self.assertRaises(ValueError):
            runner.verify_bundle(str(self.bundle['manifest']), self.bundle['manifest_sha256'], 'fresh')
        legacy = stage_bundle(self.state, 'old', FILES, metadata=self.metadata)
        with self.assertRaises(ValueError): self.verify(legacy)

    def test_purpose_is_hashed_not_an_optional_caller_flag(self):
        path = self.bundle['manifest']; path.write_bytes(path.read_bytes().replace(b'installed-launch', b'identity-restore'))
        with self.assertRaises(ValueError): self.verify()

    def test_full_argv_suffix_cannot_change_after_sealing(self):
        for suffix in (['--resume', 'private-id'], ['-e', '/private/shadow.ts'], ['--model', 'other-model'], ['another prompt']):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                self.verify(native_command=self.cut['profile']['executable_argv'] + suffix, native_env=self.env)

    def test_even_resealed_override_is_not_a_fresh_launch(self):
        self.metadata['native_argv'] = self.cut['profile']['executable_argv'] + ['--session=/private/session']
        bad = stage_bundle(self.state, 'override', FILES, metadata=self.metadata, purpose='installed-launch')
        with self.assertRaises(ValueError): self.verify(bad)

    def test_testing_on_cannot_omit_actual_backend_context(self):
        self.metadata['client_features']['testing'] = True
        missing = stage_bundle(self.state, 'missing-context', FILES, metadata=self.metadata, purpose='installed-launch')
        with self.assertRaises(ValueError): self.verify(missing, native_command=self.command, native_env=self.env)

    def test_fresh_purpose_cannot_be_reused_as_saved_restore_proof(self):
        self.metadata['native_saved_file'] = self.cut['native_saved_file']
        bad = stage_bundle(self.state, 'bad-proof', FILES, metadata=self.metadata, purpose='installed-launch')
        with self.assertRaises(ValueError): self.verify(bad)


if __name__ == '__main__': unittest.main()
