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
from tier1_assets import stage_bundle
from native_executable_identity import capture, NativeIdentityError

HERE = Path(__file__).resolve().parents[1] / 'extensions'
FILES = {name: HERE / name for name in ('tier1_run.py', 'vqro_transport.py', 'vqro_plugin.py',
                                       'native_executable_identity.py', 'tier1_assets.py')}


class SealedNativeGuard(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.loader, self.script = self.root / 'loader', self.root / 'script'
        self.loader.write_bytes(b'private loader bytes, never executed')
        self.script.write_bytes(b'private script bytes, never executed')
        self.prefix = [str(self.loader), str(self.script)]
        self.metadata = {'plugin_contract': 1, 'integration': 'identity-only',
            'plugin_binding': {'v': 1, 'kind': 'package', 'profile': 'codex-one', 'profile_revision': 2,
                               'package_id': 'vqro.codex', 'asset_revision': 'bundle-1', 'selection': 'installed'},
            'native_guard': {'runtime': 'codex', 'prefix': self.prefix, 'executable_identity': capture(self.prefix)}}
        self.bundle = stage_bundle(self.root, 'private-nonce', FILES, metadata=self.metadata)
        self.command = [*self.prefix, 'resume', 'native-id']

    def verify(self, **kwargs):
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
