"""Pure plugin policy: no native files, processes, credentials or authority."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import vqro_plugin as plugin


def profile(**updates):
    return dict(v=2, id='p', revision=2, runtime='pi', family='pi', native_mode='tui',
                executable_argv=['pi'], config_dir='/native/config', integration='vqro-plugin', enabled=True,
                installed_asset_revision='bundle-1', package={'id': 'vqro.pi', 'version': '0.1.0'},
                features={'identity_restore': False, 'state': True, 'inbox': True, 'testing': False,
                          'accounts': False, 'shared_tasks': False}, **updates)


def legacy(enabled=True):
    return dict(v=1, id='old', revision=1, runtime='pi', family='pi', native_mode='tui',
                executable_argv=['pi'], config_dir='/native/old', integration='identity-only', enabled=enabled,
                installed_asset_revision='old-bundle', lifecycle_qualified=True)


def native_tuple(**updates):
    return dict(runtime='pi', version_stdout='0.87.0', platform='linux', native_mode='tui',
                activation_source='installed', event='agent_start', **updates)


def catalogue():
    evidence = {'qualified': True, 'version_stdout': '0.87.0', 'platform': 'linux', 'native_mode': 'tui',
                'activation_source': 'installed', 'asset_revision': 'bundle-1',
                'native_execution': 'private-native', 'source': {'path': 'entry.ts', 'sha256': 'a' * 64},
                'events': {'agent_start': 'evidence/start.json', 'unknown': 'evidence/unknown.json'},
                'tests': 'evidence/tests.json', 'reviews': ['evidence/review.md'], 'gate': 'evidence/gate.json',
                'native_trust': {'state': 'not-applicable', 'evidence': []},
                'lifecycle_qualified': False, 'resume': 'unqualified'}
    return {'v': 2, 'runtimes': {'pi': {'family': 'pi', 'package': {'id': 'vqro.pi', 'version': '0.1.0',
            'asset_revision': 'bundle-1'}, 'features': {feature: {'support': 'candidate', 'qualification': [copy.deepcopy(evidence)]}
            for feature in plugin.FEATURES}}}}


class PluginPolicy(unittest.TestCase):
    def parsed(self, value=None):
        return plugin.parse_registry({'v': 2, 'profiles': [value or profile()]})['profiles']['p']

    def test_state_only_projection_never_requires_or_grants_identity_lifecycle(self):
        value = self.parsed()
        state = plugin.state_projection(value, catalogue(), native_tuple())
        identity = plugin.identity_projection(value, catalogue(), native_tuple())
        self.assertTrue(state['admitted'])
        self.assertFalse(identity['admitted'])
        self.assertFalse(state['qualification']['lifecycle_qualified'])
        self.assertFalse(state['qualification']['resume_qualified'])

    def test_identity_only_does_not_admit_state(self):
        value = profile(); value['features'].update(identity_restore=True, state=False)
        self.assertFalse(plugin.state_projection(self.parsed(value), catalogue(), native_tuple())['admitted'])

    def test_qualification_never_comes_from_registry_booleans_or_wrong_tuple(self):
        for field, changed in [('enabled', False), ('installed_asset_revision', 'different')]:
            value = profile(); value[field] = changed
            self.assertFalse(plugin.state_projection(self.parsed(value), catalogue(), native_tuple())['admitted'])
        for field, changed in [('version_stdout', 'next'), ('platform', 'macos'), ('native_mode', 'rpc'),
                               ('activation_source', 'injected'), ('event', 'Stop')]:
            facts = native_tuple(); facts[field] = changed
            self.assertFalse(plugin.state_projection(self.parsed(), catalogue(), facts)['admitted'], field)
        for field, changed in [('native_execution', 'fixture-only'), ('source', {}), ('reviews', []),
                               ('gate', ''), ('native_trust', {'state': 'awaiting-human', 'evidence': []})]:
            cat = catalogue(); cat['runtimes']['pi']['features']['state']['qualification'][0][field] = changed
            self.assertFalse(plugin.state_projection(self.parsed(), cat, native_tuple())['admitted'], field)
        self.assertFalse(plugin.state_projection(self.parsed(), {'v': 2, 'runtimes': {}}, native_tuple())['admitted'])
        for version in ('new', None, '', True):
            facts = native_tuple(); facts['native_version'] = version
            self.assertFalse(plugin.state_projection(self.parsed(), catalogue(), facts)['admitted'])

    def test_schema_unknowns_and_malformed_values_fail_closed(self):
        for value in ({'v': True, 'profiles': []}, {'v': 3, 'profiles': []},
                      {'v': 2, 'profiles': [profile(), profile()]}):
            with self.assertRaises(plugin.PluginPolicyError): plugin.parse_registry(value)
        for field, bad in [('revision', True), ('enabled', 1), ('family', 'codex'), ('config_dir', ''),
                           ('executable_argv', ['pi', '--prompt'])]:
            value = profile(); value[field] = bad
            with self.assertRaises(plugin.PluginPolicyError, msg=field): self.parsed(value)
        value = profile(); value['features']['state'] = 'yes'
        with self.assertRaises(plugin.PluginPolicyError): self.parsed(value)
        value = profile(); value['features']['future'] = True
        self.assertFalse(plugin.feature_projection(self.parsed(value), 'future', catalogue(), native_tuple())['admitted'])
        value = profile(); value['features']['shared_tasks'] = True
        self.assertFalse(plugin.feature_projection(self.parsed(value), 'shared_tasks', catalogue(), native_tuple())['admitted'])

    def test_install_tuple_is_explicit_bound_configuration_not_runtime_attestation(self):
        with self.assertRaises(plugin.PluginPolicyError): plugin.installed_facts(self.parsed())
        value = profile()
        facts = native_tuple(); facts.pop('event')
        image = {'canonical_path': '/native/bin/pi', 'size': 42, 'mtime_ns': '1796000000000000000', 'sha256': 'b' * 64}
        value['installed_native_tuple'] = dict(facts, profile_revision=2, asset_revision='bundle-1', executable_identity=[image])
        parsed = self.parsed(value)
        result = plugin.installed_facts(parsed, event='agent_start', reported_mode='tui', reported_version='0.87.0')
        self.assertEqual(result['version_provenance'], 'installed-config')
        self.assertEqual(result['native_version'], '0.87.0')
        self.assertTrue(plugin.state_projection(parsed, catalogue(), result)['admitted'])
        for reported in ('rpc', None, ''):
            with self.assertRaises(plugin.PluginPolicyError): plugin.installed_facts(parsed, reported_mode=reported)
        for reported in ('next', None, ''):
            with self.assertRaises(plugin.PluginPolicyError):
                plugin.installed_facts(parsed, reported_mode='tui', reported_version=reported)
        with self.assertRaises(plugin.PluginPolicyError): plugin.installed_facts(parsed, reported_mode='tui')
        for images in (None, [], [dict(image, mtime_ns=42)], [dict(image, sha256='bad')], [dict(image, canonical_path='relative')], [image, image]):
            changed = copy.deepcopy(value); changed['installed_native_tuple']['executable_identity'] = images
            with self.assertRaises(plugin.PluginPolicyError): plugin.installed_facts(self.parsed(changed))
        for key, bad in (('profile_revision', 1), ('asset_revision', 'other'), ('runtime', 'pi1'), ('activation_source', 'injected')):
            changed = copy.deepcopy(value); changed['installed_native_tuple'][key] = bad
            with self.assertRaises(plugin.PluginPolicyError): plugin.installed_facts(self.parsed(changed))

    def test_binding_dto_distinguishes_legacy_and_package_without_defaulting(self):
        value = {'v': 1, 'kind': 'package', 'profile': 'p', 'profile_revision': 2,
                 'package_id': 'vqro.pi', 'asset_revision': 'bundle-1', 'selection': 'injected'}
        self.assertEqual(plugin.parse_binding(value), value)
        self.assertEqual(plugin.parse_binding({'v': 1, 'kind': 'legacy'}), {'v': 1, 'kind': 'legacy'})
        for binding in (None, {}, {'v': 1}, dict(value, profile_revision=True), dict(value, selection=''),
                        dict(value, kind='legacy'), dict(value, extra='caller shortcut')):
            with self.assertRaises(plugin.PluginPolicyError): plugin.parse_binding(binding)

    def test_migration_is_pure_explicit_and_never_expands_legacy_features(self):
        original = {'v': 1, 'profiles': [legacy(), dict(legacy(False), id='other')]}
        before = copy.deepcopy(original)
        changed = plugin.migrate_registry(original, 'old', {'id': 'vqro.pi', 'version': '0.1.0'})
        self.assertEqual(original, before)
        self.assertEqual(changed['v'], 2)
        migrated, untouched = changed['profiles']
        self.assertEqual(migrated['revision'], 2)
        self.assertFalse(migrated['enabled'])
        self.assertEqual(migrated['installed_asset_revision'], '')
        self.assertEqual([key for key, enabled in migrated['features'].items() if enabled], ['identity_restore'])
        self.assertEqual(untouched, original['profiles'][1])
        parsed = plugin.parse_registry(changed)
        self.assertFalse(plugin.state_projection(parsed['profiles']['other'], catalogue(), native_tuple())['admitted'])
        off = plugin.migrate_registry({'v': 1, 'profiles': [legacy(False)]}, 'old', {'id': 'vqro.pi', 'version': '0.1.0'})
        self.assertFalse(any(off['profiles'][0]['features'].values()))
        with self.assertRaises(plugin.PluginPolicyError):
            plugin.migrate_registry(changed, 'old', {'id': 'vqro.pi', 'version': '0.1.0'})

    def test_legacy_identity_positive_carries_exact_old_evidence_only(self):
        value = plugin.parse_registry({'v': 1, 'profiles': [legacy()]})['profiles']['old']
        evidence = copy.deepcopy(catalogue()['runtimes']['pi']['features']['state']['qualification'][0])
        evidence.update(events={'start': 'evidence/start.json', 'end': 'evidence/end.json', 'unknown': 'evidence/unknown.json'},
                        resume='qualified')
        old = {'v': 1, 'runtimes': {'pi': {'qualified': True, 'versions': ['0.87.0'],
                'asset_revision': 'old-bundle', 'lifecycle_qualified': True, 'evidence': [evidence]}}}
        facts = native_tuple(); facts['event'] = 'start'
        result = plugin.identity_projection(value, {'v': 2, 'legacy_identity': old}, facts)
        self.assertTrue(result['admitted'])
        self.assertTrue(result['qualification']['resume_qualified'])
        old['runtimes']['pi']['evidence'] = None
        self.assertFalse(plugin.identity_projection(value, old, facts)['admitted'])

    def test_malformed_catalogues_are_inert_not_exceptions(self):
        for cat in (None, [], {}, {'v': 2, 'runtimes': []}, {'v': 2, 'runtimes': {'pi': []}},
                    {'v': 2, 'runtimes': {'pi': {'features': []}}}):
            self.assertFalse(plugin.state_projection(self.parsed(), cat, native_tuple())['admitted'])
        for bad in ('/private/evidence', '../escape', 'C:relative'):
            cat = catalogue(); cat['runtimes']['pi']['features']['state']['qualification'][0]['source']['path'] = bad
            self.assertFalse(plugin.state_projection(self.parsed(), cat, native_tuple())['admitted'])

    def test_pure_helpers_do_not_open_files_spawn_or_connect(self):
        from unittest.mock import patch
        with patch('builtins.open', side_effect=AssertionError('file I/O')), \
             patch('os.open', side_effect=AssertionError('descriptor I/O')), \
             patch('os.stat', side_effect=AssertionError('stat')), \
             patch('socket.socket', side_effect=AssertionError('socket')), \
             patch('subprocess.Popen', side_effect=AssertionError('process')):
            value = self.parsed()
            self.assertTrue(plugin.state_projection(value, catalogue(), native_tuple())['admitted'])
            self.assertEqual(plugin.binding_for(value, 'injected')['kind'], 'package')
            self.assertEqual(plugin.migrate_registry({'v': 1, 'profiles': [legacy()]}, 'old',
                             {'id': 'vqro.pi', 'version': '0.1.0'})['v'], 2)

    def test_accounts_are_version_scoped_not_family_emulated(self):
        value = profile(); value['features']['accounts'] = True
        result = plugin.feature_projection(self.parsed(value), 'accounts', catalogue(), native_tuple())
        self.assertFalse(result['supported'])
        self.assertIn('accounts_version_unavailable', result['reasons'])


if __name__ == '__main__': unittest.main()
