"""Private real bytes; proves custody/name binding only, never native session content."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import identity_saved_file as saved


class SavedFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.native_id = '12345678-1234-1234-1234-123456789abc'

    def fixture(self, runtime):
        root = self.root / runtime
        path = (root / 'projects/work' / (self.native_id + '.jsonl') if runtime == 'claude' else
                root / 'sessions/2026/12/03' / ('rollout-2026-12-03-' + self.native_id + '.jsonl') if runtime == 'codex' else
                self.root / 'exact-pi-session')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'\xff\x00NOT JSON: private native session bytes, do not parse or publish'); path.chmod(0o600)
        return {'runtime': runtime, 'config_dir': str(root)}, {'id': self.native_id, 'file': str(path), 'cwd': str(self.root)}

    def test_four_runtime_exact_file_custody_without_transcript_parsing_or_retention(self):
        for runtime in ('pi', 'pi1', 'claude', 'codex'):
            profile, session = self.fixture(runtime)
            with mock.patch.object(saved.json, 'loads', side_effect=AssertionError('no native content parser')):
                value = saved.capture(profile, session); saved.verify(value, profile)
            self.assertNotIn('private native', repr(value))
            self.assertEqual(saved.reference(value).file, session['file'])

    def test_literal_name_and_runtime_root_binding_are_mandatory(self):
        for runtime in ('claude', 'codex'):
            profile, session = self.fixture(runtime)
            for changed in (dict(session, id='different'), dict(session, file=str(self.root / 'foreign.jsonl'))):
                with self.assertRaises(saved.SavedFileRefused): saved.capture(profile, changed)
            with self.assertRaises(saved.SavedFileRefused): saved.capture(dict(profile, config_dir=str(self.root / 'other')), session)

    def test_null_path_or_dto_or_new_wrapper_tag_never_establishes_saved_file_proof(self):
        profile, session = self.fixture('claude')
        for path in (None, '', 'relative', str(self.root / '..' / 'other')):
            with self.assertRaises(saved.SavedFileRefused): saved.capture(profile, dict(session, file=path))
        for value in ({'v': 1, 'launch': 'nonce', 'bundle_sha256': 'a' * 64}, saved.reference(saved.capture(profile, session))):
            with self.assertRaises(saved.SavedFileRefused): saved.verify(value, profile)

    def test_changed_bytes_or_mode_refuse_on_execution_host(self):
        profile, session = self.fixture('codex'); value = saved.capture(profile, session)
        path = Path(session['file']); old = path.read_bytes()
        path.write_bytes(b'changed')
        with self.assertRaises(saved.SavedFileRefused): saved.verify(value, profile)
        path.write_bytes(old); path.chmod(0o644)
        with self.assertRaises(saved.SavedFileRefused): saved.verify(value, profile)

    def test_symlink_and_shared_writable_ancestor_refuse(self):
        profile, session = self.fixture('claude'); path = Path(session['file'])
        old = path.with_name('original'); path.rename(old); path.symlink_to(old)
        with self.assertRaises(saved.SavedFileRefused): saved.capture(profile, session)
        path.unlink(); old.rename(path)
        path.parent.chmod(0o777)
        with self.assertRaises(saved.SavedFileRefused): saved.capture(profile, session)

    def test_descriptor_session_or_config_substitution_refuses_before_read(self):
        profile, session = self.fixture('claude'); value = saved.capture(profile, session)
        for field in ('session_id', 'cwd', 'config_dir'):
            changed = copy.deepcopy(value); changed[field] = 'substituted'
            with self.assertRaises(saved.SavedFileRefused): saved.validate(changed, profile, session)


if __name__ == '__main__': unittest.main()
