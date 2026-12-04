"""Pure literal plans only; DTO references are not saved-file/native qualification."""
from dataclasses import replace
import unittest
from identity_restore import runtime_registry
from identity_restore_runtime import RestoreContext, NativeSavedSessionProof, RuntimeRefused
from identity_restore_builtin import pi_policy


class BuiltinPlans(unittest.TestCase):
    def context(self, runtime, version):
        family = {'pi': 'pi', 'pi1': 'pi', 'claude': 'claude-code', 'codex': 'codex'}[runtime]
        native_id = '12345678-1234-1234-1234-123456789abc'
        return RestoreContext({'id': 'p', 'revision': 1, 'runtime': runtime, 'family': family,
            'config_dir': '/approved/config', 'executable_argv': ['approved', '/approved/native'], 'native_mode': 'tui'},
            {'id': native_id, 'file': '/saved/exact.jsonl', 'cwd': '/approved/work'},
            {'runtime': runtime, 'version_stdout': version, 'platform': 'linux', 'native_mode': 'tui', 'activation_source': 'installed'},
            NativeSavedSessionProof(native_id, '/saved/exact.jsonl', 'reference-is-not-proof'))

    def test_four_explicit_templates_preserve_prefix_exact_target_and_config_root(self):
        registry = runtime_registry()
        for runtime, version, option, env in (
                ('pi', '0.87.0', '--session', 'PI_CODING_AGENT_DIR'),
                ('pi1', '1.5.2', '--session', 'PI_CODING_AGENT_DIR'),
                ('claude', '2.1.329 (Claude Code)', '--resume', 'CLAUDE_CONFIG_DIR'),
                ('codex', 'codex-cli 0.170.0', 'resume', 'CODEX_HOME')):
            context = self.context(runtime, version)
            target = context.session['file'] if runtime in ('pi', 'pi1') else context.session['id']
            result = registry.plan(context)
            self.assertEqual(result.argv, ('approved', '/approved/native', option, target))
            self.assertEqual(result.env, ((env, '/approved/config'),))
            self.assertEqual(result.cwd, '/approved/work')

    def test_exact_recorded_claude_raw_stdout_is_supported_without_version_parsing(self):
        registry = runtime_registry()
        context = self.context('claude', '2.1.329 (Claude Code)')
        self.assertEqual(registry.plan(context).argv[-2:], ('--resume', context.session['id']))
        for version in ('2.1.329', '2.1.329 (Claude Code) extra', '2.1.329\n', 'claude 2.1.329'):
            with self.assertRaises(RuntimeRefused): registry.plan(replace(context, native_tuple=dict(context.native_tuple, version_stdout=version)))

    def test_unqualified_tuple_and_null_file_have_no_fallback(self):
        registry = runtime_registry()
        for runtime, version in (('pi', '0.87.0'), ('pi1', '1.5.2'), ('claude', '2.1.329 (Claude Code)')):
            context = self.context(runtime, version)
            for change in ({'version_stdout': 'unknown'}, {'platform': 'windows'}, {'native_mode': 'not-reported'}, {'activation_source': 'injected'}):
                with self.assertRaises(RuntimeRefused): registry.plan(replace(context, native_tuple=dict(context.native_tuple, **change)))
            with self.assertRaises(RuntimeRefused): registry.plan(replace(context, session=dict(context.session, file=None)))

    def test_claude_latest_names_options_or_noncannonical_uuid_never_replace_exact_id(self):
        registry = runtime_registry(); context = self.context('claude', '2.1.329 (Claude Code)')
        for target in ('latest', '--continue', 'friendly name', context.session['id'].upper()):
            altered = replace(context, session=dict(context.session, id=target),
                              saved_proof=NativeSavedSessionProof(target, context.session['file'], 'not-authority'))
            with self.assertRaises(RuntimeRefused): registry.plan(altered)

    def test_pi_policy_is_presence_refusal_not_native_loading_or_authority(self):
        named = {'extensions/' + name: None for name in ('package.json', 'index.ts', 'index.js', '.gitignore', '.ignore', '.fdignore')}
        named.update({'extensions/vqro/package.json': None, 'settings.json': None})
        self.assertTrue(pi_policy(named)['supported'])
        self.assertEqual(pi_policy(named)['native_trust'], 'not-reported')
        for changed in (dict(named, **{'settings.json': b'{"extensions":["foreign"]}'}),
                        dict(named, **{'extensions/vqro/package.json': b'{}'}), {}):
            self.assertFalse(pi_policy(changed)['supported'])


if __name__ == '__main__': unittest.main()
