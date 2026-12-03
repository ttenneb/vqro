"""Execution-host real reads of synthetic installed packages; no native execution."""
import copy
from pathlib import Path
import unittest
from unittest import mock
import test_plugin_installed_snapshot as fixtures
import plugin_installed_backend as backend
from agent_integrations_installed import restore_metadata


class BackendSnapshot(unittest.TestCase):
    def setUp(self):
        self.package = fixtures.InstalledPackage()
        self.package.setUp()
        self.addCleanup(self.package.doCleanups)
        self.snapshot = self.package.snapshot()
        self.desc = backend.descriptor(self.snapshot)
        self.state = self.package.root / 'state'

    def verify(self):
        backend.verify(self.desc, self.state)

    def test_complete_real_asset_registration_policy_and_receipt_reads(self):
        with mock.patch.object(backend, '_read', wraps=backend._read) as reads:
            self.verify()
        expected = {row['path'] for row in self.desc['assets'] + self.desc['policy']}
        expected.add(self.desc['receipt']['path'])
        self.assertEqual({str(call.args[0]) for call in reads.call_args_list}, expected)

    def test_every_module_change_refuses_not_just_entry_change(self):
        for write in self.package.bundle['writes']:
            path = Path(write['path'])
            original = path.read_bytes()
            try:
                path.write_bytes(b'changed')
                with self.subTest(asset=write['relative_path']), self.assertRaises(backend.PackageChanged): self.verify()
            finally:
                path.write_bytes(original)

    def test_registration_change_and_new_autoload_shadow_refuse(self):
        entry = self.package.entry
        original = entry.read_bytes()
        entry.write_bytes(b'changed registration')
        with self.assertRaises(backend.PackageChanged): self.verify()
        entry.write_bytes(original)
        shadow = entry.parent.parent / 'index.ts'
        shadow.write_bytes(b'new shadow after frontend read')
        with self.assertRaises(backend.PackageChanged): self.verify()

    def test_child_package_redirect_refuses_frontend_and_execution_host(self):
        from agent_integrations_assets import Unsupported
        child = self.package.entry.parent / 'package.json'
        child.write_text('{"pi":{"extensions":["./shadow.ts"]}}')
        child.with_name('shadow.ts').write_text('export default function shadow() {}')
        with self.assertRaises(Unsupported): self.package.snapshot()
        with self.assertRaises(backend.PackageChanged): self.verify()

    def test_private_receipt_change_refuses(self):
        self.package.store.receipt(self.package.value).write_bytes(b'changed receipt')
        with self.assertRaises(backend.PackageChanged): self.verify()

    def test_foreign_missing_duplicate_paths_and_wrong_state_refuse_before_asset_reads(self):
        original = copy.deepcopy(self.desc)
        for mutation in ('foreign', 'missing', 'duplicate', 'state'):
            self.desc = copy.deepcopy(original)
            if mutation == 'foreign': self.desc['assets'][0]['path'] = str(self.package.root / 'foreign')
            elif mutation == 'missing': self.desc['assets'].pop()
            elif mutation == 'duplicate': self.desc['assets'][0] = self.desc['assets'][1]
            else: self.desc['state_root'] = str(self.package.root / 'other')
            with self.subTest(mutation=mutation), mock.patch.object(backend, '_read') as reads:
                with self.assertRaises(backend.PackageChanged): self.verify()
                reads.assert_not_called()

    def test_symlink_or_mode_drift_is_not_byte_equivalence(self):
        path = Path(self.package.bundle['writes'][0]['path'])
        path.chmod(0o644)
        with self.assertRaises(backend.PackageChanged): self.verify()
        path.chmod(0o600)
        target = path.with_name('relocated')
        path.rename(target); path.symlink_to(target)
        with self.assertRaises(backend.PackageChanged): self.verify()

    def test_state_only_snapshot_is_not_identity_restore_admission(self):
        with self.assertRaises(ValueError): restore_metadata(self.snapshot)


if __name__ == '__main__': unittest.main()
