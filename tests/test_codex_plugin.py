"""Inert Codex foundation controls; no installed config/runtime is accessed."""
import copy
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
import codex_plugin as plugin

PROFILE = {'id': 'codex-default', 'runtime': 'codex', 'family': 'codex'}
COMMAND = {'command': "'/reviewed reporter' codex --profile codex-default"}


class CodexHookBuilder(unittest.TestCase):
    def build(self, **requests):
        return plugin.build_hooks(PROFILE, requests, COMMAND)

    def test_identity_events_only(self):
        hooks = self.build(identity_restore=True)
        self.assertEqual(set(hooks), {'SessionStart', 'SessionEnd'})

    def test_state_only_has_own_start_end(self):
        hooks = self.build(identity_restore=False, state=True)
        self.assertEqual(set(hooks), {'SessionStart', 'SessionEnd', 'UserPromptSubmit',
                                      'PermissionRequest', 'Stop', 'Interrupt'})

    def test_combination_is_single_command_per_event(self):
        hooks = self.build(identity_restore=True, state=True, inbox=True)
        self.assertEqual(len(hooks), 6)
        for fragment in hooks.values():
            self.assertEqual(fragment, {'matcher': '*', 'hooks': [
                {'type': 'command', 'command': COMMAND['command'], 'timeout': 1}]})

    def test_off_and_unavailable_never_register_handlers(self):
        self.assertEqual(self.build(), {})
        self.assertEqual(self.build(identity_restore=False, state=False, inbox=True,
                                    testing=True, accounts=True, shared_tasks=True), {})

    def test_requests_are_strict_bools_and_known_ids(self):
        for requests in ({'state': 1}, {'identity_restore': 'true'}, {'future': True}, [], None):
            with self.subTest(requests=requests), self.assertRaisesRegex(ValueError, '^codex_requests_invalid$'):
                plugin.build_hooks(PROFILE, requests, COMMAND)

    def test_wrong_runtime_refuses(self):
        for profile in ({'runtime': 'pi', 'family': 'pi'}, {}, None):
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, '^codex_profile_required$'):
                plugin.build_hooks(profile, {'state': True}, COMMAND)

    def test_command_is_caller_finalized_and_bounded(self):
        for command in ('', 'secret\ncommand', 'nul\x00command', 'x' * 8193, '\ud800', 3):
            with self.subTest(command=repr(command)), self.assertRaisesRegex(ValueError, '^codex_command_invalid$'):
                plugin.build_hooks(PROFILE, {'state': True}, {'command': command})

    def test_does_not_mutate_or_share_results(self):
        values = [copy.deepcopy(PROFILE), {'state': True}, copy.deepcopy(COMMAND)]
        before = copy.deepcopy(values)
        one = plugin.build_hooks(*values)
        one['SessionStart']['hooks'][0]['command'] = 'changed'
        self.assertEqual(values, before)
        self.assertEqual(self.build(state=True)['SessionStart']['hooks'][0]['command'], COMMAND['command'])


class CodexNativePolicy(unittest.TestCase):
    def policy(self, toml=None, hooks=None):
        return plugin.native_policy({'config.toml': toml, 'hooks.json': hooks})

    def refusal(self, result, reason):
        self.assertFalse(result['supported'])
        self.assertIn(reason, result['reasons'])
        self.assertEqual(result['native_trust'], 'required')

    def test_absent_and_explicit_true_require_native_trust(self):
        for toml in (None, b'', b'[features]\nhooks=true\n'):
            result = self.policy(toml)
            self.assertEqual(result, {'supported': True, 'hooks_enabled': True,
                                     'native_trust': 'required', 'reasons': []})
            self.assertNotIn('writes', result)
            self.assertNotIn('trusted', result)

    def test_false_is_manual_never_a_write(self):
        result = self.policy(b'[features]\nhooks=false\n')
        self.refusal(result, 'codex_hooks_manual_enable_required')
        self.assertFalse(result['hooks_enabled'])
        self.assertNotIn('writes', result)

    def test_managed_only_and_disabled_are_not_overridden(self):
        for toml, hooks in ((b'allow_managed_hooks_only=true', None),
                            (None, b'{"allowManagedHooksOnly":true}')):
            self.refusal(self.policy(toml, hooks), 'codex_hooks_managed_only')
        self.refusal(self.policy(None, b'{"disableAllHooks":true}'), 'codex_hooks_disabled')

    def test_bad_toml_shape_or_type_refuses_without_echo(self):
        for toml in (b'[features', b'features=1', b'[features]\nhooks="secret-value"',
                     b'allow_managed_hooks_only="secret-value"', b'\xff'):
            result = self.policy(toml)
            self.refusal(result, 'codex_config_invalid')
            self.assertNotIn('secret', repr(result))

    def test_bad_hooks_shape_duplicate_nonfinite_and_policy_refuse(self):
        for hooks in (b'[]', b'{', b'{"hooks":[]}', b'{"hooks":null}',
                      b'{"disableAllHooks":1}', b'{"allowManagedHooksOnly":"secret"}',
                      b'{"hooks":{},"hooks":{}}', b'{"unused":NaN}', b'{"unused":1e309}',
                      b'{"unused":"\\ud800"}', b'\xff'):
            self.refusal(self.policy(None, hooks), 'codex_hooks_invalid')

    def test_unrelated_user_hooks_are_opaque_and_preserved(self):
        hooks = b'{"hooks":{"SessionStart":[{"matcher":"*","hooks":[{"type":"command","command":"user-private"}]}]}}'
        result = self.policy(b'[features]\nother=true\n', hooks)
        self.assertTrue(result['supported'])
        self.assertNotIn('user-private', repr(result))

    def test_snapshot_presence_types_bounds_and_names(self):
        for value in ({}, {'config.toml': None}, {'config.toml': '', 'hooks.json': None},
                      {'config.toml': None, 'hooks.json': None, 'auth.json': b'private'}, None):
            self.refusal(plugin.native_policy(value), 'codex_snapshots_invalid')
        self.refusal(self.policy(b'x' * (1024 * 1024 + 1)), 'codex_snapshot_oversize')
        self.refusal(self.policy(None, b'x' * (1024 * 1024 + 1)), 'codex_snapshot_oversize')

    def test_deep_json_fails_closed(self):
        self.refusal(self.policy(None, b'{"unused":' + b'[' * 1100 + b'0' + b']' * 1100 + b'}'),
                     'codex_hooks_invalid')

    def test_inputs_unchanged_no_io_or_process_or_network(self):
        import socket
        import subprocess
        snapshots = {'config.toml': b'[features]\nhooks=true', 'hooks.json': b'{"hooks":{}}'}
        before = copy.deepcopy(snapshots)
        def denied(*args, **kwargs):
            raise AssertionError('pure adapter attempted IO')
        with patch('builtins.open', denied), patch('os.open', denied), \
             patch.object(pathlib.Path, 'read_bytes', denied), patch.object(socket, 'socket', denied), \
             patch.object(subprocess, 'run', denied), patch.object(subprocess, 'Popen', denied):
            self.assertTrue(plugin.native_policy(snapshots)['supported'])
            self.assertTrue(plugin.build_hooks(PROFILE, {'state': True}, COMMAND))
        self.assertEqual(snapshots, before)


if __name__ == '__main__':
    unittest.main()
