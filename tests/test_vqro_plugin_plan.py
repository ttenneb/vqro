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
    data[plan.PI_ENTRY] = b'const config = ' + plan.CONFIG_SENTINEL + b'; const root = ' + plan.ROOT_SENTINEL + b';'
    assets = [{'path': name, 'role': 'entry' if name == plan.PI_ENTRY else 'module',
               'sha256': hashlib.sha256(body).hexdigest()} for name, body in data.items()]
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

    def test_measured_template_exact_substitution_and_no_admission_flags(self):
        parsed, catalogue, data = fixture()
        bundle = plan.package_bundle(parsed, catalogue, data, '/private/state')
        expected = b'const config = ' + plan.canonical(plan.entry_config(parsed)) + b'; const root = ' + plan.canonical(bundle['root']) + b';'
        self.assertEqual(plan.render_native_entry(parsed, bundle), expected)
        config = plan.entry_config(parsed)
        self.assertEqual(config['binding'], policy.binding_for(parsed, 'installed'))
        self.assertNotIn('admitted', config)
        self.assertNotIn('native_version', config)
        self.assertFalse(config['requested']['shared_tasks'])
        self.assertFalse(config['requested']['accounts'])

    def test_opaque_marker_values_are_not_reinterpreted_as_template_source(self):
        parsed, catalogue, data = fixture()
        value = plan.ROOT_SENTINEL.decode()
        parsed['installed_asset_revision'] = value
        catalogue['runtimes']['pi']['package']['asset_revision'] = value
        bundle = plan.package_bundle(parsed, catalogue, data, '/private/state')
        expected = b'const config = ' + plan.canonical(plan.entry_config(parsed)) + b'; const root = ' + plan.canonical(bundle['root']) + b';'
        self.assertEqual(plan.render_native_entry(parsed, bundle), expected)

    def test_client_requests_are_baked_not_a_live_registry_reference(self):
        parsed, catalogue, data = fixture()
        bundle = plan.package_bundle(parsed, catalogue, data, '/private/state')
        loaded = plan.entry_config(parsed)
        rendered = plan.render_native_entry(parsed, bundle)
        parsed['features']['testing'] = True
        self.assertFalse(loaded['requested']['testing'])
        self.assertTrue(plan.entry_config(parsed)['requested']['testing'])
        self.assertNotEqual(plan.render_native_entry(parsed, bundle), rendered)

    def test_entry_mutation_missing_or_duplicate_markers_refuse(self):
        for kind in ('changed', 'missing', 'duplicate'):
            parsed, catalogue, data = fixture()
            if kind != 'changed':
                data[plan.PI_ENTRY] = data[plan.PI_ENTRY].replace(plan.CONFIG_SENTINEL, b'null' if kind == 'missing' else plan.CONFIG_SENTINEL * 2)
                next(row for row in catalogue['runtimes']['pi']['assets'] if row['path'] == plan.PI_ENTRY)['sha256'] = hashlib.sha256(data[plan.PI_ENTRY]).hexdigest()
            bundle = plan.package_bundle(parsed, catalogue, data, '/private/state')
            if kind == 'changed': next(row for row in bundle['writes'] if row['relative_path'] == plan.PI_ENTRY)['data'] += b'changed'
            with self.subTest(kind=kind), self.assertRaises(policy.PluginPolicyError):
                plan.render_native_entry(parsed, bundle)

    def test_hook_command_is_exact_argv_quoting_not_a_version_probe(self):
        import shlex
        parsed, catalogue, data = fixture()
        value = copy.deepcopy(parsed['descriptor'])
        value.update(runtime='codex', family='codex', package={'id': 'vqro.codex', 'version': value['package']['version']})
        parsed = policy.parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
        data = {plan.REPORTER: b'fixture reporter'}
        row = {'family': 'codex', 'package': dict(value['package'], asset_revision=value['installed_asset_revision']),
               'assets': [{'path': plan.REPORTER, 'role': 'reporter', 'sha256': hashlib.sha256(data[plan.REPORTER]).hexdigest()}]}
        bundle = plan.package_bundle(parsed, {'v': 2, 'runtimes': {'codex': row}}, data, '/private/state with space')
        argv = plan.reporter_argv(parsed, bundle)
        self.assertEqual(shlex.split(plan.reporter_command(parsed, bundle)), argv)
        self.assertEqual(argv[1], '--plugin-config')
        self.assertEqual(len(argv), 3)
        self.assertNotIn('--version', argv)
        self.assertFalse(plan.entry_config(parsed)['requested']['inbox'])

    def test_native_plan_pi_uses_only_child_entry_and_same_immutable_set(self):
        parsed, catalogue, data = fixture()
        bundle = plan.package_bundle(parsed, catalogue, data, '/private/state')
        result = plan.native_plan(parsed, bundle, {'index.ts': {'exists': False}})
        self.assertEqual(len(result['writes']), len(plan.PI_ASSETS) + 1)
        self.assertEqual(result['writes'][-1]['path'], '/native/config/extensions/vqro/index.ts')
        self.assertEqual(result['writes'][-1]['data'], plan.render_native_entry(parsed, bundle))
        self.assertEqual(result['fragments'], {})
        with self.assertRaises(policy.PluginPolicyError): plan.native_plan(parsed, bundle, {})

    def test_native_plan_hooks_share_runtime_builder_and_derive_update_spans(self):
        import base64
        from codex_plugin import build_hooks
        parsed, _, _ = fixture()
        value = copy.deepcopy(parsed['descriptor'])
        value.update(runtime='codex', family='codex', package={'id': 'vqro.codex', 'version': value['package']['version']})
        parsed = policy.parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
        data = {plan.REPORTER: b'fixture reporter'}
        row = {'family': 'codex', 'package': dict(value['package'], asset_revision=value['installed_asset_revision']),
               'assets': [{'path': plan.REPORTER, 'role': 'reporter', 'sha256': hashlib.sha256(data[plan.REPORTER]).hexdigest()}]}
        bundle = plan.package_bundle(parsed, {'v': 2, 'runtimes': {'codex': row}}, data, '/private/state')
        snapshots = {'config.toml': {'exists': False}, 'hooks.json': {'exists': True, 'mode': 0o640,
                     'data': base64.b64encode(b'{"foreign":"PRIVATE_SENTINEL"}').decode()}}
        expected = build_hooks(parsed, parsed['features'], {'command': plan.reporter_command(parsed, bundle)})
        fresh = plan.native_plan(parsed, bundle, snapshots)
        self.assertEqual(fresh['fragments'], expected)
        self.assertIn(b'PRIVATE_SENTINEL', fresh['writes'][-1]['data'])
        updated = plan.native_plan(parsed, bundle, snapshots, update=True)
        self.assertTrue(updated['writes'][-1]['derive_config'])
        self.assertNotIn('data', updated['writes'][-1])
        self.assertEqual(updated['writes'][-1]['mode'], 0o640)
        snapshots['config.toml'] = {'exists': True, 'mode': 0o600, 'data': base64.b64encode(b'[features]\nhooks=false\n').decode()}
        with self.assertRaises(policy.PluginPolicyError): plan.native_plan(parsed, bundle, snapshots)

    def test_no_io_or_query_and_no_qualification_claim(self):
        parsed, catalogue, data = fixture()
        with mock.patch('builtins.open', side_effect=AssertionError('IO')), mock.patch('subprocess.Popen', side_effect=AssertionError('process')):
            result = plan.package_bundle(parsed, catalogue, data, '/private/state')
        self.assertNotIn('qualified', result)
        self.assertNotIn('native_version', result)


if __name__ == '__main__': unittest.main()
