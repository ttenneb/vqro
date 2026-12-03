"""Pure registration/prerequisite bytes only; no native loading or qualification."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import claude_plugin as plugin

PROFILE = {'runtime': 'claude', 'family': 'claude-code'}
COMMAND = {'command': "'/measured/reporter' --plugin-config '{\"v\":1}'"}


class ClaudeHooks(unittest.TestCase):
    def test_identity_only_registers_exact_root_lifecycle_events(self):
        self.assertEqual(set(plugin.build_hooks(PROFILE, {'identity_restore': True}, COMMAND)), {'SessionStart', 'SessionEnd'})

    def test_state_only_owns_start_end_correlation_and_native_phase_union(self):
        nodes = plugin.build_hooks(PROFILE, {'state': True, 'identity_restore': False}, COMMAND)
        self.assertEqual(tuple(nodes), plugin.STATE_EVENTS)
        self.assertEqual(len(nodes), 9)
        self.assertEqual(nodes['Notification']['matcher'], 'idle_prompt')
        self.assertNotIn('SubagentStart', nodes)
        self.assertNotIn('SubagentStop', nodes)
        for node in nodes.values():
            self.assertEqual(node['hooks'], [{'type': 'command', 'command': COMMAND['command'], 'timeout': 1}])

    def test_combined_lanes_do_not_duplicate_commands_or_mutate_inputs(self):
        profile, command = copy.deepcopy(PROFILE), copy.deepcopy(COMMAND)
        both = plugin.build_hooks(profile, {'state': True, 'identity_restore': True}, command)
        self.assertEqual(both, plugin.build_hooks(profile, {'state': True}, command))
        self.assertEqual(profile, PROFILE); self.assertEqual(command, COMMAND)

    def test_unsupported_features_create_no_metadata_or_inbox_wait_handler(self):
        self.assertEqual(plugin.build_hooks(PROFILE, {'inbox': True, 'accounts': True, 'testing': True}, None), {})

    def test_unknown_profile_features_or_nonboolean_requests_refuse(self):
        with self.assertRaises(ValueError): plugin.build_hooks({'runtime': 'codex'}, {'state': True}, COMMAND)
        for requests in ({'state': 1}, {'unknown': True}, None):
            with self.assertRaises(ValueError): plugin.build_hooks(PROFILE, requests, COMMAND)

    def test_command_is_opaque_bounded_and_not_rendered_or_executed(self):
        for value in ('', 'x' * (plugin.MAX_COMMAND + 1), 'bad\ncommand', '\ud800', None):
            with self.assertRaises(ValueError): plugin.build_hooks(PROFILE, {'state': True}, {'command': value})
        self.assertEqual(plugin.build_hooks(PROFILE, {'state': True}, COMMAND)['Stop']['hooks'][0]['command'], COMMAND['command'])

    def test_explicit_absence_and_unrelated_settings_are_not_native_approval(self):
        for data in (None, b'{}', b'{"env":{"KEY":"private-value"},"hooks":{}}'):
            result = plugin.native_policy({'settings.json': data})
            self.assertTrue(result['supported']); self.assertTrue(result['hooks_enabled'])
            self.assertEqual(result['native_trust'], 'not-reported')
            self.assertNotIn('private-value', json.dumps(result))

    def test_managed_or_disabled_settings_are_never_repaired(self):
        for key in ('disableAllHooks', 'allowManagedHooksOnly'):
            data = json.dumps({key: True}).encode()
            result = plugin.native_policy({'settings.json': data})
            self.assertFalse(result['supported'])
            self.assertEqual(data, json.dumps({key: True}).encode())

    def test_missing_unknown_malformed_or_oversized_snapshots_refuse_fixed_reasons(self):
        for snapshots in ({}, {'settings.json': None, 'other': None}, {'settings.json': 'not bytes'},
                          {'settings.json': b'x' * (plugin.MAX_SNAPSHOT + 1)}):
            self.assertFalse(plugin.native_policy(snapshots)['supported'])
        for data in (b'', b'[]', b'{', b'{"hooks":[]}', b'{"disableAllHooks":1}',
                     b'{"allowManagedHooksOnly":null}', b'{"hooks":{},"hooks":{}}', b'{"x":NaN}'):
            result = plugin.native_policy({'settings.json': data})
            self.assertFalse(result['supported'])
            self.assertEqual(result['reasons'], ['claude_settings_invalid'])


if __name__ == '__main__': unittest.main()
