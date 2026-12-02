"""Private artifact staging only: no core, runtime, login, profile or model."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import tier1_assets as assets


@unittest.skipUnless(assets._secure_supported(), 'requires secure POSIX directory descriptors')
class BundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vqro-assets-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'state'
        self.root.mkdir(mode=0o700)
        self.source = self.base / 'source'
        self.source.write_bytes(b'complete native bytes\x00\xff')
        self.other = self.base / 'other'
        self.other.write_bytes(b'other')

    def bundle(self, nonce='nonce', files=None, **kw):
        return assets.stage_bundle(self.root, nonce, files if files is not None else {'pkg/module.py': self.source}, **kw)

    def assert_no_temporary(self):
        bundles = self.root / 'tier1' / 'bundles'
        if bundles.exists():
            self.assertFalse(any(path.name.startswith('.') for path in bundles.iterdir()))

    def test_complete_bytes_manifest_hash_modes_and_exact_supplied_root(self):
        before = self.source.stat()
        with patch.dict(os.environ, {'VQRO_STATE_DIR': str(self.base / 'not-selected')}):
            result = self.bundle(files={'pkg/module.py': self.source, 'bin/helper': self.other}, executables=['bin/helper'])
        self.assertEqual(set(result), {'root', 'manifest', 'manifest_sha256', 'paths', 'nonce'})
        self.assertEqual(result['root'], self.root / 'tier1' / 'bundles' / 'nonce')
        self.assertFalse((self.base / 'not-selected').exists())
        encoded = result['manifest'].read_bytes()
        self.assertEqual(result['manifest_sha256'], hashlib.sha256(encoded).hexdigest())
        manifest = json.loads(encoded)
        self.assertEqual(set(manifest), {'v', 'nonce', 'files'})
        self.assertEqual((manifest['v'], manifest['nonce']), (1, 'nonce'))
        for record in manifest['files']:
            self.assertEqual(set(record), {'path', 'sha256', 'size', 'executable'})
            copied = result['paths'][record['path']].read_bytes()
            self.assertEqual(record['size'], len(copied))
            self.assertEqual(record['sha256'], hashlib.sha256(copied).hexdigest())
            self.assertEqual(record['executable'], record['path'] == 'bin/helper')
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(result['paths'][record['path']].stat().st_mode),
                                 0o700 if record['executable'] else 0o600)
        if os.name != 'nt':
            for path in (self.root / 'tier1', result['root'].parent, result['root'], result['root'] / 'pkg', result['root'] / 'bin'):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(result['manifest'].stat().st_mode), 0o600)
        self.assertEqual(self.source.read_bytes(), b'complete native bytes\x00\xff')
        self.assertEqual(self.source.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.source.stat().st_mode, before.st_mode)
        self.assert_no_temporary()

    def test_paths_and_nonce_reject_traversal_portability_and_manifest_collisions(self):
        for name in ('/absolute', '../escape', 'pkg/../escape', 'pkg//x', './x', 'a\\b', 'C:/x',
                     'NUL', 'pkg/CON.txt', 'trailing.', '', 'manifest.json', 'MANIFEST.JSON'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.bundle(files={name: self.source})
        for nonce in ('../escape', '/absolute', '', '.hidden', 'a/b', 'C:', 'CON', 'a' * 65):
            with self.subTest(nonce=nonce), self.assertRaises(ValueError):
                self.bundle(nonce=nonce)
        for files in ({'A': self.source, 'a': self.other}, {'pkg': self.source, 'pkg/x': self.other}):
            with self.assertRaises(ValueError):
                self.bundle(files=files)
        with self.assertRaises(ValueError):
            self.bundle(executables=['absent'])
        self.assertFalse((self.base / 'escape').exists())

    def test_missing_nonregular_and_copy_failure_leave_no_partial_publication(self):
        for source in (self.base / 'missing', self.base):
            with self.subTest(source=source), self.assertRaises((FileNotFoundError, ValueError)):
                self.bundle(files={'first': self.other, 'second': source})
            self.assertFalse((self.root / 'tier1' / 'bundles' / 'nonce').exists())
            self.assert_no_temporary()
        kept = self.bundle('kept')
        original = assets._copy_regular
        count = 0
        def copy(source, destination, executable, remaining):
            nonlocal count
            count += 1
            self.assertFalse((self.root / 'tier1' / 'bundles' / 'failed').exists(), 'never expose partial bytes')
            if count == 2:
                raise OSError('synthetic copy failure')
            return original(source, destination, executable, remaining)
        with patch.object(assets, '_copy_regular', side_effect=copy), self.assertRaises(OSError):
            self.bundle('failed', {'first': self.source, 'second': self.other})
        self.assertEqual(kept['paths']['pkg/module.py'].read_bytes(), self.source.read_bytes())
        self.assertFalse((self.root / 'tier1' / 'bundles' / 'failed').exists())
        self.assert_no_temporary()

    def test_bounded_counts_file_total_and_manifest_bytes(self):
        cases = [('MAX_FILES', 1, {'a': self.source, 'b': self.other}),
                 ('MAX_FILE_BYTES', 1, {'a': self.source}),
                 ('MAX_TOTAL_BYTES', len(self.source.read_bytes()), {'a': self.source, 'b': self.other}),
                 ('MAX_MANIFEST_BYTES', 1, {'a': self.source})]
        for limit, value, files in cases:
            with self.subTest(limit=limit), patch.object(assets, limit, value), self.assertRaises(ValueError):
                self.bundle(files=files)
            self.assertFalse((self.root / 'tier1' / 'bundles' / 'nonce').exists())
            self.assert_no_temporary()

    def test_nonce_collision_never_overwrites_empty_or_complete_destination(self):
        first = self.bundle()
        manifest = first['manifest'].read_bytes()
        with self.assertRaises(FileExistsError):
            self.bundle(files={'different': self.other})
        self.assertEqual(first['manifest'].read_bytes(), manifest)
        empty = first['root'].parent / 'empty'
        empty.mkdir()
        with self.assertRaises(FileExistsError):
            self.bundle('empty')
        self.assertEqual(list(empty.iterdir()), [])
        self.assert_no_temporary()

    @unittest.skipIf(os.name == 'nt', 'symlink creation requires Windows developer privilege')
    def test_source_and_destination_symlinks_cannot_escape(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (self.base / 'linked-source').symlink_to(self.source)
        with self.assertRaises(ValueError):
            self.bundle(files={'source': self.base / 'linked-source'})
        (self.root / 'tier1' / 'bundles' / 'linked').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(FileExistsError):
            self.bundle('linked')
        self.assertEqual(list(outside.iterdir()), [])
        linked_root = self.base / 'linked-root'
        linked_root.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            assets.stage_bundle(linked_root, 'x', {'x': self.source})
        other_root = self.base / 'other-state'
        other_root.mkdir()
        (other_root / 'tier1').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            assets.stage_bundle(other_root, 'x', {'x': self.source})
        self.assertEqual(list(outside.iterdir()), [])
        self.assert_no_temporary()

    def test_parent_swap_during_copy_never_writes_or_cleans_outside(self):
        outside = self.base / 'outside'
        outside.mkdir()
        sentinel = outside / 'sentinel'
        sentinel.write_bytes(b'outside must not change')
        retired = self.root / 'retired-tier1'
        original = assets._copy_regular
        outside_stage = None
        copies = 0
        def swap(source, destination, executable, remaining):
            nonlocal copies, outside_stage
            result = original(source, destination, executable, remaining)
            copies += 1
            if copies == 1:
                (self.root / 'tier1').rename(retired)
                temporary = next(path for path in (retired / 'bundles').iterdir()
                                 if path.name.startswith('.nonce-'))
                # Mirror the pathname target: the old path-based implementation could write here.
                outside_stage = outside / 'bundles' / temporary.name
                outside_stage.mkdir(parents=True)
                outside.chmod(0o755)
                outside_stage.parent.chmod(0o755)
                outside_stage.chmod(0o755)
                (self.root / 'tier1').symlink_to(outside, target_is_directory=True)
            return result
        with patch.object(assets, '_copy_regular', side_effect=swap), self.assertRaises(ValueError):
            self.bundle(files={'a/first': self.source, 'b/second': self.other})
        self.assertEqual(copies, 2, 'later copies still use the original anchored directory')
        self.assertEqual(sentinel.read_bytes(), b'outside must not change')
        self.assertEqual(list(outside_stage.iterdir()), [], 'no bytes or manifest reached the symlink target')
        self.assertTrue(outside_stage.exists(), 'cleanup must not touch the outside mirror either')
        for path in (outside, outside_stage.parent, outside_stage):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o755, 'no pathname chmod outside the anchor')
        self.assertEqual(list((retired / 'bundles').iterdir()), [], 'own unpublished temp and reservation removed by fd')
        (self.root / 'tier1').unlink()
        retired.rename(self.root / 'tier1')
        self.assert_no_temporary()

    def test_competing_stagers_for_same_nonce_do_not_replace_publication(self):
        entered, release = threading.Event(), threading.Event()
        errors, results = [], []
        original = assets._copy_regular
        def blocked(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('test release missing')
            return original(*args)
        def stage():
            try:
                results.append(self.bundle())
            except Exception as error:
                errors.append(error)
        with patch.object(assets, '_copy_regular', side_effect=blocked):
            worker = threading.Thread(target=stage)
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(FileExistsError):
                    self.bundle()
            finally:
                release.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assert_no_temporary()


class UnsupportedPlatformTests(unittest.TestCase):
    def test_unsupported_secure_dirfd_platform_refuses_before_any_writes(self):
        with tempfile.TemporaryDirectory(prefix='vqro-assets-unsupported-') as temporary:
            root = Path(temporary)
            source = root / 'source'
            source.write_bytes(b'unchanged')
            with patch.object(assets, '_secure_supported', return_value=False), self.assertRaises(NotImplementedError):
                assets.stage_bundle(root, 'nonce', {'file': source})
            self.assertEqual(list(root.iterdir()), [source])
            self.assertEqual(source.read_bytes(), b'unchanged')


if __name__ == '__main__':
    unittest.main()
