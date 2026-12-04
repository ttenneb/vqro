"""Common cut/record contract with injected verified-reader result, not native proof."""
import copy
import unittest
from types import SimpleNamespace
import test_identity_restore as legacy
import identity_restore as identity
from vqro_plugin import parse_registry, binding_for
from vqro_ext import VqroError


class PackageDecisions(unittest.TestCase):
    def setUp(self):
        legacy.Decisions.setUp(self)
        self.profile.pop('lifecycle_qualified')
        self.profile.update(v=2, integration='vqro-plugin', package={'id': 'vqro.pi1', 'version': '0.1.0'},
            features={'identity_restore': True, 'state': True, 'inbox': True, 'testing': False, 'accounts': False, 'shared_tasks': False},
            installed_native_tuple={'runtime': 'pi1', 'version_stdout': '1.5.2', 'platform': 'linux', 'native_mode': 'tui',
                'activation_source': 'installed', 'profile_revision': 7, 'asset_revision': 'reviewed',
                'executable_identity': [{'canonical_path': '/synthetic/pi1', 'size': 1, 'mtime_ns': '1', 'sha256': 'a' * 64}]})
        self.registry['value']['v'] = 2
        parsed = parse_registry(self.registry['value'])['profiles']['pi1-private']
        self.verified = {'v': 2, 'bytes_verified': True, 'native_loaded': False,
            'binding': binding_for(parsed, 'installed'), 'assets': [{'path': '/synthetic/entry', 'sha256': 'a' * 64}],
            'features': {'identity_restore': {'admitted': True, 'qualification': {'lifecycle_qualified': True, 'resume_qualified': True}}}}
        self.options['assets'] = SimpleNamespace(installed=self.installed)
        self.options['saved_files'] = SimpleNamespace(read=lambda *args, **kwargs:
            {'exists': True, 'sha256': 'a' * 64, 'size': 12, 'mode': 0o600})

    call = legacy.Decisions.call
    invoke = legacy.Decisions.invoke
    decide = legacy.Decisions.decide

    def installed(self, profile, store, require_resume=False):
        self.assertTrue(require_resume)
        return copy.deepcopy(self.verified)

    def test_v2_cut_and_identity_record_carry_exact_package_binding_and_native_tuple(self):
        cut = self.decide()
        self.assertEqual(cut['v'], 2)
        self.assertEqual(cut['installed'], self.verified)
        record = identity.launch_record({'id': 'r1'}, cut)
        self.assertEqual(record['runtime'], 'tier1-pi1')
        self.assertEqual(record['plugin_contract'], 1)
        self.assertEqual(record['plugin_binding'], self.verified['binding'])
        self.assertEqual(record['plugin_native_tuple'], self.profile['installed_native_tuple'])
        self.assertIsNone(record['principal']); self.assertNotIn('pull', record)
        self.assertEqual(identity.unchanged(self.ext, cut, **self.options), cut)

    def test_unverified_or_inactive_snapshot_cannot_use_legacy_asset_fallback(self):
        original = copy.deepcopy(self.verified)
        for change in ('bytes', 'loaded', 'identity', 'resume', 'binding'):
            self.verified = copy.deepcopy(original)
            if change == 'bytes': self.verified['bytes_verified'] = False
            elif change == 'loaded': self.verified['native_loaded'] = True
            elif change == 'identity': self.verified['features']['identity_restore']['admitted'] = False
            elif change == 'resume': self.verified['features']['identity_restore']['qualification']['resume_qualified'] = False
            else: self.verified['binding']['profile_revision'] += 1
            with self.subTest(change=change), self.assertRaises(VqroError): self.decide()

    def test_package_snapshot_change_is_part_of_exact_final_cut(self):
        cut = self.decide()
        self.verified['assets'][0]['sha256'] = 'b' * 64
        with self.assertRaises(VqroError): identity.unchanged(self.ext, cut, **self.options)

    def test_package_claim_or_record_versions_never_mutate_workspace(self):
        self.decide()
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(name in ('workspace.get', 'agent-integrations.observation.inspect') for name, _ in self.calls))


if __name__ == '__main__': unittest.main()
