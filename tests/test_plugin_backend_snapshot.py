"""Execution-host real reads of synthetic installed packages; no native execution."""
import copy
import os
import stat
from types import SimpleNamespace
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

    def test_any_extra_entry_directory_member_refuses_both_readers(self):
        from agent_integrations_assets import Unsupported
        folder = self.package.entry.parent
        for name, kind in (('index.js', 'file'), ('extra.ts', 'file'), ('subdir', 'directory'), ('link', 'link')):
            path = folder / name
            if kind == 'directory': path.mkdir()
            elif kind == 'link': path.symlink_to(self.package.entry)
            else: path.write_bytes(b'extra')
            try:
                with self.subTest(name=name):
                    with self.assertRaises(Unsupported): self.package.snapshot()
                    with self.assertRaises(backend.PackageChanged): self.verify()
            finally:
                path.rmdir() if kind == 'directory' else path.unlink()

    def test_retained_fd_membership_is_rechecked_after_byte_reads(self):
        original = backend._read
        created = False
        def drift(*args):
            nonlocal created
            result = original(*args)
            if not created:
                created = True
                (self.package.entry.parent / 'late.ts').write_bytes(b'late extra')
            return result
        with mock.patch.object(backend, '_read', side_effect=drift), mock.patch.object(backend.os, 'listdir', wraps=os.listdir) as listing:
            with self.assertRaises(backend.PackageChanged): self.verify()
        self.assertTrue(all(type(call.args[0]) is int for call in listing.call_args_list))

    def test_frontend_final_fresh_enumeration_refuses_late_extra(self):
        from agent_integrations_assets import Unsupported
        original = self.package.assets.files.read
        def drift(path, **kwargs):
            result = original(path, **kwargs)
            if Path(path) == self.package.entry:
                (self.package.entry.parent / 'late.ts').write_bytes(b'late')
            return result
        with mock.patch.object(self.package.assets.files, 'read', side_effect=drift):
            with self.assertRaises(Unsupported): self.package.snapshot()

    def test_identity_change_refuses_even_when_names_and_bytes_remain_identical(self):
        original = backend._read
        def drift(*args):
            result = original(*args)
            if str(args[0]) == self.desc['receipt']['path']:
                entry = self.package.entry
                replacement = entry.with_name('replacement')
                replacement.write_bytes(entry.read_bytes()); replacement.chmod(0o600)
                replacement.replace(entry)
            return result
        with mock.patch.object(backend, '_read', side_effect=drift):
            with self.assertRaises(backend.PackageChanged): self.verify()

    def test_shared_writable_state_or_native_ancestry_refuses_both_readers(self):
        from agent_integrations_assets import Unsupported
        for path in (self.state, self.package.entry.parent):
            old = path.stat().st_mode & 0o777
            path.chmod(0o777)
            try:
                with self.subTest(path=path):
                    with self.assertRaises(Unsupported): self.package.snapshot()
                    with self.assertRaises(backend.PackageChanged): self.verify()
            finally: path.chmod(old)

    def test_foreign_owner_refuses_but_sticky_system_ancestor_predicate_is_preserved(self):
        # Synthetic fstat owner/mode only: no chown, privilege, native process or live path.
        original = os.fstat
        target = self.state.stat()
        owner = os.getuid() + 1
        mode = target.st_mode
        def metadata(fd):
            result = original(fd)
            if (result.st_dev, result.st_ino) != (target.st_dev, target.st_ino): return result
            fields = {name: getattr(result, name) for name in dir(result) if name.startswith('st_')}
            return SimpleNamespace(**dict(fields, st_uid=owner, st_mode=mode))
        with mock.patch.object(os, 'fstat', side_effect=metadata):
            with self.assertRaises(backend.PackageChanged): self.verify()
            owner, mode = 0, stat.S_IFDIR | stat.S_ISVTX | 0o777
            self.verify()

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
