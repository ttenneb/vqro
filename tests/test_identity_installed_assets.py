"""Synthetic private install receipts only; no native qualification/CLI/model calls."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_integrations_files import digest
import test_agent_integrations as fixtures


class InstalledVerification(unittest.TestCase):
    preview = fixtures.SettingsProfiles.preview
    install = fixtures.SettingsProfiles.install

    def setUp(self):
        fixtures.SettingsProfiles.setUp(self)
        row = self.catalogue['runtimes']['pi']
        row['lifecycle_qualified'] = True
        row['versions'] = ['0.87.0']
        row['evidence'][0]['version_stdout'] = '0.87.0'
        self.assets.version_runner = lambda value, home: '0.87.0'
        row['evidence'][0]['native_execution'] = 'private-native'  # SYNTHETIC fixture, never release evidence
        row['evidence'][0]['resume'] = 'qualified'
        self.install('pi-default')
        self.value = next(row for row in self.app.values() if row['id'] == 'pi-default')
        self.probes.clear()
        def forbidden(*args): self.fail('restore verification must not probe a runtime/version')
        self.assets.version_runner = forbidden

    def verify(self, **kwargs):
        return self.assets.installed(self.value, self.app.store, **kwargs)

    def test_exact_compiled_plugin_and_receipt_read_only(self):
        files = {path: path.read_bytes() for path in self.home.rglob('*') if path.is_file()}
        result = self.verify(require_resume=True)
        target = Path(result['asset']['path'])
        self.assertEqual(result['asset']['sha256'], digest(target.read_bytes()))
        self.assertNotEqual(result['asset']['sha256'], digest(self.plugin.read_bytes()))
        self.assertEqual({path: path.read_bytes() for path in self.home.rglob('*') if path.is_file()}, files)
        self.assertEqual(self.probes, [])

    def test_removed_or_changed_installed_plugin_refuses(self):
        target = Path(self.value['config_dir']) / 'extensions/vqro-session.ts'
        target.write_text('human changed plugin')
        with self.assertRaises(ValueError): self.verify(require_resume=True)
        self.assertEqual(target.read_text(), 'human changed plugin')

    def test_new_packaged_template_cannot_inherit_old_compiled_receipt(self):
        self.plugin.write_bytes(self.plugin.read_bytes() + b'\n// different code\n')
        self.catalogue['runtimes']['pi']['plugin']['sha256'] = digest(self.plugin.read_bytes())
        with self.assertRaises(ValueError): self.verify(require_resume=True)

    def test_lifecycle_does_not_infer_idle_saved_resume_qualification(self):
        self.catalogue['runtimes']['pi']['evidence'][0]['resume'] = 'unqualified'
        self.verify(require_resume=False)
        with self.assertRaises(ValueError): self.verify(require_resume=True)

    def test_each_native_shadow_or_ignore_input_refuses_without_evaluating_rules(self):
        for name in ('package.json', 'index.ts', 'index.js', '.gitignore', '.ignore', '.fdignore'):
            with self.subTest(name=name):
                path = Path(self.value['config_dir']) / 'extensions' / name
                path.write_bytes(b'')
                with self.assertRaises(ValueError): self.verify(require_resume=True)
                self.assertEqual(path.read_bytes(), b'')
                path.unlink()

    def test_native_extension_package_policy_or_unknown_settings_shape_refuses(self):
        settings = Path(self.value['config_dir']) / 'settings.json'
        for data in (b'not json', b'[]', b'{"extensions":null}', b'{"extensions":["other"]}',
                     b'{"extensions":["-extensions/vqro-session.ts"]}', b'{"packages":["provider"]}'):
            with self.subTest(data=data):
                settings.write_bytes(data)
                with self.assertRaises(ValueError): self.verify(require_resume=True)
                self.assertEqual(settings.read_bytes(), data)
        settings.unlink()

    def test_clean_empty_policy_dispatch_inputs_and_no_private_settings_bytes_returned(self):
        settings = Path(self.value['config_dir']) / 'settings.json'
        settings.write_text('{"extensions":[],"packages":[],"unrelated":"PRIVATE_NOT_RETURNED"}')
        # Native direct-sibling discovery does not read the ancestor config-dir ignore file.
        (Path(self.value['config_dir']) / '.gitignore').write_text('*')
        result = self.verify(require_resume=True)
        self.assertEqual(len(result['autoload']), 7)
        self.assertNotIn('PRIVATE_NOT_RETURNED', str(result))
        self.assertNotIn('data', result['autoload'][-1]['snapshot'])

    def test_disabled_profile_or_missing_private_receipt_refuses(self):
        self.value['enabled'] = False
        with self.assertRaises(ValueError): self.verify()
        self.value['enabled'] = True
        self.app.store.receipt(self.value).unlink()
        with self.assertRaises(ValueError): self.verify()


if __name__ == '__main__':
    unittest.main()
