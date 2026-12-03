"""Real private guarded reads; synthetic bytes/provenance, never native qualification."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_integrations_assets import Assets, Unsupported
from agent_integrations_store import Store
from vqro_plugin import parse_registry
from vqro_plugin_plan import package_bundle, render_native_entry
from test_vqro_plugin_plan import fixture
from test_vqro_plugin import catalogue as feature_catalogue


class InstalledPackage(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.sources = self.root / 'source'
        parsed, self.catalogue, data = fixture()
        self.value = copy.deepcopy(parsed['descriptor'])
        self.value['config_dir'] = str(self.root / 'native')
        self.value['executable_argv'] = list(getattr(self, 'executable_prefix', ['pi']))
        row = self.catalogue['runtimes']['pi']
        row['version_query_argv'] = ['{executable}', '--version'] if len(self.value['executable_argv']) == 1 else ['{executable}', '{script}', '--version']
        row['qualified_prefixes'] = [self.value['executable_argv']]
        self.value['installed_native_tuple'] = {'runtime': 'pi', 'version_stdout': '0.87.0', 'platform': 'linux',
            'native_mode': 'tui', 'activation_source': 'installed', 'profile_revision': self.value['revision'],
            'asset_revision': self.value['installed_asset_revision'], 'executable_identity': getattr(self, 'image_facts', [
                {'canonical_path': '/synthetic/pi', 'size': 1, 'mtime_ns': '1', 'sha256': 'a' * 64}])}
        parsed = parse_registry({'v': 2, 'profiles': [self.value]})['profiles']['p']
        self.catalogue['runtimes']['pi']['features'] = feature_catalogue()['runtimes']['pi']['features']
        self.store = Store(self.root / 'state')
        self.bundle = package_bundle(parsed, self.catalogue, data, str(self.root / 'state'))
        for name, body in data.items():
            self.put(self.sources / name, body, 0o600)
        self.files = []
        for write in self.bundle['writes']:
            self.put(Path(write['path']), write['data'], write['mode'])
            self.files.append({'path': write['path'], 'role': 'asset', 'mode': write['mode'], 'after_sha256': write['sha256'], 'shared': True})
        self.entry = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        from agent_integrations_files import digest
        body = render_native_entry(parsed, self.bundle)
        self.put(self.entry, body, 0o600)
        self.files.append({'path': str(self.entry), 'role': 'asset', 'mode': 0o600, 'after_sha256': digest(body)})
        private = copy.deepcopy(self.value); private['enabled'] = False
        self.receipt = {'v': 1, 'profile': private, 'state': 'installed-unobserved', 'files': self.files, 'fragments': {},
                        'installed_native_tuple': copy.deepcopy(self.value['installed_native_tuple'])}
        self.write_receipt()
        self.probes = []
        self.assets = Assets(self.sources, catalogue=self.catalogue, version_runner=lambda *args: self.probes.append(args))

    def put(self, path, data, mode):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)

    def write_receipt(self):
        self.put(self.store.receipt(self.value), json.dumps(self.receipt).encode(), 0o600)

    def snapshot(self, **kwargs):
        return self.assets.installed(self.value, self.store, **kwargs)

    def test_complete_canonical_set_and_state_only_policy_are_independent_of_restore(self):
        result = self.snapshot()
        self.assertTrue(result['bytes_verified'])
        self.assertFalse(result['native_loaded'])
        self.assertTrue(result['features']['state']['admitted'])
        self.assertFalse(result['features']['identity_restore']['admitted'])
        self.assertEqual(len(result['assets']), len(self.files))
        self.assertEqual({row['path'] for row in result['assets']}, {row['path'] for row in self.files})
        self.assertNotIn('data', result['receipt']['snapshot'])
        self.assertEqual(self.probes, [])
        with self.assertRaises(Unsupported): self.snapshot(require_resume=True)
        self.assertEqual(self.probes, [])

    def test_changed_module_never_inherits_entry_only_proof(self):
        target = Path(self.bundle['writes'][0]['path'])
        target.write_bytes(b'changed module')
        with self.assertRaises(Unsupported): self.snapshot()

    def test_changed_entry_plus_forged_receipt_hash_still_fails_canonical_renderer(self):
        from agent_integrations_files import digest
        self.entry.write_bytes(b'changed entry')
        self.files[-1]['after_sha256'] = digest(b'changed entry')
        self.write_receipt()
        with self.assertRaises(Unsupported): self.snapshot()

    def test_missing_extra_or_mode_changed_owned_asset_refuses(self):
        original = copy.deepcopy(self.files)
        for files in (original[:-1], original + [dict(original[0])]):
            self.receipt['files'] = files; self.write_receipt()
            with self.assertRaises(Unsupported): self.snapshot()
        self.receipt['files'] = original; self.write_receipt()
        Path(original[0]['path']).chmod(0o644)
        with self.assertRaises(Unsupported): self.snapshot()

    def test_source_mutation_tuple_mirror_and_root_loader_policy_refuse(self):
        first = self.bundle['writes'][0]['relative_path']
        path = self.sources / first
        original = path.read_bytes(); path.write_bytes(b'bad source')
        with self.assertRaises(Unsupported): self.snapshot()
        path.write_bytes(original)
        self.receipt['profile']['installed_native_tuple']['version_stdout'] = 'next'
        self.write_receipt()
        with self.assertRaises(Unsupported): self.snapshot()
        self.receipt['profile']['installed_native_tuple'] = copy.deepcopy(self.value['installed_native_tuple'])
        self.write_receipt()
        self.put(Path(self.value['config_dir']) / 'extensions/index.ts', b'shadow native discovery', 0o600)
        with self.assertRaises(Unsupported): self.snapshot()
        self.assertEqual(self.probes, [])

    def test_unqualified_prefix_descriptor_never_becomes_a_runtime_probe(self):
        self.catalogue['runtimes']['pi']['version_query_argv'] = ['{executable}', '--other']
        with self.assertRaises(Unsupported): self.snapshot()
        self.assertEqual(self.probes, [])

    def test_receipt_tuple_mirror_is_required_independently_of_profile_copy(self):
        self.receipt['installed_native_tuple']['version_stdout'] = 'changed'
        self.write_receipt()
        with self.assertRaises(Unsupported): self.snapshot()
        self.assertEqual(self.probes, [])

    def test_private_receipt_must_exist_and_be_current_before_any_native_repair(self):
        self.store.receipt(self.value).unlink()
        with self.assertRaises(Unsupported): self.snapshot()
        self.assertEqual(self.probes, [])
        self.assertTrue(self.entry.exists())


if __name__ == '__main__':
    unittest.main()
