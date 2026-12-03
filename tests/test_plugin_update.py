"""Explicit update journal mechanisms in private fixtures, never native qualification."""
import copy
import json
from pathlib import Path
import unittest
from unittest import mock
import test_plugin_store as fixtures
import vqro_plugin as policy
import vqro_plugin_plan as compiler
from agent_integrations_json import merge_hooks


class Updates(fixtures.PluginStore):
    def update_preview(self):
        new = copy.deepcopy(self.value)
        new['revision'] += 1
        new['installed_native_tuple']['profile_revision'] = new['revision']
        new['features']['testing'] = True
        parsed = policy.parse_registry({'v': 2, 'profiles': [new]})['profiles']['p']
        bundle = compiler.package_bundle(parsed, self.catalogue, self.data, str(self.state))
        native = Path(new['config_dir']) / 'extensions/vqro/index.ts'
        return self.store.preview(new, bundle['writes'] + [
            {'path': native, 'role': 'asset', 'data': compiler.render_native_entry(parsed, bundle), 'mode': 0o600}], update=True)

    def test_update_withdraws_old_revision_first_enables_new_last_and_retains_originals(self):
        old = self.store.install(self.preview(), self.published.append)
        preview = self.update_preview()
        self.assertEqual(preview['replaces_profile']['revision'], self.value['revision'])
        self.published.clear()
        result = self.store.install(preview, self.published.append)
        self.assertEqual([(row['revision'], row['enabled']) for row in self.published], [(2, False), (3, True)])
        self.assertTrue(Path(old['backup']).exists())
        self.assertTrue(Path(result['backup']).exists())
        self.assertTrue(result['profile']['features']['testing'])
        self.store.remove(result['profile'], self.published.append)
        self.assertFalse((Path(self.value['config_dir']) / 'extensions/vqro/index.ts').exists())

    def test_unknown_update_withdrawal_stops_before_any_store_file_access(self):
        self.store.install(self.preview(), self.published.append)
        preview = self.update_preview()
        def unknown(_value): raise RuntimeError('unknown acknowledgement')
        with mock.patch.object(self.store.files, 'read', side_effect=AssertionError('read before withdrawal')):
            with self.assertRaisesRegex(RuntimeError, 'unknown'): self.store.install(preview, unknown)

    def test_edited_entry_refuses_update_without_adopting_human_bytes(self):
        self.store.install(self.preview(), self.published.append)
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        native.write_bytes(b'human edit')
        with self.assertRaises(ValueError): self.update_preview()
        self.assertEqual(native.read_bytes(), b'human edit')

    def test_retained_original_drift_refuses_after_withdrawal_before_native_changes(self):
        old = self.store.install(self.preview(), self.published.append)
        preview = self.update_preview()
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        expected = native.read_bytes()
        Path(old['backup']).write_bytes(b'changed backup')
        self.published.clear()
        with self.assertRaises(ValueError): self.store.install(preview, self.published.append)
        self.assertFalse(self.published[-1]['enabled'])
        self.assertEqual(native.read_bytes(), expected)

    def test_missing_owned_entry_is_not_silently_recreated(self):
        self.store.install(self.preview(), self.published.append)
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'; native.unlink()
        with self.assertRaisesRegex(ValueError, 'drift'): self.update_preview()
        self.assertFalse(native.exists())

    def test_unknown_final_enable_does_not_compensate_or_replay_update(self):
        self.store.install(self.preview(), self.published.append)
        preview = self.update_preview(); calls = []
        def publish(value):
            calls.append(value)
            if value['enabled']: raise RuntimeError('unknown final enable')
        with self.assertRaisesRegex(RuntimeError, 'unknown final'): self.store.install(preview, publish)
        self.assertEqual([(row['revision'], row['enabled']) for row in calls], [(2, False), (3, True)])
        record = json.loads(self.store.receipt(self.value).read_bytes())
        self.assertEqual(record['state'], 'installed-unobserved')
        self.assertTrue(json.loads(self.store.marker(self.value).read_bytes())['enabled'])
        self.assertTrue(record['profile']['features']['testing'])

    def test_receipt_derivation_snapshot_is_the_same_cas_base(self):
        self.store.install(self.preview(), self.published.append)
        receipt = self.store.receipt(self.value)
        read = self.store.files.read; changed = False
        def racing_read(path, **kwargs):
            nonlocal changed
            snapshot = read(path, **kwargs)
            if Path(path) == receipt and not changed:
                changed = True
                human = json.loads(self.store.files.bytes(snapshot))
                human['profile']['executable_argv'] = ['changed-native-identity']
                receipt.write_text(json.dumps(human))
            return snapshot
        native = Path(self.value['config_dir']) / 'extensions/vqro/index.ts'
        before = native.read_bytes()
        with mock.patch.object(self.store.files, 'read', side_effect=racing_read):
            preview = self.update_preview()
        with self.assertRaisesRegex(ValueError, 'state changed'): self.store.install(preview, self.published.append)
        self.assertEqual(native.read_bytes(), before)
        self.assertFalse(self.published[-1]['enabled'])

    def test_hook_update_preserves_foreign_drift_and_private_diffs(self):
        import shlex
        value = copy.deepcopy(self.value)
        value.update(runtime='codex', family='codex', package={'id': 'vqro.codex', 'version': value['package']['version']})
        value['installed_native_tuple']['runtime'] = 'codex'
        def fragments(value, event):
            parsed = policy.parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
            command = shlex.join(['/fixture/reporter', '--plugin-config', compiler.canonical(compiler.entry_config(parsed)).decode()])
            return {event: {'matcher': '*', 'hooks': [{'type': 'command', 'command': command, 'timeout': 1}]}}
        target = Path(value['config_dir']) / 'hooks.json'; target.parent.mkdir(mode=0o700)
        original = b'{"foreign":"old"}\n'; target.write_bytes(original); target.chmod(0o640)
        old_fragments = fragments(value, 'Stop')
        old = self.store.install(self.store.preview(value, [{'path': target, 'role': 'config', 'mode': 0o640,
            'data': merge_hooks(original, old_fragments)}], fragments=old_fragments), self.published.append)
        drift = json.loads(target.read_bytes()); drift['foreign'] = 'SYNTHETIC_PRIVATE_SECRET'
        target.write_text(json.dumps(drift))
        new = copy.deepcopy(value); new['revision'] += 1; new['installed_native_tuple']['profile_revision'] += 1
        new_fragments = fragments(new, 'SessionStart')
        preview = self.store.preview(new, [{'path': target, 'role': 'config', 'mode': 0o640, 'derive_config': True}],
                                     fragments=new_fragments, update=True)
        self.assertNotIn('SYNTHETIC_PRIVATE_SECRET', json.dumps(preview['changes'][0]['diff']))
        updated = self.store.install(preview, self.published.append)
        current = json.loads(target.read_bytes())
        self.assertEqual(current['foreign'], 'SYNTHETIC_PRIVATE_SECRET')
        self.assertEqual(current['hooks']['Stop'], [])
        self.assertEqual(len(current['hooks']['SessionStart']), 1)
        self.store.remove(updated['profile'], self.published.append)
        current = json.loads(target.read_bytes())
        self.assertEqual(current['foreign'], 'SYNTHETIC_PRIVATE_SECRET')
        self.assertEqual(current['hooks']['SessionStart'], [])
        self.assertTrue(Path(old['backup']).exists())


if __name__ == '__main__': unittest.main()
