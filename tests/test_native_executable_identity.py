"""Private byte fixtures only; no real executables, CLI probes or native sessions."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import native_executable_identity as images


class NativeImages(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.loader, self.script = self.root / 'loader', self.root / 'script.js'
        self.loader.write_bytes(b'not an executable: loader fixture')
        self.script.write_bytes(b'not a runnable script: fixture')
        self.prefix = [str(self.loader), str(self.script)]
        self.recorded = images.capture(self.prefix)

    def test_exact_ordered_loader_and_script_positive_without_any_process(self):
        with patch('subprocess.Popen', side_effect=AssertionError('must not execute')):
            self.assertIsNone(images.verify(self.prefix, self.recorded))
        self.assertEqual([row['canonical_path'] for row in self.recorded], self.prefix)
        self.assertTrue(all(isinstance(row['mtime_ns'], str) for row in self.recorded))

    def test_changed_script_or_loader_is_refused_even_if_other_file_unchanged(self):
        for target in (self.loader, self.script):
            before = target.read_bytes()
            metadata = target.stat()
            target.write_bytes(b'x' * len(before))
            # Same metadata cannot hide changed content: the SHA still differs.
            os.utime(target, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
            with self.assertRaisesRegex(images.NativeIdentityError, '^runtime_changed$'):
                images.verify(self.prefix, self.recorded)
            target.write_bytes(before)
            os.utime(target, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))

    def test_mtime_change_and_missing_prefix_member_refuse(self):
        before = self.script.stat()
        os.utime(self.script, ns=(before.st_atime_ns, before.st_mtime_ns + 1000000))
        with self.assertRaises(images.NativeIdentityError):
            images.verify(self.prefix, self.recorded)
        self.script.unlink()
        with self.assertRaises(images.NativeIdentityError):
            images.verify(self.prefix, self.recorded)

    def test_retargeted_path_rejected_before_reading_new_target(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.script)
        prefix = [str(self.loader), str(alias)]
        expected = images.capture(prefix)
        other = self.root / 'unapproved-target'
        other.write_bytes(b'NEVER READ THIS')
        alias.unlink(); alias.symlink_to(other)
        with patch.object(images.os, 'read', side_effect=AssertionError('path mismatch must precede byte read')):
            with self.assertRaisesRegex(images.NativeIdentityError, '^runtime_changed$'):
                images.verify(prefix, expected)

    def test_wrong_count_order_hash_and_unbounded_size_never_degrade_to_first_image(self):
        for expected in (self.recorded[:1], list(reversed(self.recorded))):
            with self.assertRaises(images.NativeIdentityError):
                images.verify(self.prefix, expected)
        for key, value in [('size', 0), ('mtime_ns', 1), ('sha256', 'not-a-digest')]:
            expected = copy.deepcopy(self.recorded)
            expected[1][key] = value
            with self.assertRaisesRegex(images.NativeIdentityError, '^runtime_identity_invalid$'):
                images.verify(self.prefix, expected)
        with patch.object(images, 'MAX_IMAGE_BYTES', 4):
            with self.assertRaises(images.NativeIdentityError):
                images.capture(self.prefix)

    def test_path_lookup_uses_only_the_explicit_child_environment(self):
        self.loader.chmod(0o700)
        expected = images.capture(['loader'], env={'PATH': str(self.root)})
        images.verify(['loader'], expected, env={'PATH': str(self.root)})
        with self.assertRaises(images.NativeIdentityError):
            images.verify(['loader'], expected, env={'PATH': str(self.root / 'missing')})

    def test_expired_deadline_is_refusal_not_truncated_success(self):
        with patch.object(images, 'DEADLINE_SECONDS', -1):
            with self.assertRaises(images.NativeIdentityError):
                images.capture(self.prefix)


if __name__ == '__main__':
    unittest.main()
