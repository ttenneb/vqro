"""Real private backend helper reads, no script execution or live/default root."""
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import plugin_testing_context as context


class BackendSelectors(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve(); self.extensions = self.root / 'extensions'; self.extensions.mkdir()
        self.state = self.root / 'state'; self.state.mkdir()
        for name in context.FILES:
            path = self.extensions / name; path.write_bytes(('private never executed:' + name).encode()); path.chmod(0o600)
        self.ext = SimpleNamespace(info={'socket': '/private/core.sock', 'state_dir': str(self.state)})
        self.value = context.capture(self.ext, self.extensions)
        self.env = dict(zip(context.SELECTORS, (str(self.extensions), str(self.state), '/private/core.sock')),
                        VQRO_SOCKET='/private/core.sock')

    def test_actual_helper_byte_set_and_managed_selectors_without_copy_or_resolution_fallback(self):
        result = context.verify(self.value, self.state, self.env)
        self.assertEqual(result, {key: self.env[key] for key in context.SELECTORS})
        self.assertEqual(set(self.extensions.iterdir()), {self.extensions / name for name in context.FILES})
        self.assertNotIn('private never executed', repr(self.value))

    def test_socket_state_or_explicit_selector_mismatch_refuses_before_helper_reads(self):
        for env, state in ((dict(self.env, VQRO_SOCKET='/foreign'), self.state),
                           (dict(self.env, VQRO_TESTING_EXTENSIONS_DIR='/foreign'), self.state),
                           (self.env, self.root / 'other')):
            with self.assertRaises(ValueError): context.verify(self.value, state, env)

    def test_changed_backend_helper_and_missing_or_duplicate_set_refuse(self):
        path = self.extensions / 'testing_unit.py'; path.write_bytes(b'changed')
        with self.assertRaises(ValueError): context.verify(self.value, self.state, self.env)
        for rows in (self.value['files'][:-1], self.value['files'][:-1] + [self.value['files'][0]]):
            changed = copy.deepcopy(self.value); changed['files'] = rows
            with self.assertRaises(ValueError): context.verify(changed, self.state, self.env)

    def test_shared_writable_ancestor_and_symlink_helper_refuse(self):
        self.extensions.chmod(0o777)
        with self.assertRaises(ValueError): context.verify(self.value, self.state, self.env)
        self.extensions.chmod(0o700)
        path = self.extensions / 'testing_unit.py'; target = self.root / 'retired'; path.rename(target); path.symlink_to(target)
        with self.assertRaises(ValueError): context.verify(self.value, self.state, self.env)


if __name__ == '__main__': unittest.main()
