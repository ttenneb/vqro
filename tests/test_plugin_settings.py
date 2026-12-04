"""Settings policy/consent in private fixtures, not native qualification or activation."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))

from agent_fixture import FakeCore
from agent_integrations import Integrations, DEFAULT_FEATURES, STATUS
from agent_integrations_assets import Unsupported
from agent_integrations_store import REGISTRY, Store
from native_executable_identity import capture
import vqro_plugin as policy
import vqro_plugin_plan as compiler
from test_vqro_plugin_plan import fixture


class FakePackageAssets:
    """Synthetic compiler/verifier facade: tests controller ordering, not backend proof."""
    def __init__(self, state, catalogue, data):
        self.state, self.catalogue, self.data = state, catalogue, data
        self.builds, self.verifications, self.refuse = [], [], False
    def _catalogue(self): return self.catalogue
    def build(self, value, store, home):
        self.builds.append(copy.deepcopy(value))
        row = self.catalogue['runtimes'][value['runtime']]
        value = dict(value, package={key: row['package'][key] for key in ('id', 'version')},
                     installed_asset_revision=row['package']['asset_revision'], enabled=False)
        images = capture(value['executable_argv'], env={'PATH': ''})
        value['installed_native_tuple'] = {'runtime': value['runtime'], 'version_stdout': 'fixture-version', 'platform': 'linux',
            'native_mode': 'tui', 'activation_source': 'installed', 'profile_revision': value['revision'],
            'asset_revision': value['installed_asset_revision'], 'executable_identity': images}
        parsed = policy.parse_registry({'v': 2, 'profiles': [value]})['profiles'][value['id']]
        bundle = compiler.package_bundle(parsed, self.catalogue, self.data, str(self.state))
        compiled = compiler.native_plan(parsed, bundle, {'index.ts': {'exists': False}})
        existing = store._json(store.receipt(value))
        plan = store.preview(value, compiled['writes'], fragments=compiled['fragments'], update=bool(existing))
        plan.update(verify_installed=True, executable_identity={'prefix': value['executable_argv'], 'expected': images, 'env': {'PATH': ''}},
                    qualification={'native_execution': 'fixture-only', 'resume': 'unqualified'}, features={}, resume=[])
        return plan
    def installed(self, value, store):
        self.verifications.append(copy.deepcopy(value))
        parsed = policy.parse_registry({'v': 2, 'profiles': [value]})['profiles'][value['id']]
        return {'bytes_verified': not self.refuse, 'kind': 'installed-package', 'binding': policy.binding_for(parsed, 'installed')}


class PluginSettings(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vqro-plugin-settings-'); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / 'state'; self.state.mkdir(mode=0o700)
        self.exe = self.root / 'private-dummy'; self.exe.write_bytes(b'never executed'); self.exe.chmod(0o700)
        parsed, catalogue, data = fixture()
        self.value = dict(parsed['descriptor'], enabled=False, installed_asset_revision='', package={'id': 'vqro.pi', 'version': ''},
                          config_dir=str(self.root / 'native'), executable_argv=[str(self.exe)])
        self.core = FakeCore('agent-integrations'); self.core.info = {'state_dir': str(self.state)}
        self.core.entries[REGISTRY] = {'version': 1, 'value': {'v': 2, 'profiles': [self.value]}}
        self.assets = FakePackageAssets(self.state, catalogue, data)
        self.app = Integrations(self.core, home=self.root, environment={'PATH': ''}, assets=self.assets)
    def token(self):
        return self.core.live['agent-integrations.preview']['items'][-1]['args']['preview']

    def test_fresh_defaults_v2_and_render_have_no_registry_or_native_effect(self):
        self.core.entries.pop(REGISTRY)
        with mock.patch.object(self.assets, 'build', side_effect=AssertionError('startup build')):
            self.app.refresh()
        values = self.app.values()
        self.assertEqual({row['runtime'] for row in values}, {'pi', 'pi1', 'claude', 'codex'})
        self.assertTrue(all(row['v'] == 2 and not row['enabled'] and row['features'] == DEFAULT_FEATURES for row in values))
        self.assertIsNone(self.core.value(REGISTRY))
        self.assertFalse((self.root / '.pi').exists())
        self.assertEqual(self.core.live['settings.page.agent-integrations']['title'], 'The vqro plugin')

    def test_feature_toggle_is_private_preview_until_verified_apply_and_token_consumed(self):
        before = self.core.value(REGISTRY)
        self.app.features({'id': 'p', 'feature': 'testing', 'enabled': True})
        self.assertEqual(self.core.value(REGISTRY), before)
        token = self.token()
        self.assertEqual(self.assets.builds[-1]['revision'], 3)
        self.app.install({'preview': token})
        current = self.app.selected('p')[0]
        self.assertTrue(current['enabled']); self.assertTrue(current['features']['testing'])
        self.assertEqual(len(self.assets.verifications), 1)
        self.assertTrue(self.assets.verifications[0]['enabled'])
        with self.assertRaisesRegex(ValueError, 'consumed'): self.app.install({'preview': token})

    def test_image_drift_before_apply_has_no_native_writes_or_enable(self):
        self.app.preview({'id': 'p'}); token = self.token()
        self.exe.write_bytes(b'changed private image')
        with self.assertRaises(ValueError): self.app.install({'preview': token})
        self.assertFalse(self.app.selected('p')[0]['enabled'])
        self.assertFalse((self.root / 'native').exists())
        self.assertEqual(self.assets.verifications, [])

    def test_final_whole_snapshot_refusal_never_publishes_enabled(self):
        self.app.preview({'id': 'p'}); token = self.token(); self.assets.refuse = True
        with self.assertRaisesRegex(ValueError, 'complete installed'): self.app.install({'preview': token})
        self.assertFalse(self.app.selected('p')[0]['enabled'])
        self.assertTrue((self.root / 'native/extensions/vqro/index.ts').exists())
        self.assertTrue(all(not op['value']['profiles'][0]['enabled'] for tx in self.core.transactions for op in tx
                            if op.get('key') == REGISTRY))

    def test_malformed_locked_or_nonowner_selection_never_builds(self):
        for feature, enabled in (('shared_tasks', True), ('unknown', True), ('state', 1)):
            with self.assertRaises(ValueError): self.app.features({'id': 'p', 'feature': feature, 'enabled': enabled})
        self.core.caller_record['actor'] = 'intruder'
        with self.assertRaises(Exception): self.app.features({'id': 'p', 'feature': 'state', 'enabled': False})
        self.assertEqual(self.assets.builds, [])

    def test_partial_state_and_restart_notice_do_not_claim_foreground_or_restore(self):
        self.core.live[STATUS] = {'v': 1, 'profiles': {'p': {'revision': 2, 'observation': 'unobserved',
            'unique_panes': 0, 'ambiguous_panes': 0, 'events_observed': [], 'state_reasons': ['gap'],
            'state_facts': [{'resource': 'terminal-one', 'state': 'unknown', 'event': 'Stop'}]}}}
        self.app.refresh(); shown = json.dumps(self.core.live['settings.page.agent-integrations'])
        self.assertIn('Partial last-received', shown); self.assertIn('not foreground', shown)
        self.assertIn('gap', shown); self.assertIn('agent restarts', shown)
        self.assertIn('Runtime version as installed', shown)
        self.assertNotIn('policy eligible yes', shown)

    def test_v2_verification_is_mandatory_without_optional_marker(self):
        self.app.preview({'id': 'p'}); token = self.token()
        self.app.plans[token].pop('verify_installed')
        self.assets.refuse = True
        with self.assertRaisesRegex(ValueError, 'complete installed'): self.app.install({'preview': token})
        self.assertFalse(self.app.selected('p')[0]['enabled'])
        self.assertEqual(len(self.assets.verifications), 1)

    def test_v2_false_marker_and_missing_context_refuse_before_store_writes(self):
        self.app.preview({'id': 'p'}); token = self.token()
        self.app.plans[token]['verify_installed'] = False
        self.app.plans[token].pop('executable_identity')
        with self.assertRaisesRegex(ValueError, 'verification context missing'): self.app.install({'preview': token})
        self.assertFalse((self.root / 'native').exists())
        self.assertFalse(self.app.selected('p')[0]['enabled'])

    def test_nullable_or_malformed_tuple_and_optional_state_fields_degrade(self):
        for raw in (None, [], 'unknown', {'version_stdout': {'untrusted': 'value'}}):
            self.value['installed_native_tuple'] = raw
            self.core.live[STATUS] = {'v': 1, 'profiles': {'p': {'revision': 2, 'observation': 'unobserved',
                'unique_panes': 0, 'ambiguous_panes': 0, 'events_observed': [], 'state_facts': None, 'state_reasons': None}}}
            self.app.refresh()
            shown = json.dumps(self.core.live['settings.page.agent-integrations'])
            self.assertIn('not verified', shown)
            self.assertNotIn('untrusted', shown)

    def test_context_and_identity_subclaims_are_not_aggregate_on(self):
        from test_vqro_plugin import catalogue
        definitions = catalogue()['runtimes']['pi']['features']
        for feature in definitions.values():
            for row in feature['qualification']: row['version_stdout'] = 'fixture-version'
        self.assets.catalogue['runtimes']['pi']['features'] = definitions
        self.value['features']['identity_restore'] = True
        self.app.preview({'id': 'p'}); self.app.install({'preview': self.token()})
        shown = json.dumps(self.core.live['settings.page.agent-integrations'])
        self.assertIn('Context prerequisites', shown)
        self.assertIn('current per-launch context: unknown', shown)
        self.assertIn('Identity reporting qualified: True', shown)
        self.assertIn('lifecycle qualified: False', shown)
        self.assertIn('resume qualified: False', shown)
        self.assertIn('native loaded: not verified', shown)

    def test_missing_package_refuses_upgrade_before_legacy_removal(self):
        import test_agent_integrations as legacy
        f = legacy.SettingsProfiles(); f.setUp(); self.addCleanup(f.doCleanups)
        f.install('pi-default'); old = f.app.selected('pi-default')[0]
        native = Path(old['config_dir']) / 'extensions/vqro-session.ts'; before = native.read_bytes()
        with self.assertRaisesRegex(ValueError, 'available before removing'): f.app.upgrade({'id': 'pi-default'})
        self.assertTrue(f.app.selected('pi-default')[0]['enabled'])
        self.assertEqual(native.read_bytes(), before)

    def test_explicit_legacy_upgrade_preserves_identity_only_and_retained_originals(self):
        import test_agent_integrations as legacy
        f = legacy.SettingsProfiles(); f.setUp(); self.addCleanup(f.doCleanups)
        f.install('pi-default')
        old = f.app.selected('pi-default')[0]
        self.assertTrue(old['enabled'])
        f.app.refresh(); self.assertEqual(f.core.value(REGISTRY)['v'], 1)
        f.assets.catalogue = dict(self.assets.catalogue, legacy_identity=f.catalogue)
        f.app.upgrade({'id': 'pi-default'})
        candidate = f.app.selected('pi-default')[0]
        self.assertEqual(candidate['v'], 2); self.assertFalse(candidate['enabled'])
        self.assertEqual({key for key, value in candidate['features'].items() if value}, {'identity_restore'})
        self.assertEqual(candidate['config_dir'], old['config_dir']); self.assertEqual(candidate['executable_argv'], old['executable_argv'])
        self.assertEqual(candidate['installed_asset_revision'], '')
        self.assertFalse((Path(old['config_dir']) / 'extensions/vqro-session.ts').exists())
        self.assertEqual(f.core.value(REGISTRY)['v'], 2)


if __name__ == '__main__': unittest.main()
