"""Private-home integration installer fixtures: no real runtime/config/core/process effects."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
from agent_integrations_files import Files
from agent_integrations_json import Document, merge_hooks, remove_hooks
from agent_integrations_store import Store, activation


class HookPatches(unittest.TestCase):
    def test_exact_foreign_bytes_and_start_end_preserved(self):
        before = b'{ "secret": "unchanged", "hooks": {"SessionStart":[ {"foreign":true} ]}}\n'
        fragments = {event: {'hooks': [{'type': 'command', 'command': 'report --profile one', 'timeout': 1}]}
                     for event in ('SessionStart', 'SessionEnd')}
        after = merge_hooks(before, fragments)
        self.assertIn(b'"secret": "unchanged"', after)
        self.assertIn(b'{"foreign":true}', after)
        self.assertEqual(len(Document(after).value['hooks']['SessionStart']), 2)
        removed = remove_hooks(after, fragments, '--profile one')
        self.assertEqual(Document(removed).value['hooks']['SessionStart'], [{'foreign': True}])
        self.assertEqual(Document(removed).value['hooks']['SessionEnd'], [])

    def test_duplicate_invalid_or_unsupported_json_rejects(self):
        for data in (b'', b'{"hooks":{},"hooks":{}}', b'[]', b'{"x":NaN}', b'{}garbage'):
            with self.subTest(data=data), self.assertRaises(ValueError): Document(data)
        for value in (None, [], 'foreign'):
            with self.assertRaises(ValueError): merge_hooks(json.dumps({'hooks': value}).encode(), {'SessionStart': {}})

    def test_owned_spans_reconstruct_exact_utf8_bytes_without_private_context(self):
        from agent_integrations_store import byte_diff
        before = '{"private":"秘密", "hooks":{"SessionStart":[]}}'.encode()
        fragment = {'hooks': [{'command': 'report --profile one', 'timeout': 1}]}
        after, edits = merge_hooks(before, {event: fragment for event in ('SessionStart', 'SessionEnd')}, with_edits=True)
        current = before
        for edit in edits:
            self.assertEqual(edit['removed'], '')
            current = current[:edit['before_offset']] + edit['added'].encode() + current[edit['before_end']:]
        self.assertEqual(current, after)
        self.assertNotIn('秘密', json.dumps(edits, ensure_ascii=False))
        with self.assertRaisesRegex(ValueError, 'ownership'):
            byte_diff(before, after)

    def test_respaced_or_quoted_owned_marker_is_a_conflict_not_already_removed(self):
        fragment = {'hooks': [{'command': 'report --profile one', 'timeout': 1}]}
        data = merge_hooks(b'{}', {'SessionStart': fragment})
        for marker in ('--profile  one', "--profile 'one'", '--profile=one', '--profile\tone'):
            with self.subTest(marker=marker):
                value = json.loads(data)
                value['hooks']['SessionStart'][0]['hooks'][0]['command'] = 'report ' + marker
                changed = json.dumps(value).encode()
                with self.assertRaisesRegex(ValueError, 'edited'):
                    remove_hooks(changed, {'SessionStart': fragment}, '--profile one')

    def test_modified_owned_fragment_conflicts(self):
        fragment = {'hooks': [{'command': 'report --profile one', 'timeout': 1}]}
        data = merge_hooks(b'{}', {'SessionStart': fragment})
        changed = data.replace(b'"timeout":1', b'"timeout":9')
        with self.assertRaisesRegex(ValueError, 'edited'):
            remove_hooks(changed, {'SessionStart': fragment}, '--profile one')


@unittest.skipUnless(os.name == 'posix', 'secure integration installation is POSIX-only')
class Installer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vqro-integrations-')
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.state = self.home / 'state'
        self.state.mkdir(mode=0o700)
        self.config = self.home / '.claude'
        self.config.mkdir(mode=0o700)
        self.path = self.config / 'settings.json'
        self.original = b'{ "foreign": "keep exact bytes", "hooks":{"SessionStart":[{"foreign":true}]}}\n'
        self.path.write_bytes(self.original)
        self.path.chmod(0o640)
        self.value = {'v': 1, 'id': 'one', 'revision': 1, 'family': 'claude-code', 'runtime': 'claude', 'integration': 'identity-only',
                      'executable_argv': ['claude'], 'config_dir': str(self.config), 'enabled': False,
                      'installed_asset_revision': 'fixture-only'}
        self.files = Files()
        self.store = Store(self.state)
        self.published = []
        self.fragments = {event: {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'report --profile one', 'timeout': 1}]}
                          for event in ('SessionStart', 'SessionEnd')}

    def plan(self):
        return self.store.preview(self.value, [
            {'path': self.store.root / 'bin/vqro-session-report', 'data': b'private fixture reporter', 'role': 'asset', 'mode': 0o700, 'shared': True},
            {'path': self.path, 'data': merge_hooks(self.path.read_bytes(), self.fragments), 'role': 'config', 'mode': 0o640}],
            fragments=self.fragments, owner_command='--profile one')

    def test_ownership_diff_never_contains_repeated_unchanged_foreign_secrets(self):
        secret = 'SYNTHETIC_SECRET_TOKEN_XYZ' * 10
        foreign = {'matcher': '*', 'hooks': [{'type': 'command', 'command': secret}]}
        before = json.dumps({'hooks': {'SessionStart': [foreign] * 50, 'SessionEnd': [foreign] * 50},
                             'private': secret}, separators=(',', ':')).encode()
        self.path.write_bytes(before)
        owned = {'matcher': '*', 'hooks': [{'type': 'command', 'command': '/state/integrations/bin/vqro-session-report claude --profile one --revision 1 --profile-state /state/activation.json', 'timeout': 1}]}
        self.fragments = {event: owned for event in ('SessionStart', 'SessionEnd')}
        plan = self.plan()
        self.assertNotIn('SYNTHETIC_SECRET_TOKEN', json.dumps(plan['changes'][-1]['diff']))

    def test_preview_has_no_effect_and_exact_remove_restores_bytes_mode(self):
        plan = self.plan()
        self.assertFalse(self.store.root.exists())
        self.assertEqual(self.path.read_bytes(), self.original)
        record = self.store.install(plan, self.published.append)
        self.assertEqual(record['state'], 'installed-unobserved')
        self.assertTrue(json.loads(self.store.marker(self.value).read_bytes())['enabled'])
        self.assertTrue(self.published[-1]['enabled'])
        backup = json.loads(Path(record['backup']).read_bytes())
        self.assertEqual(self.files.bytes(backup[str(self.path)]), self.original)
        self.store.remove(self.value, self.published.append)
        self.assertFalse(json.loads(self.store.marker(self.value).read_bytes())['enabled'])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)
        self.assertTrue((self.store.root / 'bin/vqro-session-report').exists(), 'cached hooks keep an inert shared entry point')

    def test_install_and_remove_are_idempotent_but_reinstall_needs_new_revision(self):
        first = self.store.install(self.plan(), self.published.append)
        second = self.store.preview(self.value, [])
        self.assertIn('already_installed', second)
        self.assertEqual(self.store.install(second, self.published.append), first)
        self.store.remove(self.value, self.published.append)
        self.assertEqual(self.store.remove(self.value, self.published.append)['state'], 'revoked-loaded')
        with self.assertRaisesRegex(ValueError, 'revision'): self.plan()
        self.value['revision'] += 1
        self.store.install(self.plan(), self.published.append)
        self.assertEqual(json.loads(self.store.marker(self.value).read_bytes())['revision'], 2)

    def test_private_originals_and_asset_modes_are_previewed_not_published(self):
        plan = self.plan()
        self.assertNotIn('keep exact bytes', json.dumps([change['diff'] for change in plan['changes']]))
        self.store.install(plan, self.published.append)
        for path in (plan['backup'], plan['receipt'], plan['activation'], plan['journal']):
            self.assertEqual(stat.S_IMODE(Path(path).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.store.root / 'bin/vqro-session-report').stat().st_mode), 0o700)
        self.assertNotIn('keep exact bytes', json.dumps(self.published))

    def _assert_changed_activation_survives_failure(self, stage):
        plan = self.plan()
        marker = Path(plan['activation'])
        foreign = b'{"foreign":"human marker bytes, never overwrite"}'
        def fault(current):
            if current == stage:
                marker.write_bytes(foreign); marker.chmod(0o640)
                raise RuntimeError('private injected failure after human marker edit')
        self.store.fault = fault
        with self.assertRaises(RuntimeError): self.store.install(plan, self.published.append)
        self.assertFalse(self.published[-1]['enabled'], 'public withdrawal must be attempted before any cleanup')
        self.assertEqual(marker.read_bytes(), foreign)
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o640)
        self.assertEqual(self.store.status(self.value), 'partial/conflict')
        self.assertTrue(Path(plan['backup']).exists())

    def test_failure_cleanup_preserves_marker_changed_before_activation(self):
        self._assert_changed_activation_survives_failure('wrote:config')

    def test_failure_cleanup_preserves_marker_changed_after_our_activation(self):
        self._assert_changed_activation_survives_failure('activated')

    def test_enable_is_last_after_verified_files_activation_and_receipt(self):
        events = []
        original = self.store.files.replace
        def replace(path, *args, **kwargs):
            events.append(('fs', str(path)))
            return original(path, *args, **kwargs)
        self.store.files.replace = replace
        self.store.install(self.plan(), lambda value: events.append(('public', value['enabled'])))
        self.assertEqual(events[-1], ('public', True), 'no filesystem effects after public enable')
        self.assertTrue(json.loads(self.store.marker(self.value).read_bytes())['enabled'])

    def test_unknown_safety_withdrawal_stops_before_failure_cleanup_files(self):
        plan = self.plan()
        events = []
        original = self.store.files.replace
        def replace(path, *args, **kwargs):
            events.append(('fs', str(path)))
            return original(path, *args, **kwargs)
        self.store.files.replace = replace
        def fault(stage):
            if stage == 'wrote:config': raise RuntimeError('injected staging failure')
        self.store.fault = fault
        def unknown(value):
            events.append(('withdraw-unknown', value['enabled']))
            raise TimeoutError('withdraw acknowledgement unknown')
        with self.assertRaises(TimeoutError): self.store.install(plan, unknown)
        self.assertEqual(events[-1], ('withdraw-unknown', False))
        self.assertTrue(Path(plan['backup']).exists())

    def test_unknown_final_enable_ack_never_triggers_file_cleanup_or_replay(self):
        events = []
        original = self.store.files.replace
        def replace(path, *args, **kwargs):
            events.append(('fs', str(path)))
            return original(path, *args, **kwargs)
        self.store.files.replace = replace
        def unknown(value):
            events.append(('public-unknown', value['enabled']))
            raise TimeoutError('enable acknowledgement unknown')
        with self.assertRaises(TimeoutError): self.store.install(self.plan(), unknown)
        self.assertEqual(events[-1], ('public-unknown', True))
        self.assertEqual(sum(event[0] == 'public-unknown' for event in events), 1)
        self.assertTrue(json.loads(self.store.marker(self.value).read_bytes())['enabled'])
        self.assertEqual(json.loads(self.store.receipt(self.value).read_bytes())['state'], 'installed-unobserved')

    def test_remove_withdraws_public_gate_before_even_lock_or_file_access(self):
        from contextlib import contextmanager
        self.store.install(self.plan(), self.published.append)
        events = []
        original = self.store.files.lock
        @contextmanager
        def lock(path):
            events.append('lock')
            with original(path): yield
        self.store.files.lock = lock
        self.store.remove(self.value, lambda value: events.append(('public', value['enabled'])))
        self.assertEqual(events[0], ('public', False))
        events.clear()
        def unknown(_): raise TimeoutError('public withdrawal acknowledgement unknown')
        with self.assertRaises(TimeoutError): self.store.remove(self.value, unknown)
        self.assertEqual(events, [], 'unknown public withdrawal must stop before filesystem admission')

    def test_drift_invalidates_consent_before_any_write(self):
        plan = self.plan()
        self.path.write_bytes(b'{"human":"edit"}')
        with self.assertRaisesRegex(ValueError, 'drift'): self.store.install(plan, self.published.append)
        self.assertEqual(self.path.read_bytes(), b'{"human":"edit"}')
        self.assertFalse(self.store.root.exists())
        self.assertEqual(self.published, [])

    def test_same_bytes_new_inode_or_mode_invalidates_consent(self):
        for variant in ('inode', 'mode'):
            with self.subTest(variant=variant):
                plan = self.plan()
                if variant == 'inode':
                    other = self.config / 'new'
                    other.write_bytes(self.path.read_bytes()); other.chmod(0o640); other.replace(self.path)
                else: self.path.chmod(0o600)
                with self.assertRaisesRegex(ValueError, 'drift'): self.store.install(plan, self.published.append)

    def test_selective_remove_preserves_human_edits_and_foreign_hooks(self):
        self.store.install(self.plan(), self.published.append)
        value = json.loads(self.path.read_bytes())
        value['later'] = 'human-added'
        value['hooks']['SessionEnd'].append({'foreign-later': True})
        self.path.write_text(json.dumps(value))
        self.store.remove(self.value, self.published.append)
        remaining = json.loads(self.path.read_bytes())
        self.assertEqual(remaining['later'], 'human-added')
        self.assertEqual(remaining['hooks']['SessionStart'], [{'foreign': True}])
        self.assertEqual(remaining['hooks']['SessionEnd'], [{'foreign-later': True}])

    def test_owned_fragment_edit_revokes_then_conflicts_without_overwrite(self):
        self.store.install(self.plan(), self.published.append)
        changed = self.path.read_bytes().replace(b'"timeout":1', b'"timeout":9')
        self.path.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, 'edited'): self.store.remove(self.value, self.published.append)
        self.assertEqual(self.path.read_bytes(), changed)
        self.assertFalse(json.loads(self.store.marker(self.value).read_bytes())['enabled'])
        self.assertEqual(self.store.status(self.value), 'partial/conflict')

    def test_moved_owned_event_revokes_but_never_claims_cleanup_complete(self):
        self.store.install(self.plan(), self.published.append)
        value = json.loads(self.path.read_bytes())
        value['hooks']['PreToolUse'] = [value['hooks']['SessionStart'].pop()]
        changed = json.dumps(value).encode()
        self.path.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, 'moved|edited'):
            self.store.remove(self.value, self.published.append)
        record = json.loads(self.store.receipt(self.value).read_bytes())
        self.assertFalse(record.get('cleanup_complete'))
        self.assertEqual(self.store.status(self.value), 'partial/conflict')
        self.assertEqual(self.path.read_bytes(), changed)
        self.assertFalse(json.loads(self.store.marker(self.value).read_bytes())['enabled'])

    def test_respaced_owned_reference_revokes_but_never_claims_cleanup_complete(self):
        self.store.install(self.plan(), self.published.append)
        changed = self.path.read_bytes().replace(b'--profile one', b'--profile  one')
        self.path.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, 'edited'):
            self.store.remove(self.value, self.published.append)
        record = json.loads(self.store.receipt(self.value).read_bytes())
        self.assertEqual(record['state'], 'partial/conflict')
        self.assertFalse(record.get('cleanup_complete'))
        self.assertEqual(self.path.read_bytes(), changed)
        self.assertFalse(json.loads(self.store.marker(self.value).read_bytes())['enabled'])

    def test_human_permission_edit_is_preserved_by_selective_removal(self):
        self.store.install(self.plan(), self.published.append)
        self.path.chmod(0o600)
        self.store.remove(self.value, self.published.append)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.path.read_bytes())['foreign'], 'keep exact bytes')

    def test_changed_private_originals_are_never_restored_over_native_settings(self):
        record = self.store.install(self.plan(), self.published.append)
        current = self.path.read_bytes()
        Path(record['backup']).write_bytes(b'{"edited":"private originals"}')
        with self.assertRaisesRegex(ValueError, 'originals'):
            self.store.remove(self.value, self.published.append)
        self.assertEqual(self.path.read_bytes(), current)
        self.assertEqual(self.store.status(self.value), 'partial/conflict')
        self.assertFalse(json.loads(self.store.marker(self.value).read_bytes())['enabled'])

    def test_tampered_receipt_cannot_read_or_remove_auth_files(self):
        self.store.install(self.plan(), self.published.append)
        forbidden = self.config / 'auth.json'
        forbidden.write_bytes(b'private fixture secret')
        record_path = self.store.receipt(self.value)
        record = json.loads(record_path.read_bytes())
        record['files'][-1]['path'] = str(forbidden)
        record_path.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, 'target changed'): self.store.remove(self.value, self.published.append)
        self.assertEqual(forbidden.read_bytes(), b'private fixture secret')
        self.assertFalse(json.loads(self.store.marker(self.value).read_bytes())['enabled'])

    def test_symlink_hardlink_and_unsafe_paths_rejected(self):
        original = self.home / 'foreign'
        original.write_bytes(self.original)
        self.path.unlink(); self.path.symlink_to(original)
        with self.assertRaises(ValueError): self.plan()
        self.path.unlink(); os.link(original, self.path)
        with self.assertRaises(ValueError): self.plan()
        with self.assertRaises(ValueError): self.files.read(self.home / '..' / 'auth.json')
        with self.assertRaises(ValueError): self.store.preview(self.value, [
            {'path': self.config / 'auth.json', 'data': b'{}', 'role': 'config'}])

    def test_fault_each_install_stage_retains_private_originals_and_inspectable_state(self):
        for stage in ('backed-up', 'wrote:asset', 'wrote:config', 'published', 'activated'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory(dir=self.home) as directory:
                root = Path(directory)
                state = root / 'state'; state.mkdir(mode=0o700)
                cfg = root / 'claude'; cfg.mkdir(mode=0o700)
                target = cfg / 'settings.json'; target.write_bytes(self.original)
                value = dict(self.value, config_dir=str(cfg))
                store = Store(state, fault=lambda current: (_ for _ in ()).throw(RuntimeError('private crash')) if current == stage else None)
                plan = store.preview(value, [
                    {'path': store.root/'bin/vqro-session-report', 'data': b'fixture', 'role': 'asset', 'shared': True, 'mode': 0o700},
                    {'path': target, 'data': merge_hooks(self.original, self.fragments), 'role': 'config'}],
                    fragments=self.fragments, owner_command='--profile one')
                with self.assertRaises(RuntimeError): store.install(plan, self.published.append)
                self.assertTrue(Path(plan['backup']).exists())
                self.assertTrue(Path(plan['receipt']).exists())
                if stage == 'published':
                    self.assertIn('already_installed', store.preview(value, []),
                                  'a response failure after final enable is inspected, never rolled back/replayed')
                else:
                    with self.assertRaisesRegex(ValueError, 'receipt'): store.preview(value, [])


@unittest.skipUnless(os.name == 'posix', 'integration Settings native installation is POSIX-only')
class SettingsProfiles(unittest.TestCase):
    def setUp(self):
        from agent_fixture import FakeCore
        from agent_integrations import Integrations
        from agent_integrations_assets import Assets, defaults
        from agent_integrations_files import digest
        self.temp = tempfile.TemporaryDirectory(prefix='vqro-settings-home-')
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.state = self.home / 'state'; self.state.mkdir(mode=0o700)
        self.installed = self.home / 'installed'; self.installed.mkdir(mode=0o700)
        self.reporter = self.installed / 'observer-bin/vqro-session-report'
        self.reporter.parent.mkdir(mode=0o700)
        self.reporter.write_bytes(b'fixture reporter; never executed')
        self.plugin = self.installed / 'vqro-session.ts'
        self.plugin.write_text('export const INSTALLED_PROFILE = /* VQRO_SESSION_PROFILE */ null;')
        platform = 'macos' if sys.platform == 'darwin' else sys.platform
        evidence = {'version_stdout': 'fixture-version', 'platform': platform, 'native_mode': 'tui',
                    'source': {'path': 'synthetic fixture source; not native qualification', 'sha256': '0' * 64},
                    'events': {event: 'synthetic-' + event for event in ('start', 'end', 'unknown')},
                    'tests': 'synthetic-private-fixture', 'reviews': ['synthetic-review'], 'gate': 'synthetic-gate',
                    'native_trust': {'state': 'not-applicable', 'evidence': []},
                    'native_execution': 'fixture-only', 'resume': 'unqualified'}
        common = {'qualified': True, 'versions': ['fixture-version'], 'platforms': [platform],
                  'asset_revision': 'private-fixture-only', 'evidence': [evidence],
                  'version_query_argv': ['{executable}', '--version']}
        reporter = {'path': 'observer-bin/vqro-session-report', 'sha256': digest(self.reporter.read_bytes())}
        plugin = {'path': 'vqro-session.ts', 'sha256': digest(self.plugin.read_bytes())}
        self.catalogue = {'v': 1, 'runtimes': {
            'claude': dict(common, family='claude-code', reporter=reporter, reporter_runtime='claude'),
            'pi': dict(common, family='pi', plugin=plugin), 'pi1': dict(common, family='pi', plugin=plugin),
            'codex': dict(common, family='codex', reporter=reporter, reporter_runtime='codex',
                          native_trust='required', hooks_enabled_without_config_write=True)}}
        self.probes = []
        self.core = FakeCore('agent-integrations'); self.core.info = {'state_dir': str(self.state)}
        # These are legacy-v1 behavior fixtures, not fresh-workspace v2 defaults.
        self.core.entries['doc/settings/agent-integrations'] = {'version': 1,
            'value': {'v': 1, 'profiles': defaults(self.home, {})}}
        self.assets = Assets(self.installed, catalogue=self.catalogue,
                             version_runner=lambda value, home: self.probes.append(value['id']) or 'fixture-version')
        self.app = Integrations(self.core, home=self.home, environment={}, assets=self.assets)

    def test_direct_settings_popup_has_a_declared_panel(self):
        self.assertEqual(self.core.value('view/settings.page.agent-integrations')['kind'], 'panel')

    def preview(self, identifier):
        return self.app.preview({'id': identifier})

    def install(self, identifier):
        self.preview(identifier)
        row = self.core.live['agent-integrations.preview']['items'][-1]
        return self.app.install(row['args'])

    def test_repeated_foreign_hooks_never_leak_unchanged_secrets_into_live_preview(self):
        secret = 'SYNTHETIC_SECRET_TOKEN_XYZ' * 10
        foreign = {'matcher': '*', 'hooks': [{'type': 'command', 'command': secret}]}
        directory = self.home / '.claude'; directory.mkdir(mode=0o700)
        target = directory / 'settings.json'
        before = json.dumps({'hooks': {'SessionStart': [foreign] * 50, 'SessionEnd': [foreign] * 50},
                             'private': secret}, separators=(',', ':')).encode()
        target.write_bytes(before)
        self.preview('claude-default')
        self.assertNotIn('SYNTHETIC_SECRET_TOKEN', json.dumps(self.core.live))
        self.assertEqual(target.read_bytes(), before, 'Preview has no native writes')

    def test_page_is_off_until_selected_preview_then_explicit_install(self):
        self.app.refresh()
        self.assertEqual(self.probes, [])
        self.assertFalse((self.state / 'integrations').exists())
        self.assertFalse((self.home / '.claude').exists())
        self.preview('claude-default')
        shown = json.dumps(self.core.live['agent-integrations.preview'])
        for expected in ('SessionStart', 'SessionEnd', 'timeout', 'activation', 'originals-', 'receipt', '0600', str(self.home)):
            self.assertIn(expected, shown)
        self.assertFalse((self.home / '.claude').exists())
        token = self.core.live['agent-integrations.preview']['items'][-1]['args']
        self.app.install(token)
        self.assertTrue((self.home / '.claude/settings.json').exists())
        descriptor = self.core.value('doc/settings/agent-integrations')['profiles'][0]
        self.assertTrue(descriptor['enabled'])
        self.assertEqual(descriptor['integration'], 'identity-only')
        with self.assertRaisesRegex(ValueError, 'consumed'): self.app.install(token)
        self.app.remove({'id': 'claude-default'})
        self.assertFalse((self.home / '.claude/settings.json').exists())

    def test_pi_and_pi1_are_separate_qualified_profiles_without_settings_auth_reads(self):
        self.install('pi-default'); self.install('pi1-default')
        for directory, identifier in (('.pi/agent', 'pi-default'), ('.pi/agent1', 'pi1-default')):
            installed = (self.home / directory / 'extensions/vqro-session.ts').read_text()
            self.assertIn(identifier, installed)
            self.assertIn('activation_path', installed)
            self.assertNotIn('VQRO_SESSION_PROFILE', installed)
            self.assertFalse((self.home / directory / 'settings.json').exists())
            self.assertFalse((self.home / directory / 'auth.json').exists())
        self.assertEqual(self.probes, ['pi-default', 'pi1-default'])

    def test_missing_assets_unknown_version_and_disabled_codex_fail_closed(self):
        self.catalogue['runtimes']['pi']['qualified'] = False
        self.assertEqual(self.preview('pi-default')['state'], 'unsupported')
        self.assertEqual(self.probes, [])
        self.assets.version_runner = lambda *_: 'unknown-version'
        self.assertEqual(self.preview('claude-default')['state'], 'unsupported')
        self.assets.version_runner = lambda *_: 'fixture-version'
        codex = self.home / '.codex'; codex.mkdir(mode=0o700)
        policy = codex / 'config.toml'; policy.write_text('[features]\nhooks=false\n')
        before = policy.read_bytes()
        self.assertEqual(self.preview('codex-default')['state'], 'unsupported')
        self.assertEqual(policy.read_bytes(), before)
        self.assertFalse((codex / 'hooks.json').exists())

    def test_codex_keeps_toml_unchanged_and_reports_awaiting_native_trust(self):
        codex = self.home / '.codex'; codex.mkdir(mode=0o700)
        policy = codex / 'config.toml'; policy.write_text('# foreign settings left untouched\n')
        before = policy.read_bytes()
        self.assertEqual(self.install('codex-default')['state'], 'installed; awaiting native trust')
        self.assertEqual(policy.read_bytes(), before)
        hooks = json.loads((codex / 'hooks.json').read_bytes())['hooks']
        self.assertEqual(set(hooks), {'SessionStart', 'SessionEnd'})
        self.assertNotIn('trust', json.dumps(hooks))
        self.app.remove({'id': 'codex-default'})
        self.assertEqual(policy.read_bytes(), before)

    def test_shared_directory_needs_explicit_preferred_resume_profile(self):
        self.app.configure({'id': 'pi1-default', 'field': 'config_dir', 'value': str(self.home / '.pi/agent')})
        from agent_integrations_assets import Unsupported
        with self.assertRaises(Unsupported): self.preview('pi-default')
        self.app.prefer({'id': 'pi-default'})
        self.install('pi-default')
        with self.assertRaises(Unsupported): self.preview('pi1-default')

    def test_registry_and_source_drift_invalidate_preview_before_native_files(self):
        self.preview('claude-default')
        token = self.core.live['agent-integrations.preview']['items'][-1]['args']
        self.reporter.write_bytes(b'changed packaged asset')
        with self.assertRaisesRegex(ValueError, 'asset changed'): self.app.install(token)
        self.assertFalse((self.home / '.claude').exists())
        self.preview('pi-default')
        token = self.core.live['agent-integrations.preview']['items'][-1]['args']
        self.app.configure({'id': 'pi-default', 'field': 'config_dir', 'value': str(self.home / 'other-pi')})
        with self.assertRaises(ValueError): self.app.install(token)
        self.assertFalse((self.home / '.pi').exists())

    def test_missing_or_rpc_only_mode_evidence_does_not_qualify_hand_typed_tui(self):
        row = self.catalogue['runtimes']['pi']['evidence'][0]
        row.pop('native_mode')
        self.assertEqual(self.preview('pi-default')['state'], 'unsupported')
        row['native_mode'] = 'rpc'
        row['native_execution'] = 'private-native'
        self.catalogue['runtimes']['pi']['lifecycle_qualified'] = True
        self.assertEqual(self.preview('pi-default')['state'], 'unsupported')
        self.assertEqual(self.probes, [])
        with self.assertRaisesRegex(ValueError, 'not a user toggle'):
            self.app.configure({'id': 'pi-default', 'field': 'native_mode', 'value': 'rpc'})

    def test_install_qualification_never_implies_native_end_liveness_qualification(self):
        self.catalogue['runtimes']['pi']['lifecycle_qualified'] = True
        self.install('pi-default')
        value, _ = self.app.selected('pi-default')
        self.assertFalse(value['lifecycle_qualified'], 'fixture-only evidence cannot qualify native end/liveness')
        self.catalogue['runtimes']['pi1']['lifecycle_qualified'] = True
        self.catalogue['runtimes']['pi1']['evidence'][0]['native_execution'] = 'private-native'  # synthetic declaration for this branch only
        self.install('pi1-default')
        other, _ = self.app.selected('pi1-default')
        self.assertTrue(other['lifecycle_qualified'])

    def test_status_is_revision_fenced_and_start_does_not_claim_end_trust(self):
        self.catalogue['runtimes']['codex']['lifecycle_qualified'] = True
        self.catalogue['runtimes']['codex']['evidence'][0]['native_execution'] = 'private-native'  # synthetic qualification fixture
        self.install('codex-default')
        value, _ = self.app.selected('codex-default')
        self.core.live['agent-integrations-status'] = {'v': 1, 'profiles': {'codex-default': {
            'revision': value['revision'], 'observation': 'observed', 'unique_panes': 1, 'ambiguous_panes': 0,
            'events_observed': ['start'], 'reasons': []}}}
        self.app.refresh()
        shown = json.dumps(self.core.live['settings.page.agent-integrations'])
        self.assertIn('awaiting native trust', shown)
        row = self.core.live['agent-integrations-status']['profiles']['codex-default']
        row['events_observed'] = ['start', 'end']
        self.app.refresh()
        self.assertIn('codex-default \\u00b7 observed', json.dumps(self.core.live['settings.page.agent-integrations']))
        row['revision'] += 1
        self.app.refresh()
        self.assertIsNone(self.app.observation(value))
        self.assertIn('awaiting native trust', json.dumps(self.core.live['settings.page.agent-integrations']))

    def version_query(self, output=b'fixture-version\n', *, stderr=False, code=0, clock=None):
        """Mock every process/selector/descriptor effect; never execute the selected argv."""
        import agent_integrations_assets as assets
        child = Mock(returncode=code)
        child.stdout.fileno.return_value = 101
        child.stderr.fileno.return_value = 102
        stream = child.stderr if stderr else child.stdout
        selector = Mock()
        selector.get_map.side_effect = [{101: stream}, {}]
        selector.select.return_value = [(SimpleNamespace(fileobj=stream), 1)]
        value = dict(self.app.values()[0], executable_argv=['fixture-cli'],
                     _version_query_argv=['fixture-cli', '--version'])
        with patch.object(assets.subprocess, 'Popen', return_value=child) as spawn, \
             patch.object(assets.selectors, 'DefaultSelector') as factory, \
             patch.object(assets.os, 'set_blocking'), \
             patch.object(assets.os, 'read', return_value=output), \
             patch.object(assets.os, 'killpg') as kill, \
             patch.object(assets.time, 'monotonic', side_effect=clock or [0, 0, 0]):
            factory.return_value.__enter__.return_value = selector
            try:
                result = assets.Assets._version(value, self.home)
            finally:
                self.assertEqual(spawn.call_args.args[0], ['fixture-cli', '--version'])
                self.assertEqual(set(spawn.call_args.kwargs['env']), {'HOME', 'PATH', 'CLAUDE_CONFIG_DIR'})
                self.assertEqual(spawn.call_args.kwargs['env']['HOME'], str(self.home))
                self.assertTrue(spawn.call_args.kwargs['start_new_session'])
                child.stdout.close.assert_called_once()
                child.stderr.close.assert_called_once()
                kill.assert_not_called()
        return result

    def test_selected_version_query_is_mocked_and_clears_session_environment(self):
        with patch.dict(os.environ, {'HERDR_FIXTURE': 'never-inherited', 'VQRO_FIXTURE': 'never-inherited'}):
            self.assertEqual(self.version_query(), 'fixture-version')

    def test_selected_version_query_rejects_oversize_stderr_bad_utf8_and_exit(self):
        from agent_integrations_assets import Unsupported
        for options in ({'output': b'x' * 4097}, {'stderr': True}, {'output': b'\xff'}, {'code': 7}):
            with self.subTest(options=list(options)), self.assertRaises(Unsupported):
                self.version_query(**options)

    def test_selected_version_query_deadline_fails_closed(self):
        from agent_integrations_assets import Unsupported
        with self.assertRaisesRegex(Unsupported, 'deadline'):
            self.version_query(clock=[0, 3])

    def test_version_probe_never_accepts_runtime_flags_or_an_unqualified_loader_prefix(self):
        for argv in (['codex', 'exec', 'prompt'], ['pi', '--print'], ['pi', '--session', 'private']):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                self.app.configure({'id': 'pi-default', 'field': 'executable_argv', 'value': json.dumps(argv)})
        script, loader = str(self.home / 'native-cli.js'), str(self.home / 'qualified-node-loader')
        self.app.configure({'id': 'pi-default', 'field': 'executable_argv', 'value': json.dumps([loader, script])})
        self.assertEqual(self.preview('pi-default')['state'], 'unsupported')
        self.assertEqual(self.probes, [])
        declaration = self.catalogue['runtimes']['pi']
        declaration['version_query_argv'] = ['{executable}', '{script}', '--version']
        self.assertEqual(self.preview('pi-default')['state'], 'unsupported', 'template alone cannot authorize any script')
        declaration['qualified_prefixes'] = [[loader, script]]
        self.assertEqual(self.preview('pi-default')['state'], 'preview')
        self.assertEqual(self.probes, ['pi-default'])

    def test_claude_empty_and_nfd_override_are_unsupported_without_fallback_or_io(self):
        from agent_integrations_assets import defaults
        for directory in ('', str(self.home / 'cafe\u0301')):
            with self.subTest(directory=directory), self.assertRaisesRegex(ValueError, 'unsupported config directory'):
                defaults(self.home, {'CLAUDE_CONFIG_DIR': directory})
        value = self.app.values()[0]
        reads = []
        original = self.assets.files.read
        self.assets.files.read = lambda path, **kwargs: reads.append(str(path)) or original(path, **kwargs)
        for directory in ('', str(self.home / 'cafe\u0301'), str(self.home / 'caf\u00e9'),
                          str(self.home) + '/./claude', str(self.home) + '/x/../claude'):
            with self.subTest(directory=directory), self.assertRaisesRegex(ValueError, 'unsupported config directory'):
                self.assets.build(dict(value, config_dir=directory), self.app.store, self.home)
        self.assertEqual(reads, [])
        self.assertEqual(self.probes, [])

    def test_unsupported_claude_override_is_visible_without_hiding_other_profiles(self):
        self.core.entries.pop('doc/settings/agent-integrations')  # explicitly exercise fresh defaults
        self.app.environment['CLAUDE_CONFIG_DIR'] = ''
        self.app.refresh()
        shown = json.dumps(self.core.live['settings.page.agent-integrations'])
        self.assertIn('unsupported config directory', shown)
        self.assertIn('Raw override (not substituted)', shown)
        self.assertEqual({row['id'] for row in self.app.values()}, {'pi-default', 'pi1-default', 'codex-default'})
        self.assertEqual(self.probes, [])
        self.assertFalse((self.home / '.claude').exists())
        self.assertIsNone(self.core.value('doc/settings/agent-integrations'))

    def test_explicit_unmappable_claude_configuration_rejects_before_private_or_native_io(self):
        startup_transactions = list(self.core.transactions)
        reads = []
        original = self.app.store.files.read
        self.app.store.files.read = lambda path, **kwargs: reads.append(str(path)) or original(path, **kwargs)
        for directory in ('', str(self.home / 'cafe\u0301'), str(self.home) + '/./claude', str(self.home) + '/x/../claude'):
            with self.subTest(directory=directory), self.assertRaisesRegex(ValueError, 'unsupported config directory'):
                self.app.configure({'id': 'claude-default', 'field': 'config_dir', 'value': directory})
        self.assertEqual(reads, [])
        self.assertEqual(self.core.transactions, startup_transactions, 'invalid configuration adds no transactions')

    def test_authoritative_owner_cut_is_after_local_serialization_before_install_effects(self):
        import copy
        self.preview('claude-default')
        token = self.core.live['agent-integrations.preview']['items'][-1]['args']
        authoritative = copy.deepcopy(self.core.entries)
        class AfterWait:
            def __enter__(inner):
                authoritative['doc/principals/owner']['value'] = 'new-owner'
                return inner
            def __exit__(inner, *_): return False
        self.app.lock = AfterWait()
        self.core.fresh = lambda: setattr(self.core, 'entries', copy.deepcopy(authoritative))
        from vqro_ext import VqroError
        with self.assertRaises(VqroError): self.app.install(token)
        self.assertFalse((self.state / 'integrations').exists())
        self.assertFalse((self.home / '.claude').exists())

    def test_authoritative_descriptor_drift_and_degraded_state_admit_no_files(self):
        import copy
        self.preview('claude-default')
        token = self.core.live['agent-integrations.preview']['items'][-1]['args']
        authoritative = copy.deepcopy(self.core.entries)
        values = self.app.values()
        values[0] = dict(values[0], config_dir=str(self.home / 'changed-claude'))
        authoritative['doc/settings/agent-integrations'] = {'version': 1, 'value': {'v': 1, 'profiles': values}}
        self.core.fresh = lambda: setattr(self.core, 'entries', copy.deepcopy(authoritative))
        with self.assertRaises(ValueError): self.app.install(token)
        self.assertFalse((self.state / 'integrations').exists())
        self.assertFalse((self.home / '.claude').exists())
        self.core.fresh = lambda: None
        self.preview('pi-default')
        token = self.core.live['agent-integrations.preview']['items'][-1]['args']
        self.core.degraded = 'known event gap'
        from vqro_ext import VqroError
        with self.assertRaises(VqroError): self.app.install(token)
        self.assertFalse((self.state / 'integrations').exists())
        self.assertFalse((self.home / '.pi').exists())

    def test_remove_rechecks_authoritative_owner_before_any_private_or_native_effect(self):
        import copy
        self.install('claude-default')
        target = self.home / '.claude/settings.json'
        before = target.read_bytes()
        value, _ = self.app.selected('claude-default')
        marker = self.app.store.marker(value)
        old_marker = marker.read_bytes()
        authoritative = copy.deepcopy(self.core.entries)
        authoritative['doc/principals/owner']['value'] = 'new-owner'
        self.core.fresh = lambda: setattr(self.core, 'entries', copy.deepcopy(authoritative))
        from vqro_ext import VqroError
        with self.assertRaises(VqroError): self.app.remove({'id': 'claude-default'})
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(marker.read_bytes(), old_marker)

    def test_only_owner_can_consent_and_profiles_have_resolved_overrides(self):
        from agent_integrations_assets import defaults
        values = defaults(self.home, {'PI_CODING_AGENT_DIR': str(self.home / 'explicit-pi'), 'CODEX_HOME': str(self.home / 'explicit-codex')})
        self.assertEqual(values[1]['config_dir'], str(self.home / 'explicit-pi'))
        self.assertEqual(values[2]['config_dir'], str(self.home / '.pi/agent1'))
        self.assertEqual(values[3]['config_dir'], str(self.home / 'explicit-codex'))
        nfd = str(self.home / 'cafe\u0301')
        for variable, index in (('PI_CODING_AGENT_DIR', 1), ('CODEX_HOME', 3)):
            self.assertEqual(defaults(self.home, {variable: nfd})[index]['config_dir'], nfd,
                             'the Claude-specific refusal must not normalize other runtime roots')
        self.core.caller_record = {'actor': 'p:agent', 'principal': 'owner'}
        from vqro_ext import VqroError
        with self.assertRaises(VqroError): self.preview('pi-default')
        self.assertEqual(self.probes, [])


if __name__ == '__main__': unittest.main()
