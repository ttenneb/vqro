"""Store mechanisms in disposable directories, never native activation/qualification."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from test_vqro_plugin_plan import fixture
import vqro_plugin as policy
import vqro_plugin_plan as plan
from agent_integrations_store import Store, activation, marker_diff, profile
from agent_integrations_json import merge_hooks, remove_hooks


class PluginStore(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vqro-plugin-store-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / 'state'; self.state.mkdir(mode=0o700)
        parsed, self.catalogue, self.data = fixture()
        self.value = copy.deepcopy(parsed['descriptor'])
        self.value.update(enabled=False, config_dir=str(self.root / 'native-profile'))
        self.value['installed_native_tuple'] = {'runtime': 'pi', 'version_stdout': 'fixture-version', 'platform': 'linux',
            'native_mode': 'tui', 'activation_source': 'installed', 'profile_revision': self.value['revision'],
            'asset_revision': self.value['installed_asset_revision'], 'executable_identity': [
                {'canonical_path': '/fixture/bin/pi', 'size': 1, 'mtime_ns': '1', 'sha256': 'a' * 64}]}
        self.store = Store(self.state)
        self.published = []

    def bundle(self):
        parsed = policy.parse_registry({'v': 2, 'profiles': [self.value]})['profiles']['p']
        return parsed, plan.package_bundle(parsed, self.catalogue, self.data, str(self.state))

    def preview(self):
        parsed, bundle = self.bundle()
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        return self.store.preview(self.value, bundle['writes'] + [
            {'path': native, 'role': 'asset', 'data': plan.render_native_entry(parsed, bundle), 'mode': 0o600}])

    def test_v2_fresh_install_private_receipt_tuple_and_remove_retains_code(self):
        preview = self.preview()
        self.assertFalse(self.store.root.exists())
        record = self.store.install(preview, self.published.append)
        self.assertEqual(record['installed_native_tuple'], self.value['installed_native_tuple'])
        self.assertEqual(record['profile']['installed_native_tuple'], record['installed_native_tuple'])
        self.assertTrue(self.published[-1]['enabled'])
        self.assertEqual(json.loads(activation(self.value, True))['v'], 2)
        self.assertIn('already_installed', self.store.preview(self.value, []))
        parsed, bundle = self.bundle()
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        self.assertTrue(native.exists())
        result = self.store.remove(self.value, self.published.append)
        self.assertTrue(result['cleanup_complete'])
        self.assertFalse(self.published[-1]['enabled'])
        self.assertFalse(native.exists())
        self.assertTrue(all(Path(row['path']).exists() for row in bundle['assets']))

    def test_foreign_native_entry_and_wrong_shared_classification_refuse(self):
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        native.parent.mkdir(parents=True, mode=0o700)
        native.write_bytes(b'foreign'); native.chmod(0o600)
        with self.assertRaisesRegex(ValueError, 'collision'): self.preview()
        parsed, bundle = self.bundle()
        write = dict(bundle['writes'][0], shared=False)
        with self.assertRaisesRegex(ValueError, 'classification'): self.store.preview(self.value, [write])

    def test_finite_asset_and_native_target_gate_precedes_target_access(self):
        for path in (self.root / 'auth.json', Path(self.value['config_dir']) / 'extensions/index.ts',
                     self.store.root / 'packages/vqro.pi/not-a-digest/extensions/vqro-session.ts',
                     self.store.root / ('packages/vqro.pi/' + 'a' * 64 + '/extra.ts')):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.store.preview(self.value, [{'path': path, 'role': 'asset', 'data': b'not-approved'}])
            self.assertFalse(path.exists())

    def test_v2_asset_permissions_and_binary_classification_are_fixed(self):
        parsed, bundle = self.bundle()
        for mutation in ({'mode': 0o777}, {'mode': True}, {'binary': True}):
            write = dict(bundle['writes'][0], **mutation)
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, 'classification'):
                self.store.preview(self.value, [write])

    def test_changed_owned_entry_revokes_but_never_deletes_human_bytes(self):
        preview = self.preview(); self.store.install(preview, self.published.append)
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        native.write_bytes(b'human edit')
        with self.assertRaisesRegex(ValueError, 'changed'): self.store.remove(self.value, self.published.append)
        self.assertFalse(self.published[-1]['enabled'])
        self.assertEqual(native.read_bytes(), b'human edit')

    def test_tampered_receipt_cannot_read_outside_native_footprint(self):
        self.store.install(self.preview(), self.published.append)
        target = self.root / 'never-read-auth.json'; target.write_bytes(b'private fixture')
        receipt = self.store.receipt(self.value)
        record = json.loads(receipt.read_bytes()); record['files'][0]['path'] = str(target)
        receipt.write_text(json.dumps(record)); receipt.chmod(0o600)
        original = self.store.files.read
        def guarded(path, **kwargs):
            self.assertNotEqual(Path(path), target)
            return original(path, **kwargs)
        with mock.patch.object(self.store.files, 'read', side_effect=guarded), self.assertRaises(ValueError):
            self.store.preview(self.value, [])

    def test_v2_marker_rejects_unknown_or_nonboolean_features(self):
        before = activation(self.value, True)
        self.assertTrue(marker_diff(before, activation(self.value, False)))
        for change in ({'extra': False}, {'state': 1}):
            value = json.loads(before); value['features'].update(change)
            with self.assertRaises(ValueError): marker_diff(json.dumps(value).encode(), before)

    def test_edited_plugin_config_command_is_conflict_not_foreign_or_already_removed(self):
        import shlex
        parsed, bundle = self.bundle()
        config = plan.entry_config(parsed)
        argv = ['/fixture/reporter', '--plugin-config', plan.canonical(config).decode()]
        fragment = {'Stop': {'matcher': '*', 'hooks': [{'type': 'command', 'command': shlex.join(argv), 'timeout': 1}]}}
        for change in ('executable', 'revision', 'null-revision', 'schema', 'kind', 'json-syntax', 'moved-marker', 'malformed-quote'):
            actual = copy.deepcopy(fragment)
            if change == 'executable': changed = ['/different/reporter', *argv[1:]]
            elif change in ('revision', 'null-revision', 'schema', 'kind'):
                updated = copy.deepcopy(config)
                if change == 'revision': updated['binding']['profile_revision'] += 1
                elif change == 'null-revision': updated['binding']['profile_revision'] = None
                elif change == 'schema': updated['v'] = None
                else: updated['binding']['kind'] = None
                changed = [argv[0], '--plugin-config', plan.canonical(updated).decode()]
            else: changed = list(argv)
            if change == 'json-syntax': changed[-1] += ' trailing-junk'
            actual['Stop']['hooks'][0]['command'] = shlex.join(changed) + (" '" if change == 'malformed-quote' else '')
            if change == 'moved-marker':
                actual['Stop']['hooks'][0].update(command='unrelated', note=plan.canonical(config).decode())
            data = merge_hooks(None, actual)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'edited'):
                remove_hooks(data, fragment)

    def test_malformed_owned_binding_cannot_report_store_cleanup_complete(self):
        self.assert_edited_hook_conflict()

    def test_invalid_json_with_profile_marker_cannot_report_store_cleanup_complete(self):
        self.assert_edited_hook_conflict(invalid_json=True)

    def assert_edited_hook_conflict(self, invalid_json=False):
        import shlex
        value = copy.deepcopy(self.value)
        value.update(runtime='codex', family='codex', package={'id': 'vqro.codex', 'version': value['package']['version']})
        value['installed_native_tuple']['runtime'] = 'codex'
        parsed = policy.parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
        def fragments(config):
            command = shlex.join(['/fixture/reporter', '--plugin-config', plan.canonical(config).decode()])
            return {'Stop': {'matcher': '*', 'hooks': [{'type': 'command', 'command': command, 'timeout': 1}]}}
        target = Path(value['config_dir']) / 'hooks.json'; target.parent.mkdir(mode=0o700)
        original = b'{"foreign":"keep"}\n'; target.write_bytes(original); target.chmod(0o640)
        expected = fragments(plan.entry_config(parsed))
        preview = self.store.preview(value, [{'path': target, 'role': 'config', 'mode': 0o640,
             'data': merge_hooks(original, expected)}], fragments=expected)
        self.store.install(preview, self.published.append)
        malformed = plan.entry_config(parsed)
        if not invalid_json: malformed['binding']['profile_revision'] = None
        edited_fragments = fragments(malformed)
        if invalid_json:
            argv = shlex.split(edited_fragments['Stop']['hooks'][0]['command']); argv[-1] += ' trailing-junk'
            edited_fragments['Stop']['hooks'][0]['command'] = shlex.join(argv)
        edited = merge_hooks(original, edited_fragments); target.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, 'edited'): self.store.remove(value, self.published.append)
        self.assertFalse(self.published[-1]['enabled'])
        self.assertEqual(target.read_bytes(), edited)
        record = json.loads(self.store.receipt(value).read_bytes())
        self.assertEqual(record['state'], 'partial/conflict')
        self.assertFalse(record.get('cleanup_complete', False))

    def test_codex_state_hook_union_uses_owned_node_merge_and_preserves_foreign_bytes(self):
        value = copy.deepcopy(self.value)
        value.update(runtime='codex', family='codex', package={'id': 'vqro.codex', 'version': value['package']['version']})
        value['installed_native_tuple']['runtime'] = 'codex'
        target = Path(value['config_dir']) / 'hooks.json'
        target.parent.mkdir(mode=0o700)
        foreign = b'{"foreign":"preserve exact"}\n'; target.write_bytes(foreign); target.chmod(0o640)
        fragment = {'Stop': {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'fixture-reporter', 'timeout': 1}]}}
        preview = self.store.preview(value, [{'path': target, 'role': 'config', 'mode': 0o640,
             'data': merge_hooks(foreign, fragment)}], fragments=fragment)
        self.store.install(preview, self.published.append)
        self.store.remove(value, self.published.append)
        self.assertEqual(target.read_bytes(), foreign)


if __name__ == '__main__': unittest.main()
