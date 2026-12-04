"""Synthetic Claude package/registration with real guarded reads, no native process."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from test_vqro_plugin import profile
from agent_integrations_assets import Assets, Unsupported
from agent_integrations_store import Store
from agent_integrations_files import digest
from claude_plugin import build_hooks
from plugin_installed_backend import descriptor, verify, PackageChanged
from vqro_plugin import parse_registry
from vqro_plugin_plan import package_bundle, reporter_command


class ClaudeSnapshot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.value = profile()
        self.value.update(runtime='claude', family='claude-code')
        self.value['config_dir'] = str(self.root / 'native')
        self.value['executable_argv'] = ['claude']
        self.value['package']['id'] = 'vqro.claude-code'
        self.value['installed_native_tuple'] = {'runtime': 'claude', 'version_stdout': '2.1.329 (Claude Code)',
            'platform': 'linux', 'native_mode': 'tui', 'activation_source': 'installed',
            'profile_revision': self.value['revision'], 'asset_revision': self.value['installed_asset_revision'],
            'executable_identity': [{'canonical_path': '/synthetic/claude', 'size': 1, 'mtime_ns': '1', 'sha256': 'a' * 64}]}
        parsed = parse_registry({'v': 2, 'profiles': [self.value]})['profiles']['p']
        reporter = 'observer-bin/vqro-session-report'
        data = b'synthetic reporter bytes, never executed'
        catalogue = {'v': 2, 'runtimes': {'claude': {'family': 'claude-code',
            'package': dict(self.value['package'], asset_revision=self.value['installed_asset_revision']),
            'version_query_argv': ['{executable}', '--version'],
            'assets': [{'path': reporter, 'role': 'reporter', 'sha256': digest(data)}]}}}
        self.bundle = package_bundle(parsed, catalogue, {reporter: data}, str(self.root / 'state'))
        source = self.root / 'source'; self.put(source / reporter, data, 0o700)
        files = []
        for row in self.bundle['writes']:
            self.put(Path(row['path']), row['data'], row['mode'])
            files.append({'path': row['path'], 'role': 'asset', 'mode': row['mode'], 'after_sha256': row['sha256']})
        fragments = build_hooks(parsed, parsed['features'], {'command': reporter_command(parsed, self.bundle)})
        self.native = Path(self.value['config_dir']) / 'settings.json'
        native = json.dumps({'env': {'PRIVATE': 'do-not-publish'}, 'hooks': {event: [node] for event, node in fragments.items()}}).encode()
        self.put(self.native, native, 0o600)
        files.append({'path': str(self.native), 'role': 'config', 'mode': 0o600, 'after_sha256': digest(native)})
        self.store = Store(self.root / 'state')
        private = copy.deepcopy(self.value); private['enabled'] = False
        receipt = {'v': 1, 'profile': private, 'installed_native_tuple': copy.deepcopy(self.value['installed_native_tuple']),
                   'state': 'installed-unobserved', 'files': files, 'fragments': fragments}
        self.put(self.store.receipt(self.value), json.dumps(receipt).encode(), 0o600)
        self.assets = Assets(source, catalogue=catalogue, version_runner=lambda *args: self.fail('native version query forbidden'))

    def put(self, path, data, mode):
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data); path.chmod(mode)

    def snapshot(self): return self.assets.installed(self.value, self.store)

    def test_actual_frontend_and_execution_host_read_complete_hook_package_without_private_config_echo(self):
        snapshot = self.snapshot()
        self.assertTrue(snapshot['bytes_verified']); self.assertFalse(snapshot['native_loaded'])
        self.assertEqual(len(snapshot['assets']), 2)
        self.assertNotIn('do-not-publish', json.dumps(snapshot))
        verify(descriptor(snapshot), self.root / 'state')

    def test_native_policy_or_registration_drift_refuses_without_repair(self):
        snapshot = self.snapshot()
        value = json.loads(self.native.read_bytes()); value['disableAllHooks'] = True
        self.native.write_text(json.dumps(value))
        with self.assertRaises(Unsupported): self.snapshot()
        with self.assertRaises(PackageChanged): verify(descriptor(snapshot), self.root / 'state')
        self.assertTrue(json.loads(self.native.read_bytes())['disableAllHooks'])


if __name__ == '__main__': unittest.main()
