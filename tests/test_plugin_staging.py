"""Private source staging and layout-label fixtures; NEVER native qualification.

The macos label exercises contract/grammar only on this test host, not macOS I/O.
Only private dummy images and a fake version runner are used. No native command runs.
"""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import test_install_observer_assets as source
assets = source.assets
from test_vqro_plugin_plan import fixture
from agent_fixture import FakeCore
from agent_integrations import Integrations
from agent_integrations_assets import Assets
from agent_integrations_store import REGISTRY, Store
import vqro_plugin_plan as compiler
from vqro_plugin import PACKAGES


class Staging(unittest.TestCase):
    def setUp(self):
        self.fixture = source.Packaging()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture

    def old_install(self):
        # Keep the HISTORICAL producer unchanged: its token hashes ALL three inputs,
        # not the new per-runtime producer (which would hide the compatibility gap).
        files = assets.legacy_contents(self.f.source, self.f.binary, 'linux')
        historical = 'observer-v1-' + assets.digest(self.f.binary.read_bytes()
            + (self.f.source / 'extensions/vqro-session.ts').read_bytes()
            + (self.f.source / 'extensions/observer-qualifications.json').read_bytes())
        old = json.loads(files['agent-integrations-assets.json'][0])
        self.assertTrue(all(row['asset_revision'] == historical for row in old['runtimes'].values()))
        for name, (data, mode) in files.items():
            path = self.f.destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data); path.chmod(mode)
        native = self.f.root / 'old-native'; native.mkdir(mode=0o700)
        store = Store(self.f.root / 'old-state')
        value = {'v': 1, 'id': 'old', 'revision': 1, 'family': 'pi', 'runtime': 'pi',
                 'integration': 'identity-only', 'native_mode': 'tui', 'executable_argv': ['private-pi'],
                 'config_dir': str(native), 'enabled': False, 'installed_asset_revision': ''}
        old_assets = Assets(self.f.destination, version_runner=lambda value, home: '0.87.0')
        record = store.install(old_assets.build(value, store, self.f.root), lambda profile: None)
        current = dict(record['profile'], enabled=True)
        self.assertEqual(current['installed_asset_revision'], historical)
        return current, store, native

    def test_historical_global_token_survives_reporter_only_publication(self):
        value, store, native = self.old_install()
        before = (native / 'extensions/vqro-session.ts').read_bytes()
        receipt = store.receipt(value).read_bytes()
        self.f.binary.write_bytes(self.f.binary.read_bytes() + b'\nnew reporter build')
        self.f.install(platform='linux')
        current = Assets(self.f.destination, version_runner=lambda value, home: '0.87.0')
        self.assertEqual(current.installed(value, store)['asset']['sha256'], assets.digest(before))
        plan = current.build(value, store, self.f.root)
        self.assertIn('already_installed', plan)
        self.assertEqual(plan['profile']['installed_asset_revision'], value['installed_asset_revision'])
        self.assertEqual(store.receipt(value).read_bytes(), receipt)
        self.assertEqual((native / 'extensions/vqro-session.ts').read_bytes(), before)

    def test_historical_retention_does_not_borrow_a_later_receipt_cut(self):
        value, store, native = self.old_install()
        before = (native / 'extensions/vqro-session.ts').read_bytes()
        self.f.install(platform='linux')
        def drift(profile, home):
            path = store.receipt(value)
            receipt = json.loads(path.read_bytes()); receipt['private-fixture-drift'] = True
            path.write_text(json.dumps(receipt))
            return '0.87.0'
        current = Assets(self.f.destination, version_runner=drift)
        with self.assertRaisesRegex(ValueError, 'legacy receipt changed'):
            current.build(value, store, self.f.root)
        self.assertEqual((native / 'extensions/vqro-session.ts').read_bytes(), before)

    def test_retained_receipt_disappearance_cannot_fall_back_to_fresh_install(self):
        value, store, native = self.old_install()
        self.f.install(platform='linux')
        def removed(profile, home):
            # Concurrent removal of ONLY this test's private receipt/marker/native file.
            for path in (store.receipt(value), store.marker(value), native / 'extensions/vqro-session.ts'):
                path.unlink()
            return '0.87.0'
        current = Assets(self.f.destination, version_runner=removed)
        with self.assertRaisesRegex(ValueError, 'legacy receipt changed'):
            current.build(value, store, self.f.root)
        self.assertFalse(store.receipt(value).exists())
        self.assertFalse(store.marker(value).exists())

    def test_new_legacy_revisions_depend_only_on_used_runtime_asset(self):
        before = json.loads(assets.contents(self.f.source, self.f.binary, 'linux')['agent-integrations-assets.json'][0])['legacy_identity']
        self.f.binary.write_bytes(self.f.binary.read_bytes() + b'\nnew reporter build')
        after = json.loads(assets.contents(self.f.source, self.f.binary, 'linux')['agent-integrations-assets.json'][0])['legacy_identity']
        for runtime in ('pi', 'pi1'):
            self.assertEqual(before['runtimes'][runtime]['asset_revision'], after['runtimes'][runtime]['asset_revision'])
        for runtime in ('claude', 'codex'):
            self.assertNotEqual(before['runtimes'][runtime]['asset_revision'], after['runtimes'][runtime]['asset_revision'])

    def test_changed_used_source_offers_explicit_upgrade_without_removing_old_install(self):
        value, store, native = self.old_install()
        before = (native / 'extensions/vqro-session.ts').read_bytes()
        receipt, marker = store.receipt(value).read_bytes(), store.marker(value).read_bytes()
        path = self.f.source / 'extensions/vqro-session.ts'
        path.write_bytes(path.read_bytes() + b'\n// new used observer source\n')
        self.f.install(platform='linux')
        core = FakeCore('agent-integrations'); core.info = {'state_dir': str(store.root.parent)}
        core.entries[REGISTRY] = {'version': 1, 'value': {'v': 1, 'profiles': [value]}}
        app = Integrations(core, home=self.f.root, environment={'PATH': ''}, store=store)
        app.assets.root = self.f.destination
        app.assets.version_runner = lambda *args: self.fail('no version query for changed used source')
        result = app.preview({'id': 'old'})
        self.assertEqual(result['state'], 'update-available')
        rows = core.live['agent-integrations.preview']['items']
        self.assertTrue(any(row.get('command') == 'agent-integrations.upgrade' and
                            row.get('text') == 'Update available: upgrade to the vqro plugin' for row in rows))
        self.assertTrue(app.selected('old')[0]['enabled'])
        self.assertEqual(app.selected('old')[0]['revision'], value['revision'])
        self.assertEqual(store.receipt(value).read_bytes(), receipt)
        self.assertEqual(store.marker(value).read_bytes(), marker)
        self.assertEqual((native / 'extensions/vqro-session.ts').read_bytes(), before)

    def test_final_pi_testing_sources_are_remeasured_in_the_staged_eight_file_tree(self):
        receipt = json.loads((source.ROOT / 'docs/research/plugin-final-source-measurements.json').read_bytes())
        self.assertEqual(receipt['scope'], 'source bytes only; not native or release qualification')
        expected = {row['path']: row for row in receipt['assets']}
        self.assertEqual(set(expected), compiler.PI_ASSETS)
        self.assertEqual(expected[compiler.PI_ENTRY]['sha256'], '0b6c2d40eae5e63575223b2e46667cb443b250f3567f74434d8ba337fabf5752')
        self.assertEqual(expected['integrations/pi/vqro-testing.ts']['sha256'], 'cb22ed0f6475a95ee5430e9540741ac9e136535ec6bfd0ec41e0807784511d8f')
        self.f.install(platform='linux')
        catalogue = json.loads((self.f.destination / 'agent-integrations-assets.json').read_bytes())
        for runtime in ('pi', 'pi1'):
            measured = {row['path']: row for row in catalogue['runtimes'][runtime]['assets']}
            self.assertEqual(set(measured), set(expected))
            for name, row in expected.items():
                staged = self.f.destination / name
                self.assertEqual(assets.digest(staged.read_bytes()), row['sha256'])
                self.assertEqual(staged.stat().st_size, row['size'])
                self.assertEqual(staged.stat().st_mode & 0o777, row['staged_source_mode'])
                self.assertEqual(measured[name]['sha256'], row['sha256'])
                self.assertEqual(measured[name]['mode'], row['native_asset_mode'])
            self.assertTrue(all(not feature['qualification'] for feature in catalogue['runtimes'][runtime]['features'].values()))

    def test_finite_measured_closure_and_no_qualification_transfer(self):
        files = assets.contents(self.f.source, self.f.binary, 'linux')
        catalogue = json.loads(files['agent-integrations-assets.json'][0])
        self.assertEqual(catalogue['v'], 2)
        self.assertEqual(catalogue['legacy_identity']['v'], 1)
        self.assertEqual(set(assets.PI_ASSETS), compiler.PI_ASSETS)
        for runtime, row in catalogue['runtimes'].items():
            self.assertEqual((row['family'], row['package']['id']), PACKAGES[runtime])
            self.assertEqual({a['path'] for a in row['assets']}, compiler.ALLOWED_ASSETS[runtime])
            for asset in row['assets']:
                self.assertEqual(asset['sha256'], assets.digest(files[asset['path']][0]))
                self.assertEqual(asset['mode'], 0o700 if asset['role'] == 'reporter' else 0o600)
            self.assertTrue(all(not feature['qualification'] for feature in row['features'].values()))
            self.assertTrue(all(layout['native_execution'] == 'fixture-only' and layout['resume'] == 'unqualified'
                                for layout in row['install_layouts']))
            self.assertEqual(row['qualified_prefixes'], [])

    def test_every_measured_module_change_changes_revision_without_native_promotion(self):
        before = json.loads(assets.contents(self.f.source, self.f.binary, 'linux')['agent-integrations-assets.json'][0])
        for name in assets.PI_ASSETS:
            path = self.f.source / name
            data = path.read_bytes()
            path.write_bytes(data + b'\n// private source drift\n')
            after = json.loads(assets.contents(self.f.source, self.f.binary, 'linux')['agent-integrations-assets.json'][0])
            path.write_bytes(data)
            self.assertNotEqual(before['runtimes']['pi']['package']['asset_revision'],
                                after['runtimes']['pi']['package']['asset_revision'])
            self.assertTrue(all(not f['qualification'] for row in after['runtimes'].values() for f in row['features'].values()))

    def test_missing_linked_source_or_duplicate_entry_marker_refuses_before_publish(self):
        path = self.f.source / assets.PI_ASSETS[0]
        original = path.read_bytes()
        path.write_bytes(original + b'/* VQRO_PLUGIN_CONFIG */ null')
        with self.assertRaises(ValueError): self.f.install(platform='linux')
        self.assertFalse(self.f.destination.exists())
        path.unlink()
        with self.assertRaises(FileNotFoundError): self.f.install(platform='linux')
        path.symlink_to(self.f.binary)
        with self.assertRaises(ValueError): self.f.install(platform='linux')
        self.assertFalse(self.f.destination.exists())

    def test_packaged_layout_provenance_is_inspectable_source_not_native_results(self):
        files = assets.contents(self.f.source, self.f.binary, 'linux')
        proof = json.loads(files['plugin-evidence/install-layouts.json'][0])
        self.assertIn('source oracles only', proof['results'])
        for path, sha in proof['grammar_sha256'].items():
            self.assertEqual(assets.digest(files[path][0]), sha)
        for reference in proof['source_references'].values():
            self.assertEqual(assets.digest(files[reference['path']][0]), reference['sha256'])
        self.assertEqual(proof['native_execution'], 'fixture-only')

    def test_existing_legacy_install_remains_verifiable_and_previewable(self):
        self.f.install(platform='linux')
        catalogue = json.loads((self.f.destination / 'agent-integrations-assets.json').read_bytes())
        native = self.f.root / 'legacy-native'; native.mkdir(mode=0o700)
        store = Store(self.f.root / 'legacy-state')
        value = {'v': 1, 'id': 'legacy', 'revision': 1, 'family': 'pi', 'runtime': 'pi',
                 'integration': 'identity-only', 'native_mode': 'tui', 'executable_argv': ['private-pi'],
                 'config_dir': str(native), 'enabled': False, 'installed_asset_revision': ''}
        legacy = Assets(self.f.destination, catalogue=catalogue['legacy_identity'], version_runner=lambda value, home: '0.87.0')
        record = store.install(legacy.build(value, store, self.f.root), lambda profile: None)
        current = dict(record['profile'], enabled=True)
        before = (native / 'extensions/vqro-session.ts').read_bytes()
        mixed = Assets(self.f.destination, version_runner=lambda value, home: '0.87.0')
        self.assertEqual(mixed.installed(current, store)['asset']['sha256'], assets.digest(before))
        self.assertIn('already_installed', mixed.build(current, store, self.f.root))
        self.assertEqual((native / 'extensions/vqro-session.ts').read_bytes(), before)

    def test_legacy_projection_is_explicit_validated_and_never_guessed_from_v2_rows(self):
        files = assets.contents(self.f.source, self.f.binary, 'linux')
        catalogue = json.loads(files['agent-integrations-assets.json'][0])
        good = catalogue['legacy_identity']
        self.assertIs(Assets(self.f.destination, catalogue=good)._legacy_catalogue(), good)
        for legacy in (None, {}, [], {'v': 2, 'runtimes': good['runtimes']},
                       {'v': True, 'runtimes': good['runtimes']}, {'v': 1, 'runtimes': []}):
            candidate = dict(catalogue, legacy_identity=legacy)
            with self.subTest(legacy=legacy), self.assertRaisesRegex(ValueError, 'legacy identity projection'):
                Assets(self.f.destination, catalogue=candidate)._legacy_catalogue()
        candidate = dict(catalogue); candidate.pop('legacy_identity')
        with self.assertRaisesRegex(ValueError, 'legacy identity projection'):
            Assets(self.f.destination, catalogue=candidate)._legacy_catalogue()

    def test_legacy_plan_keeps_outer_catalogue_cas_when_only_v2_rows_drift(self):
        self.f.install(platform='linux')
        native = self.f.root / 'legacy-cas-native'; native.mkdir(mode=0o700)
        value = {'v': 1, 'id': 'legacy', 'revision': 1, 'family': 'pi', 'runtime': 'pi',
                 'integration': 'identity-only', 'native_mode': 'tui', 'executable_argv': ['private-pi'],
                 'config_dir': str(native), 'enabled': False, 'installed_asset_revision': ''}
        store = Store(self.f.root / 'legacy-cas-state')
        core = FakeCore('agent-integrations'); core.info = {'state_dir': str(store.root.parent)}
        core.entries[REGISTRY] = {'version': 1, 'value': {'v': 1, 'profiles': [value]}}
        app = Integrations(core, home=self.f.root, environment={'PATH': ''}, store=store)
        app.assets.root = self.f.destination
        app.assets.version_runner = lambda value, home: '0.87.0'
        app.preview({'id': 'legacy'})
        token = core.live['agent-integrations.preview']['items'][-1]['args']['preview']
        path = self.f.destination / 'agent-integrations-assets.json'
        self.assertTrue(any(source['path'] == str(path) for source in app.plans[token]['sources']))
        outer = json.loads(path.read_bytes())
        outer['runtimes']['pi']['package']['version'] = 'private-outer-drift'
        path.write_text(json.dumps(outer))
        with self.assertRaises(ValueError): app.install({'preview': token})
        self.assertFalse(app.selected('legacy')[0]['enabled'])
        self.assertEqual(list(native.iterdir()), [])

    def test_windows_has_no_admitted_layout_or_inherited_v2_native_evidence(self):
        files = assets.contents(self.f.source, self.f.binary, 'win32')
        catalogue = json.loads(files['agent-integrations-assets.json'][0])
        self.assertIn('observer-bin/vqro-session-report.exe', files)  # legacy ABI retained
        self.assertIn(compiler.REPORTER, files)  # exact v2 manifest name, never executed
        self.assertTrue(all(not row['install_layouts'] for row in catalogue['runtimes'].values()))
        self.assertTrue(all(not f['qualification'] for row in catalogue['runtimes'].values() for f in row['features'].values()))

    def test_bare_codex_version_has_no_raw_layout_match_or_native_writes(self):
        self.f.install(platform='linux')
        parsed, _, _ = fixture()
        native = self.f.root / 'codex-native'; native.mkdir(mode=0o700)
        value = dict(parsed['descriptor'], runtime='codex', family='codex', package={'id': 'vqro.codex', 'version': ''},
                     enabled=False, installed_asset_revision='', config_dir=str(native), executable_argv=[str(self.f.binary)])
        store = Store(self.f.root / 'codex-state')
        reader = Assets(self.f.destination, version_runner=lambda value, home: '0.170.0')
        with mock.patch('agent_integrations_assets.sys.platform', 'linux'):
            with self.assertRaisesRegex(ValueError, 'unique reviewed install layout'):
                reader.build(value, store, self.f.root)
        self.assertEqual(list(native.iterdir()), [])
        self.assertFalse(store.root.exists())

    def test_real_default_controller_from_staged_catalogue_all_layout_labels(self):
        for platform in ('linux', 'macos'):
            for runtime, (family, package_id, version) in assets.PACKAGE_ROWS.items():
                with self.subTest(platform=platform, runtime=runtime):
                    destination = self.f.root / (platform + '-' + runtime)
                    assets.install(self.f.source, self.f.binary, destination, platform=platform)
                    parsed, _, _ = fixture()
                    native = destination / 'private-native'; native.mkdir(mode=0o700)
                    image = destination / 'private-image'; image.write_bytes(b'private dummy, never executed'); image.chmod(0o700)
                    value = dict(copy.deepcopy(parsed['descriptor']), runtime=runtime, family=family,
                                 package={'id': package_id, 'version': ''}, enabled=False,
                                 installed_asset_revision='', config_dir=str(native), executable_argv=[str(image)])
                    store = Store(destination / 'private-state')
                    core = FakeCore('agent-integrations'); core.info = {'state_dir': str(store.root.parent)}
                    core.entries[REGISTRY] = {'version': 1, 'value': {'v': 2, 'profiles': [value]}}
                    app = Integrations(core, home=destination, environment={'PATH': ''}, store=store)
                    app.assets.root = destination  # default factory; REAL on-disk catalogue, no catalogue override
                    calls = []
                    def query(value, home):
                        calls.append(value['_version_query_argv'])
                        return version
                    app.assets.version_runner = query
                    with mock.patch('agent_integrations_assets.sys.platform', 'darwin' if platform == 'macos' else 'linux'):
                        app.preview({'id': value['id']})
                        token = core.live['agent-integrations.preview']['items'][-1]['args']['preview']
                        self.assertTrue(all(not feature['qualified'] for feature in app.plans[token]['features'].values()))
                        app.install({'preview': token})
                        current = app.selected(value['id'])[0]
                        self.assertTrue(current['enabled'])
                        self.assertTrue(app.assets.installed(current, store)['bytes_verified'])
                        self.assertEqual(current['installed_native_tuple']['version_stdout'], version)
                        app.remove({'id': value['id']})
                        self.assertFalse(app.selected(value['id'])[0]['enabled'])
                    self.assertEqual(len(calls), 1)


if __name__ == '__main__': unittest.main()
