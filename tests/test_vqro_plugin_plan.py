"""Private pure byte fixtures: no native execution or qualification evidence."""
import copy
import hashlib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import vqro_plugin as policy
import vqro_plugin_plan as plan
from test_vqro_plugin import profile


def fixture():
    value = profile()
    parsed = policy.parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
    data = {name: ('fixture:' + name).encode() for name in plan.PI_ASSETS}
    assets = [{'path': name, 'role': 'module', 'sha256': hashlib.sha256(body).hexdigest()} for name, body in data.items()]
    catalogue = {'v': 2, 'runtimes': {'pi': {'family': 'pi', 'package': dict(value['package'], asset_revision=value['installed_asset_revision']),
                                           'assets': assets}}}
    return parsed, catalogue, data


class PackagePlan(unittest.TestCase):
    def test_complete_manifest_is_deterministic_and_preserves_relative_paths(self):
        parsed, catalogue, data = fixture()
        first = plan.package_bundle(parsed, catalogue, data, '/private/state')
        catalogue['runtimes']['pi']['assets'].reverse()
        self.assertEqual(first, plan.package_bundle(parsed, catalogue, data, '/private/state'))
        self.assertEqual({row['relative_path'] for row in first['assets']}, plan.PI_ASSETS)
        self.assertRegex(first['manifest']['bundle_digest'], '^[a-f0-9]{64}$')
        for row in first['writes']:
            self.assertEqual(row['path'], first['root'] + '/' + row['relative_path'])
            self.assertEqual(row['data'], data[row['relative_path']])
            self.assertTrue(row['shared'])

    def test_opaque_asset_revision_never_becomes_path(self):
        parsed, catalogue, data = fixture()
        parsed['installed_asset_revision'] = '../../opaque'
        catalogue['runtimes']['pi']['package']['asset_revision'] = '../../opaque'
        result = plan.package_bundle(parsed, catalogue, data, '/private/state')
        self.assertNotIn('..', result['root'])

    def test_manifest_cannot_expand_finite_custody(self):
        for path in ('../escape', '/absolute', 'integrations/pi/extra.ts', 'integrations/pi/./vqro-plugin.ts', 'integrations\\pi\\vqro-plugin.ts'):
            parsed, catalogue, data = fixture()
            catalogue['runtimes']['pi']['assets'][0]['path'] = path
            with self.subTest(path=path), self.assertRaises(policy.PluginPolicyError):
                plan.package_manifest(parsed, catalogue)

    def test_complete_closure_no_duplicates_wrong_mode_or_roles(self):
        for mutation in ('missing', 'duplicate', 'mode', 'role', 'digest'):
            parsed, catalogue, data = fixture()
            assets = catalogue['runtimes']['pi']['assets']
            if mutation == 'missing': assets.pop()
            elif mutation == 'duplicate': assets.append(copy.deepcopy(assets[0]))
            elif mutation == 'mode': assets[0]['mode'] = 0o777
            elif mutation == 'role': assets[0]['role'] = 'reporter'
            else: assets[0]['sha256'] = 'not-a-digest'
            with self.subTest(mutation=mutation), self.assertRaises(policy.PluginPolicyError):
                plan.package_manifest(parsed, catalogue)

    def test_exact_package_match(self):
        for key in ('id', 'version', 'asset_revision'):
            parsed, catalogue, data = fixture()
            catalogue['runtimes']['pi']['package'][key] = 'different'
            with self.subTest(key=key), self.assertRaises(policy.PluginPolicyError):
                plan.package_manifest(parsed, catalogue)

    def test_changed_missing_extra_and_oversized_sources_refuse(self):
        for mutation in ('changed', 'missing', 'extra', 'oversized'):
            parsed, catalogue, data = fixture()
            key = next(iter(data))
            if mutation == 'changed': data[key] = b'changed'
            elif mutation == 'missing': data.pop(key)
            elif mutation == 'extra': data['other'] = b'extra'
            else: data[key] = b'x' * (128 * 1024 + 1)
            with self.subTest(mutation=mutation), self.assertRaises(policy.PluginPolicyError):
                plan.package_bundle(parsed, catalogue, data, '/private/state')

    def test_invalid_state_roots_refuse_without_normalizing(self):
        parsed, catalogue, data = fixture()
        for root in ('relative', '/private/../state', '/private//state', '/private/state/', 'C:\\private'):
            with self.subTest(root=root), self.assertRaises(policy.PluginPolicyError):
                plan.package_bundle(parsed, catalogue, data, root)

    def test_no_io_or_query_and_no_qualification_claim(self):
        parsed, catalogue, data = fixture()
        with mock.patch('builtins.open', side_effect=AssertionError('IO')), mock.patch('subprocess.Popen', side_effect=AssertionError('process')):
            result = plan.package_bundle(parsed, catalogue, data, '/private/state')
        self.assertNotIn('qualified', result)
        self.assertNotIn('native_version', result)


if __name__ == '__main__': unittest.main()
