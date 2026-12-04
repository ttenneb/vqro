"""Pure Codex restore adapter tests: no native files, cores, or runtimes."""
import copy
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
import codex_identity_restore as adapter
import codex_plugin
from identity_restore_runtime import (NativeSavedSessionProof, RestoreContext, RuntimeRefused,
                                      RuntimeRegistry)

ID = '019b3b12-3456-789a-8bcd-0123456789ab'


def context():
    profile = {'id': 'codex-default', 'revision': 1, 'runtime': 'codex', 'family': 'codex',
               'config_dir': '/selected/codex', 'executable_argv': ('/approved/codex',),
               'native_mode': 'tui'}
    session = {'id': ID, 'file': '/sessions/exact.jsonl', 'cwd': '/work/project'}
    native = {'runtime': 'codex', 'version_stdout': 'codex-cli 0.170.0', 'platform': 'linux',
              'native_mode': 'tui', 'activation_source': 'installed'}
    proof = NativeSavedSessionProof(ID, session['file'], 'admitted-saved-file-cut')
    return RestoreContext(profile, session, native, proof)


class CodexIdentityRestore(unittest.TestCase):
    def registry(self):
        registry = RuntimeRegistry()
        adapter.register(registry)
        return registry

    def test_import_does_not_register_or_activate(self):
        with self.assertRaisesRegex(RuntimeRefused, '^runtime_unavailable$'):
            RuntimeRegistry().require('codex', 'codex')

    def test_explicit_registration_reuses_one_native_policy(self):
        hooks = self.registry().require('codex', 'codex')
        self.assertIs(hooks.native_policy, codex_plugin.native_policy)
        self.assertEqual(hooks.config_env, 'CODEX_HOME')
        self.assertIs(hooks.resume, adapter.resume)

    def test_exact_native_id_not_file_or_alias_is_the_only_target(self):
        value = context()
        before = copy.deepcopy((value.profile, value.session, value.native_tuple))
        plan = self.registry().plan(value)
        self.assertEqual(plan.argv, ('/approved/codex', 'resume', ID))
        self.assertEqual(plan.native_tuple['version_stdout'], 'codex-cli 0.170.0')
        self.assertEqual(plan.env, (('CODEX_HOME', '/selected/codex'),))
        self.assertEqual(plan.cwd, '/work/project')
        self.assertEqual(dict(plan.expected_session), value.session)
        self.assertEqual((value.profile, value.session, value.native_tuple), before)
        self.assertNotIn('VQRO_AGENT', repr(plan.env))
        self.assertNotIn('VQRO_PRINCIPAL', repr(plan.env))

    def test_supported_platforms_preserve_native_tuple_not_mode_inference(self):
        for platform in ('linux', 'macos'):
            value = context()
            value.native_tuple['platform'] = platform
            self.assertEqual(self.registry().plan(value).native_tuple['platform'], platform)

    def test_bare_source_version_is_not_native_stdout(self):
        value = context()
        value.native_tuple['version_stdout'] = '0.170.0'
        with self.assertRaises(RuntimeRefused):
            self.registry().plan(value)

    def test_future_tuple_injected_or_unknown_mode_refuses(self):
        for key, bad in (('runtime', 'pi'), ('version_stdout', 'future'), ('platform', 'windows'),
                         ('native_mode', 'rpc'), ('native_mode', 'not-reported'),
                         ('activation_source', 'injected')):
            value = context()
            value.native_tuple[key] = bad
            with self.subTest(key=key, value=bad), self.assertRaises(RuntimeRefused):
                self.registry().plan(value)

    def test_profile_mode_mismatch_refuses(self):
        value = context()
        value.profile['native_mode'] = 'rpc'
        with self.assertRaises(RuntimeRefused):
            self.registry().plan(value)

    def test_native_uuid_serialization_not_flag_name_or_last_selector(self):
        for bad in ('--last', '--all', 'latest', 'session-name', ID.upper(), ID.replace('-', ''),
                    ' ' + ID, ''):
            value = context()
            value.session['id'] = bad
            value = RestoreContext(value.profile, value.session, value.native_tuple,
                                   NativeSavedSessionProof(bad, value.session['file'], 'admitted-cut'))
            with self.subTest(value=bad), self.assertRaises(RuntimeRefused):
                self.registry().plan(value)

    def test_null_native_file_or_wrong_saved_proof_is_not_a_bundle(self):
        for bad in (None, {'launch': 'wrapper', 'bundle_sha256': 'a' * 64},
                    NativeSavedSessionProof(ID, '/other/file', 'reference'),
                    NativeSavedSessionProof(ID, '/sessions/exact.jsonl', 'reference', kind='wrapper')):
            value = context()
            value = RestoreContext(value.profile, value.session, value.native_tuple, bad)
            with self.subTest(proof=bad), self.assertRaises(RuntimeRefused):
                self.registry().plan(value)
        value = context()
        value.session['file'] = None
        with self.assertRaises(RuntimeRefused):
            self.registry().plan(value)

    def test_relative_native_paths_refuse(self):
        for target, key in (('profile', 'config_dir'), ('session', 'cwd'), ('session', 'file')):
            value = context()
            getattr(value, target)[key] = 'relative/path'
            if key == 'file':
                value = RestoreContext(value.profile, value.session, value.native_tuple,
                                       NativeSavedSessionProof(ID, value.session['file'], 'admitted-cut'))
            with self.subTest(target=target, key=key), self.assertRaises(RuntimeRefused):
                self.registry().plan(value)

    def test_policy_is_not_native_trust_or_saved_proof(self):
        result = self.registry().require('codex', 'codex').native_policy(
            {'config.toml': None, 'hooks.json': None})
        self.assertTrue(result['supported'])
        self.assertEqual(result['native_trust'], 'required')
        self.assertNotIn('qualified', result)

    def test_no_io_discovery_dispatch_or_automatic_native_effect(self):
        import socket
        import subprocess
        def denied(*args, **kwargs):
            raise AssertionError('native adapter performed IO')
        with patch('builtins.open', denied), patch('os.open', denied), \
             patch.object(pathlib.Path, 'read_bytes', denied), patch.object(socket, 'socket', denied), \
             patch.object(subprocess, 'run', denied), patch.object(subprocess, 'Popen', denied):
            plan = self.registry().plan(context())
            self.assertEqual(plan.argv[-1], ID)


if __name__ == '__main__':
    unittest.main()
