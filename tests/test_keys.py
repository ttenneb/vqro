"""Keymap state/command controls with a fake public core; no terminal or input effects."""
import copy
import importlib
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import vqro_ext as sdk
from agent_fixture import FakeCore


class KeysTests(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore('keys')
        self.ext.run = Mock()
        sys.modules.pop('keys', None)
        caller_path = sys.path[:]
        try:
            with patch.object(sdk, 'Extension', return_value=self.ext):
                self.mod = importlib.import_module('keys')
        finally:
            sys.path[:] = caller_path
        source = EXT / 'keys/main.py' if (EXT / 'keys/main.py').is_file() else EXT / 'keys.py'
        self.assertEqual(Path(self.mod.__file__).resolve(), source.resolve())
        self.ext.run.assert_called_once()

    def apply(self, name):
        return self.ext.handlers['keys.profile']({'value': name})

    def bindings(self):
        return {k: e['value'] for k, e in self.ext.entries.items() if k.startswith(self.mod.PREFIX)}

    def test_problems_prefix_binding_ships_for_every_profile_without_taking_enter(self):
        # This suite also runs from installed/moved closures without repository fixtures.
        expected = {'key': 'B', 'command': 'client.panel', 'args': {'action': 'status'},
                    'label': 'Problems', 'scope': 'prefix', 'when': {'kind': 'panel'},
                    'owner': 'keys', 'priority': 10}
        self.assertEqual(self.ext.value('binding/keys.problems'), expected)
        for name in self.mod.PROFILES:
            self.apply(name)
            self.assertEqual(self.ext.value('binding/keys.problems'), expected)
            self.assertFalse(any(v.get('key') == 'Enter' for v in self.bindings().values()))
            self.assertNotEqual(expected['key'], '!', 'built-in recovery remains untouched')
            self.assertEqual(self.mod.binding_ops(name), [], 'common binding stays idempotent')

    def test_startup_defaults_publish_problems_without_changing_prefix_or_profile(self):
        self.assertEqual(self.mod.current(), 'vqro')
        self.assertEqual(len(self.ext.transactions), 1)
        self.assertEqual([op['key'] for op in self.ext.transactions[0]], ['binding/keys.problems'])
        self.assertIsNone(self.ext.value(self.mod.STATE))
        self.assertIsNone(self.ext.value(self.mod.TUI))
        self.assertEqual(self.ext.live['keys']['profile'], 'vqro')
        self.assertEqual([p['value'] for p in self.ext.live['keys']['profiles']], ['vqro', 'tmux', 'screen'])
        self.assertEqual(set(self.ext.handlers), {'keys.profile'})
        self.assertEqual(self.ext.calls, [])

    def test_unknown_saved_profile_falls_back_without_setting_prefix(self):
        self.ext.entries[self.mod.STATE] = {'value': {'profile': 'future'}, 'version': 3}
        self.mod.sync()
        self.assertEqual(self.mod.current(), 'vqro')
        self.assertEqual(self.ext.version(self.mod.STATE), 3)
        self.assertIsNone(self.ext.value(self.mod.TUI))

    def test_tab_digits_translate_zero_based_labels_to_client_one_based_targets(self):
        digits = self.mod.tab_digits()
        self.assertEqual(len(digits), 10)
        for digit in range(10):
            row = digits['tab-' + str(digit)]
            self.assertEqual((row['key'], row['command'], row['args'], row['hidden']),
                             (str(digit), 'client.tab', {'to': digit + 1}, True))

    def test_profile_switch_is_one_cas_transaction_and_preserves_other_tui_settings(self):
        self.ext.entries[self.mod.TUI] = {'version': 8, 'value': {'mouse': False, 'key_labels': 'symbols'}}
        self.ext.entries[self.mod.STATE] = {'version': 4, 'value': {'profile': 'vqro'}}
        before = len(self.ext.transactions)
        self.apply('tmux')
        self.assertEqual(len(self.ext.transactions), before + 1)
        ops = {op['key']: op for op in self.ext.transactions[-1]}
        self.assertEqual((ops[self.mod.TUI]['expect'], ops[self.mod.STATE]['expect']), (8, 4))
        self.assertEqual(self.ext.value(self.mod.TUI), {'mouse': False, 'key_labels': 'symbols', 'prefix': 'C-b'})
        self.assertEqual(self.ext.value(self.mod.STATE), {'profile': 'tmux'})
        self.assertEqual(self.ext.live['keys']['profile'], 'tmux')
        self.assertEqual(self.ext.notices[-1][1], 'ok')

    def test_bindings_override_by_priority_without_replacing_other_extensions(self):
        unrelated = {'key': 'x', 'command': 'panes.close', 'owner': 'panes'}
        self.ext.entries['binding/panes.close'] = {'version': 1, 'value': copy.deepcopy(unrelated)}
        self.apply('tmux')
        self.assertEqual(self.ext.value('binding/panes.close'), unrelated)
        self.assertEqual(set(self.bindings()), {self.mod.PREFIX + k for k in self.mod.PROFILES['tmux']['keys']})
        self.assertTrue(all(v['priority'] == 10 and v['owner'] == 'keys' for v in self.bindings().values()))

    def test_switch_removes_only_old_profile_bindings_and_default_clears_them(self):
        self.apply('tmux')
        self.assertIn('binding/keys.break', self.bindings())
        self.apply('screen')
        self.assertNotIn('binding/keys.break', self.bindings())
        self.assertEqual(set(self.bindings()), {self.mod.PREFIX + k for k in self.mod.PROFILES['screen']['keys']})
        self.assertEqual(self.ext.value(self.mod.TUI)['prefix'], 'C-a')
        self.apply('vqro')
        self.assertEqual(set(self.bindings()), {'binding/keys.problems'})
        self.assertEqual(self.ext.value(self.mod.TUI)['prefix'], 'C-g')

    def test_binding_ops_are_idempotent_and_do_not_mutate_profile_data(self):
        original = copy.deepcopy(self.mod.PROFILES)
        self.apply('tmux')
        self.assertEqual(self.mod.binding_ops('tmux'), [])
        self.assertEqual(self.mod.PROFILES, original)
        changed = self.ext.entries['binding/keys.new-tab']['value']
        changed['command'] = 'foreign.edited'
        ops = self.mod.binding_ops('tmux')
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0]['key'], 'binding/keys.new-tab')
        self.assertEqual(ops[0]['value']['command'], 'tabs.open')

    def test_unknown_profile_refuses_without_state_publication_or_notice(self):
        before = copy.deepcopy((self.ext.entries, self.ext.live, self.ext.notices, self.ext.transactions))
        for args in ({}, {'value': 'unknown'}, {'text': '../profile'}):
            with self.subTest(args=args), self.assertRaises(sdk.VqroError) as caught:
                self.ext.handlers['keys.profile'](args)
            self.assertEqual(caught.exception.kind, 'invalid')
        self.assertEqual((self.ext.entries, self.ext.live, self.ext.notices, self.ext.transactions), before)

    def test_text_alias_applies_profile(self):
        self.ext.handlers['keys.profile']({'text': 'screen'})
        self.assertEqual(self.mod.current(), 'screen')

    def test_unconfirmed_apply_is_not_reported_as_success(self):
        before = copy.deepcopy((self.ext.entries, self.ext.live, self.ext.notices))
        with patch.object(self.ext, 'apply', side_effect=sdk.VqroError('unconfirmed', 'durability_unconfirmed')):
            with self.assertRaises(sdk.VqroError):
                self.apply('tmux')
        self.assertEqual((self.ext.entries, self.ext.live, self.ext.notices), before)

    def test_retry_recomputes_cas_and_preserves_fresh_user_settings(self):
        def retry(fn):
            # The first authoritative apply sees a concurrent edit; the SDK retries.
            with patch.object(self.ext, 'apply', side_effect=sdk.VqroError('changed', 'conflict')):
                with self.assertRaises(sdk.VqroError):
                    fn()
            self.ext.entries[self.mod.TUI] = {'version': 9, 'value': {'mouse': False, 'prefix': 'C-x'}}
            return fn()
        self.ext.retrying = retry
        self.apply('screen')
        tui_op = next(op for op in self.ext.transactions[-1] if op['key'] == self.mod.TUI)
        self.assertEqual(tui_op['expect'], 9)
        self.assertEqual(tui_op['value'], {'mouse': False, 'prefix': 'C-a'})

    def test_sync_is_idempotent_and_does_not_reset_manual_prefix(self):
        self.apply('tmux')
        self.ext.entries[self.mod.TUI]['value']['prefix'] = 'C-x'
        count = len(self.ext.transactions)
        self.mod.sync()
        self.assertEqual(len(self.ext.transactions), count)
        self.assertEqual(self.ext.value(self.mod.TUI)['prefix'], 'C-x')

    def test_missed_and_state_events_resync_but_unrelated_events_do_nothing(self):
        with patch.object(self.mod, 'sync') as sync, patch.object(self.mod, 'publish') as publish:
            self.ext.listener('entries', {'changes': [{'key': 'doc/unrelated'}]})
            self.ext.listener('resource', {})
            sync.assert_not_called()
            publish.assert_not_called()
            self.ext.listener('missed', {})
            self.ext.listener('entries', {'changes': [{'key': self.mod.STATE}]})
        self.assertEqual(sync.call_count, 2)

    def test_label_preference_event_only_republishes_never_rewrites_bindings(self):
        self.apply('tmux')
        before = copy.deepcopy((self.ext.entries, self.ext.transactions))
        with patch.object(self.mod, 'sync') as sync, patch.object(self.mod, 'publish', wraps=self.mod.publish) as publish:
            self.ext.listener('entries', {'changes': [{'key': self.mod.TUI}]})
        sync.assert_not_called()
        publish.assert_called_once()
        self.assertEqual((self.ext.entries, self.ext.transactions), before)

    def test_profiles_retain_recovery_command_access_and_no_input_effects(self):
        for name in ('tmux', 'screen'):
            keys = self.mod.PROFILES[name]['keys'].values()
            self.assertTrue(any(b['command'] == 'client.palette' for b in keys))
            self.assertTrue(any(b['command'] == 'client.prefix' for b in keys))
            self.assertFalse(any(b['command'] in ('resource.input', 'resource.kill') for b in keys))


if __name__ == '__main__':
    unittest.main()
