"""Disposable packaging only: no install script/runtime/core/native profile is executed."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('install_observer_assets', ROOT / 'scripts/install_observer_assets.py')
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)


class Packaging(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vq-observer-package-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        (self.source / 'extensions').mkdir(parents=True)
        for name in ('extensions/observer-qualifications.json', 'tests/test_plugin_staging.py',
                     'scripts/check.sh', 'docs/spec/vqro-plugin-v0.md', *assets.PI_ASSETS,
                     *(f'extensions/{name}' for name in ('vqro_plugin_plan.py', 'claude_plugin.py', 'codex_plugin.py'))):
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / name).read_bytes())
        self.binary = self.root / 'built-reporter'
        self.binary.write_bytes(b'private-built-fixture-not-executed')
        self.binary.chmod(0o755)
        self.destination = self.root / 'installed'

    def install(self, **kwargs):
        return assets.install(self.source, self.binary, self.destination, **kwargs)

    def test_check_has_no_writes(self):
        self.install(check=True, platform='linux')
        self.assertFalse(self.destination.exists())

    def test_measured_hashes_and_only_reviewed_native_tuple(self):
        self.install(platform='linux')
        catalogue = json.loads((self.destination / 'agent-integrations-assets.json').read_text())['legacy_identity']
        for name, version in (('pi', '0.87.0'), ('pi1', '1.5.2')):
            row = catalogue['runtimes'][name]
            self.assertTrue(row['qualified'])
            self.assertTrue(row['lifecycle_qualified'])
            self.assertEqual(row['versions'], [version])
            self.assertEqual(row['platforms'], ['linux'])
            self.assertEqual(row['plugin']['sha256'], assets.digest((self.destination / row['plugin']['path']).read_bytes()))
            self.assertEqual(row['evidence'][0]['resume'], 'qualified')
            self.assertEqual(row['evidence'][0]['native_mode'], 'tui')
            evidence = row['evidence'][0]
            references = [evidence['source']['path'], evidence['tests'], evidence['gate'],
                          *evidence['events'].values(), *evidence['reviews']]
            for reference in references:
                self.assertNotIn('#', reference, 'receipt ABI is a plain packaged path, not a new fragment resolver')
                self.assertTrue((self.destination / reference).is_file(), reference)
        for name in ('claude', 'codex'):
            row = catalogue['runtimes'][name]
            self.assertFalse(row['qualified'])
            self.assertFalse(row['lifecycle_qualified'])
            self.assertEqual(row['reporter']['sha256'], assets.digest(self.binary.read_bytes()))
        self.assertEqual((self.destination / 'observer-bin/vqro-session-report').read_bytes(), self.binary.read_bytes())

    def test_changed_source_never_inherits_reviewed_qualification(self):
        plugin = self.source / 'extensions/vqro-session.ts'
        plugin.write_bytes(plugin.read_bytes() + b'\n// changed source\n')
        files = assets.contents(self.source, self.binary, 'linux')
        catalogue = json.loads(files['agent-integrations-assets.json'][0])['legacy_identity']
        self.assertTrue(all(not row['qualified'] for row in catalogue['runtimes'].values()))

    def test_resume_is_separate_explicit_source_bound_qualification(self):
        path = self.source / 'extensions/observer-qualifications.json'
        proof = json.loads(path.read_text())
        # Removing the explicit capability never inherits it from lifecycle qualification.
        for runtime in ('pi', 'pi1'):
            proof['runtimes'][runtime].pop('saved_session_idle_resume_qualified', None)
        path.write_text(json.dumps(proof))
        catalogue = json.loads(assets.contents(self.source, self.binary, 'linux')['agent-integrations-assets.json'][0])['legacy_identity']
        for runtime in ('pi', 'pi1'):
            self.assertEqual(catalogue['runtimes'][runtime]['evidence'][0]['resume'], 'unqualified')
        proof['runtimes']['pi']['saved_session_idle_resume_qualified'] = True
        path.write_text(json.dumps(proof))
        catalogue = json.loads(assets.contents(self.source, self.binary, 'linux')['agent-integrations-assets.json'][0])['legacy_identity']
        self.assertEqual(catalogue['runtimes']['pi']['evidence'][0]['resume'], 'qualified')
        self.assertEqual(catalogue['runtimes']['pi1']['evidence'][0]['resume'], 'unqualified')
        plugin = self.source / 'extensions/vqro-session.ts'
        plugin.write_bytes(plugin.read_bytes() + b'//changed')
        catalogue = json.loads(assets.contents(self.source, self.binary, 'linux')['agent-integrations-assets.json'][0])['legacy_identity']
        self.assertFalse(catalogue['runtimes']['pi']['qualified'])
        self.assertEqual(catalogue['runtimes']['pi']['evidence'], [])

    def test_windows_and_macos_assets_are_packaged_but_not_qualified(self):
        for platform in ('win32', 'macos'):
            files = assets.contents(self.source, self.binary, platform)
            suffix = '.exe' if platform == 'win32' else ''
            self.assertIn('observer-bin/vqro-session-report' + suffix, files)
            self.assertTrue(all(not row['qualified'] for row in json.loads(files['agent-integrations-assets.json'][0])['legacy_identity']['runtimes'].values()))

    def test_catalogue_is_published_last(self):
        replacements = []
        original = assets.os.replace
        def replace(source, destination):
            replacements.append(Path(destination).name)
            return original(source, destination)
        with patch.object(assets.os, 'replace', replace):
            self.install(platform='linux')
        self.assertEqual(replacements[-1], 'agent-integrations-assets.json')

    def test_symlink_managed_target_aborts_before_copy(self):
        outside = self.root / 'unrelated'
        outside.write_text('preserve')
        self.destination.mkdir()
        (self.destination / 'vqro-session.ts').symlink_to(outside)
        with self.assertRaises(ValueError):
            self.install(platform='linux')
        self.assertEqual(outside.read_text(), 'preserve')
        self.assertFalse((self.destination / 'observer-bin').exists())

    def test_both_existing_installers_preflight_and_package(self):
        for name in ('dev-install.sh', 'dev-install.ps1'):
            source = (ROOT / 'scripts' / name).read_text()
            if name.endswith('.sh'):
                helper = (ROOT / 'scripts/extension_release.py').read_text()
                full = (ROOT / 'scripts/full_install.py').read_text().split('def run(', 1)[1]
                self.assertIn('observers.install(root, bin_dir / \'vqro-session-report\', destination)', helper)
                self.assertLess(full.index('r.package(root, staged, target)'), full.index('publish_binaries(r, target'))
            else:
                self.assertIn('vqro-session-report', source)
                self.assertEqual(source.count('scripts/install_observer_assets.py'), 2)
                self.assertIn('--check', source)


if __name__ == '__main__':
    unittest.main()
