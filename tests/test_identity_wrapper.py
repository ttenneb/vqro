"""Private wrapper controls: no core/native program/profile store is contacted."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import tier1_run as runner


class Executed(BaseException):
    pass


class Wrapper(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vq-identity-wrapper-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.asset = self.root / 'agent/extensions/vqro-session.ts'
        self.asset.parent.mkdir(parents=True)
        self.asset.write_bytes(b'private installed observer fixture')
        self.fact = {'path': str(self.asset), 'sha256': hashlib.sha256(self.asset.read_bytes()).hexdigest(),
                     'size': self.asset.stat().st_size}
        self.env = {'PATH': os.environ['PATH'], 'HOME': str(self.root), 'VQRO_SOCKET': str(self.root / 'private.sock'),
                    'VQRO_OBSERVATION_CONTEXT': 'private-observation-proof', 'VQRO_TIER1_LAUNCH': 'fresh',
                    'VQRO_TIER1_RESTORE': '1', 'VQRO_IDENTITY_RESTORE': '1',
                    'VQRO_TIER1_MANIFEST': str(self.root / 'manifest.json'), 'VQRO_TIER1_MANIFEST_SHA256': 'a' * 64,
                    'VQRO_IDENTITY_ASSET': json.dumps(self.fact), 'VQRO_PRINCIPAL': 'owner',
                    'VQRO_AGENT': 'old-agent', 'VQRO_EXTENSION': 'old-extension', 'VQRO_EXTENSION_TOKEN': 'old-token',
                    'VQRO_HOST_CONTEXT': 'old-host-context', 'PI_CODING_AGENT_DIR': str(self.asset.parent.parent)}
        self.binding = {'provides': ['ability/vqro.terminal-observation@1'], 'observation': {
            'verified': True, 'resource': 'new-terminal', 'provider': 'p', 'terminal_incarnation': 'new-inc',
            'context_id': 'new-ctx', 'epoch': 'core'}}
        self.connections = []

    def core(self, path, **kwargs):
        self.connections.append((path, kwargs))
        return SimpleNamespace(hello=self.binding, close=lambda: None)

    def launch(self, env=None):
        # All inherited HERDR/auth/principal context is cleared; only synthetic values enter the wrapper.
        with patch.dict(os.environ, self.env if env is None else env, clear=True), \
             patch.object(runner, 'Core', self.core), \
             patch.object(runner, 'verify_bundle', return_value={'v': 1, 'launch': 'fresh', 'bundle_sha256': 'a' * 64}), \
             patch.object(runner.os, 'execvpe', side_effect=Executed) as execute, contextlib.redirect_stderr(io.StringIO()):
            try:
                result = runner.main(['--', 'pi1', '--session', '/private/saved.jsonl'])
            except Executed:
                return 'executed', execute.call_args
            return result, execute.call_args

    def test_installed_observer_only_exact_pi1_resume_and_no_full_authority(self):
        result, call = self.launch()
        self.assertEqual(result, 'executed')
        executable, argv, env = call.args
        self.assertEqual((executable, argv), ('pi1', ['pi1', '--session', '/private/saved.jsonl']))
        self.assertNotIn('-e', argv)
        for key in ('VQRO_AGENT', 'VQRO_PRINCIPAL', 'VQRO_EXTENSION', 'VQRO_EXTENSION_TOKEN', 'VQRO_HOST_CONTEXT'):
            self.assertNotIn(key, env)
        self.assertEqual(self.connections, [(self.env['VQRO_SOCKET'], {'observation_context': 'private-observation-proof'})])
        self.assertEqual(json.loads(env['VQRO_TIER1_ARTIFACTS']), {'v': 1, 'launch': 'fresh', 'bundle_sha256': 'a' * 64})
        self.assertEqual(env['PI_CODING_AGENT_DIR'], self.env['PI_CODING_AGENT_DIR'])

    def test_backend_missing_or_changed_installed_asset_never_executes(self):
        self.asset.write_bytes(b'changed asset')
        result, call = self.launch()
        self.assertEqual(result, 2)
        self.assertIsNone(call)
        self.assertEqual(self.connections, [])

    def test_absent_proof_never_falls_back_to_inherited_owner(self):
        env = dict(self.env); env.pop('VQRO_OBSERVATION_CONTEXT')
        result, call = self.launch(env)
        self.assertEqual(result, 2)
        self.assertIsNone(call)
        self.assertEqual(self.connections, [])

    def test_unverified_binding_never_executes(self):
        self.binding['observation']['verified'] = False
        result, call = self.launch()
        self.assertEqual(result, 2)
        self.assertIsNone(call)

    def test_alias_asset_refuses_before_reading_unrelated_path(self):
        original = self.asset.with_suffix('.original')
        self.asset.rename(original); self.asset.symlink_to(original)
        with self.assertRaises(ValueError): runner.verify_installed_asset(json.dumps(self.fact))


if __name__ == '__main__':
    unittest.main()
