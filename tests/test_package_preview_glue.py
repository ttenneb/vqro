"""Explicit Preview orchestration with private files and fake version runner only.

Synthetic layout/feature evidence is NOT runtime or release qualification.
"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_integrations_assets import Assets, Unsupported
from agent_integrations_store import Store
from agent_integrations_files import digest
from test_vqro_plugin_plan import fixture
import vqro_plugin_plan as compiler


class PackagePreview(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vqro-package-preview-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / 'source'; self.source.mkdir(mode=0o700)
        self.native = self.root / 'native'; self.native.mkdir(mode=0o700)
        self.exe = self.root / 'native-executable'; self.exe.write_bytes(b'private dummy, never executed'); self.exe.chmod(0o700)
        parsed, self.catalogue, self.data = fixture()
        self.value = dict(parsed['descriptor'], enabled=False, installed_asset_revision='',
                          package={'id': 'vqro.pi', 'version': ''}, config_dir=str(self.native), executable_argv=[str(self.exe)])
        self.row = self.catalogue['runtimes']['pi']
        self.row['version_query_argv'] = ['{executable}', '--version']
        self.row['qualified_prefixes'] = []
        self.row['install_layouts'] = [self.layout('pi', compiler.PI_ENTRY)]
        self.stage()
        self.calls = []
        def version(value, home):
            self.calls.append(value['_version_query_argv'])
            return '0.87.0'
        self.assets = Assets(self.source, catalogue=self.catalogue, version_runner=version)
        self.store = Store(self.root / 'state')

    def layout(self, runtime, entry):
        return {'runtime': runtime, 'version_stdout': '0.87.0', 'platform': 'linux', 'native_mode': 'tui',
                'asset_revision': 'bundle-1', 'source': {'path': entry, 'sha256': digest(self.data[entry])},
                'events': {'start': 'fixture/start', 'end': 'fixture/end', 'unknown': 'fixture/unknown'},
                'tests': 'fixture/tests', 'gate': 'fixture/gate', 'reviews': ['fixture/review'],
                'native_trust': {'state': 'not-applicable', 'evidence': []},
                'native_execution': 'fixture-only', 'resume': 'unqualified'}

    def stage(self):
        for name, data in self.data.items():
            path = self.source / name; path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.write_bytes(data); path.chmod(0o600)

    def test_fresh_tuple_exact_paths_and_update(self):
        plan = self.assets.build(self.value, self.store, self.root)
        self.assertEqual(self.calls, [[str(self.exe), '--version']])
        self.assertEqual(plan['profile']['revision'], self.value['revision'])
        self.assertEqual(plan['profile']['installed_native_tuple']['executable_identity'][0]['canonical_path'], str(self.exe))
        self.assertTrue(plan['verify_installed'])
        self.assertTrue(all(str(self.source) in row['path'] or str(self.native) in row['path'] for row in plan['sources']))
        record = self.store.install(plan, lambda value: None)
        new = copy.deepcopy(record['profile']); new['revision'] += 1
        update = self.assets.build(new, self.store, self.root)
        self.assertIsNotNone(update['replaces_profile'])
        self.assertEqual(update['profile']['installed_native_tuple']['profile_revision'], new['revision'])
        self.store.install(update, lambda value: None)

    def test_idempotent_preview_does_not_query_or_capture(self):
        record = self.store.install(self.assets.build(self.value, self.store, self.root), lambda value: None)
        self.calls.clear()
        with mock.patch('native_executable_identity.capture', side_effect=AssertionError('capture on unchanged installed Preview')):
            plan = self.assets.build(record['profile'], self.store, self.root)
        self.assertIn('already_installed', plan)
        self.assertEqual(self.calls, [])

    def test_missing_layout_or_unknown_prefix_refuses_before_query(self):
        for mutation in ('layout', 'prefix'):
            saved = copy.deepcopy(self.row)
            if mutation == 'layout': self.row['install_layouts'] = []
            else: self.row['version_query_argv'] = ['guessed', '--version']
            with self.subTest(mutation=mutation), mock.patch('native_executable_identity.capture', side_effect=AssertionError('early capture')):
                with self.assertRaises(Unsupported): self.assets.build(self.value, self.store, self.root)
            self.row.clear(); self.row.update(saved)
        self.assertEqual(self.calls, [])

    def test_source_mutation_or_missing_preserved_path_has_no_parent_fallback(self):
        path = self.source / compiler.PI_ENTRY
        original = path.read_bytes(); path.write_bytes(original + b'changed')
        with self.assertRaises(Unsupported): self.assets.build(self.value, self.store, self.root)
        path.unlink(); (self.source / 'vqro-plugin-entry.ts').write_bytes(original)
        with self.assertRaises(Unsupported): self.assets.build(self.value, self.store, self.root)
        self.assertEqual(self.calls, [])

    def test_changed_image_during_fake_query_refuses(self):
        def changed(value, home):
            self.exe.write_bytes(b'changed image, never executed')
            return '0.87.0'
        self.assets.version_runner = changed
        with self.assertRaises(Unsupported): self.assets.build(self.value, self.store, self.root)
        self.assertFalse(self.store.root.exists())

    def test_extra_native_child_entry_refuses_without_deletion_or_query(self):
        child = self.native / 'extensions/vqro'; child.mkdir(parents=True, mode=0o700)
        path = child / 'package.json'; path.write_text('{"pi":{"extensions":["shadow.ts"]}}')
        with self.assertRaises(Unsupported): self.assets.build(self.value, self.store, self.root)
        self.assertTrue(path.exists()); self.assertEqual(self.calls, [])

    def test_disabled_codex_native_policy_refuses_before_capture_or_query(self):
        self.value.update(runtime='codex', family='codex', package={'id': 'vqro.codex', 'version': ''})
        self.data = {compiler.REPORTER: b'fixture reporter never executed'}
        self.row = {'family': 'codex', 'package': {'id': 'vqro.codex', 'version': '0.1.0', 'asset_revision': 'bundle-1'},
                    'version_query_argv': ['{executable}', '--version'], 'qualified_prefixes': [],
                    'assets': [{'path': compiler.REPORTER, 'role': 'reporter', 'sha256': digest(self.data[compiler.REPORTER])}],
                    'install_layouts': [self.layout('codex', compiler.REPORTER)], 'features': {}}
        self.catalogue['runtimes'] = {'codex': self.row}; self.stage()
        (self.native / 'config.toml').write_text('[features]\nhooks=false\n')
        with mock.patch('native_executable_identity.capture', side_effect=AssertionError('capture under disabled native policy')):
            with self.assertRaises(Unsupported): self.assets.build(self.value, self.store, self.root)
        self.assertEqual(self.calls, [])

    def test_receipt_changes_during_fake_query_cannot_be_readmitted(self):
        record = self.store.install(self.assets.build(self.value, self.store, self.root), lambda value: None)
        new = copy.deepcopy(record['profile']); new['revision'] += 1
        native = self.native / 'extensions/vqro/index.ts'; before = native.read_bytes()
        def raced(value, home):
            path = self.store.receipt(new); body = json.loads(path.read_bytes())
            body['profile']['executable_argv'] = ['changed identity']; path.write_text(json.dumps(body))
            return '0.87.0'
        self.assets.version_runner = raced
        with self.assertRaises(ValueError): self.assets.build(new, self.store, self.root)
        self.assertEqual(native.read_bytes(), before)


if __name__ == '__main__': unittest.main()
