import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import identity_restore
import tier1
from vqro_ext import VqroError


class Confirmation(unittest.TestCase):
    def setUp(self):
        self.session = {'id': 'native', 'cwd': '/original/work', 'file': '/private/session.jsonl'}
        self.cut = {'profile': {'id': 'pi1', 'revision': 4}, 'selection': {'session': self.session}}
        self.observed = {'resource': 'new', 'profile': copy.deepcopy(self.cut['profile']), 'selection': {
            'session': copy.deepcopy(self.session), 'artifacts': {'v': 1, 'launch': 'fresh', 'bundle_sha256': 'a' * 64}}}
        self.state = 'live'
        self.calls = []
        def call(method, args):
            self.calls.append((method, args))
            self.assertEqual((method, args), ('resource.list', {'id': 'new'}))
            return {'resources': [{'id': 'new', 'state': self.state, 'available': True}]}
        self.launcher = tier1.Tier1.__new__(tier1.Tier1)
        self.launcher.ext = SimpleNamespace(vqro=SimpleNamespace(call=call))

    def confirm(self):
        with patch.object(identity_restore, 'decision', return_value=self.observed), patch.object(tier1, 'RESTORE_CONFIRM_S', 0):
            return self.launcher.confirm_identity('new', self.cut, 'a' * 64, 'fresh')

    def test_exact_fresh_identity_cwd_file_profile_and_bundle_confirms(self):
        self.assertEqual(self.confirm(), {'outcome': 'resumed', 'session': self.session})

    def test_wrong_native_id_cwd_or_file_is_unknown_not_second_spawn(self):
        for field in ('id', 'cwd', 'file'):
            with self.subTest(field=field):
                self.observed['selection']['session'] = dict(self.session, **{field: 'wrong'})
                self.assertEqual(self.confirm(), {'outcome': 'unknown'})
        self.assertTrue(all(method == 'resource.list' for method, _ in self.calls))

    def test_missing_stale_or_wrong_bundle_is_unknown(self):
        for artifact in (None, {}, {'v': 1, 'launch': 'old', 'bundle_sha256': 'a' * 64},
                         {'v': 1, 'launch': 'fresh', 'bundle_sha256': 'b' * 64}):
            with self.subTest(artifact=artifact):
                self.observed['selection']['artifacts'] = artifact
                self.assertEqual(self.confirm(), {'outcome': 'unknown'})

    def test_revoked_profile_or_missing_report_stays_unknown(self):
        self.observed['profile']['revision'] += 1
        self.assertEqual(self.confirm(), {'outcome': 'unknown'})
        with patch.object(identity_restore, 'decision', side_effect=VqroError('no report', 'unavailable')), \
             patch.object(tier1, 'RESTORE_CONFIRM_S', 0):
            self.assertEqual(self.launcher.confirm_identity('new', self.cut, 'a' * 64, 'fresh'), {'outcome': 'unknown'})

    def test_only_positively_observed_completion_is_failed(self):
        self.state = 'finished'
        self.assertEqual(self.confirm(), {'outcome': 'failed'})


if __name__ == '__main__':
    unittest.main()
