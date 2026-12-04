"""Pure registration tests: no runtime, native file, workspace client or effect."""
import copy
from dataclasses import replace
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from identity_restore_runtime import (RuntimeRegistry, RuntimeHooks, RuntimeRefused, RestoreContext,
                                     NativeSavedSessionProof, ResumeTemplate)


class Registry(unittest.TestCase):
    def setUp(self):
        self.registry = RuntimeRegistry()
        self.profile = {'id': 'codex-one', 'revision': 2, 'runtime': 'codex', 'family': 'codex',
                        'config_dir': '/owned/config', 'executable_argv': ['approved', 'native-cli'],
                        'native_mode': 'not-reported', 'credential': 'must-not-leak'}
        self.session = {'id': 'native-id', 'file': '/saved/exact.jsonl', 'cwd': '/workspace'}
        self.native = {'runtime': 'codex', 'version_stdout': 'codex-cli 0.170.0', 'platform': 'linux',
                       'native_mode': 'not-reported', 'activation_source': 'installed'}
        self.proof = NativeSavedSessionProof('native-id', self.session['file'], 'common-retained-proof')
        self.context = RestoreContext(self.profile, self.session, self.native, self.proof)
        self.hooks = RuntimeHooks('codex', 'codex', 'CODEX_HOME',
                                  lambda context: ResumeTemplate(('resume',), 'id'), lambda snapshots: {'supported': False})

    def test_explicit_registration_preserves_prefix_exact_target_env_cwd(self):
        self.registry.register(self.hooks)
        result = self.registry.plan(self.context)
        self.assertEqual(result.argv, ('approved', 'native-cli', 'resume', 'native-id'))
        self.assertEqual(result.env, (('CODEX_HOME', '/owned/config'),))
        self.assertEqual(result.cwd, '/workspace')
        self.assertEqual(dict(result.expected_session), self.session)
        self.assertEqual(dict(result.native_tuple), self.native)
        self.assertFalse(any(key.startswith('VQRO_') for key, _ in result.env))

    def test_unknown_or_wrong_family_never_selects_legacy(self):
        for runtime, family in (('codex', 'codex'), ('other', 'codex'), ('pi', 'codex')):
            with self.subTest(runtime=runtime):
                with self.assertRaisesRegex(RuntimeRefused, '^runtime_unavailable$'):
                    self.registry.require(runtime, family)
        self.registry.register(self.hooks)
        with self.assertRaisesRegex(RuntimeRefused, '^runtime_unavailable$'):
            self.registry.require('codex', 'pi')

    def test_registration_rejects_duplicate_unknown_mismatch_and_authority_env(self):
        self.registry.register(self.hooks)
        with self.assertRaisesRegex(RuntimeRefused, '^runtime_registration_conflict$'):
            self.registry.register(self.hooks)
        for hooks in (replace(self.hooks, runtime='unknown'), replace(self.hooks, runtime='unknown', family=None),
                      replace(self.hooks, runtime=[]), replace(self.hooks, family='pi'),
                      replace(self.hooks, config_env='VQRO_PRINCIPAL'), replace(self.hooks, config_env='HERDR_ENV'),
                      replace(self.hooks, config_env='HOME'), replace(self.hooks, resume=None)):
            with self.subTest(hooks=hooks):
                with self.assertRaisesRegex(RuntimeRefused, '^runtime_registration_invalid$'):
                    RuntimeRegistry().register(hooks)

    def test_null_file_no_saved_proof_and_new_bundle_tag_cannot_authorize_template(self):
        calls = []
        self.registry.register(replace(self.hooks, resume=lambda context: calls.append(context)))
        for proof in (None, {'launch': 'new', 'bundle_sha256': 'a' * 64},
                      replace(self.proof, kind='wrapper-bundle'), replace(self.proof, session_id='other'),
                      replace(self.proof, file='/other'), replace(self.proof, reference='')):
            with self.subTest(proof=proof):
                with self.assertRaisesRegex(RuntimeRefused, '^native_saved_proof_unavailable$'):
                    self.registry.plan(replace(self.context, saved_proof=proof))
        with self.assertRaises(RuntimeRefused):
            self.registry.plan(replace(self.context, session=dict(self.session, file=None)))
        self.assertEqual(calls, [])

    def test_adapter_context_is_primitive_immutable_and_has_no_credentials(self):
        captured = []
        def resume(context):
            captured.append(context)
            self.assertNotIn('credential', context.profile)
            self.assertEqual(context.profile['executable_argv'], ('approved', 'native-cli'))
            with self.assertRaises(TypeError):
                context.session['id'] = 'changed'
            return ResumeTemplate(('resume',), 'id')
        self.registry.register(replace(self.hooks, resume=resume))
        self.registry.plan(self.context)
        self.profile['config_dir'] = '/changed-after'
        self.session['id'] = 'changed-after'
        self.assertEqual(captured[0].profile['config_dir'], '/owned/config')
        self.assertEqual(captured[0].session['id'], 'native-id')

    def test_native_errors_and_malformed_templates_are_fixed_no_echo(self):
        def fail(context):
            raise ValueError('secret native input')
        registry = RuntimeRegistry()
        registry.register(replace(self.hooks, resume=fail))
        with self.assertRaisesRegex(RuntimeRefused, '^native_template_refused$'):
            registry.plan(self.context)
        for template in (None, ResumeTemplate((), 'id'), ResumeTemplate(('resume',), 'latest'),
                         ResumeTemplate(('secret\ninput',), 'id'), ResumeTemplate(['resume'], 'id')):
            registry = RuntimeRegistry()
            registry.register(replace(self.hooks, resume=lambda context, value=template: value))
            with self.assertRaisesRegex(RuntimeRefused, '^native_template_invalid$'):
                registry.plan(self.context)

    def test_malformed_context_is_rejected_before_adapter(self):
        calls = []
        self.registry.register(replace(self.hooks, resume=lambda context: calls.append(context)))
        bad = copy.deepcopy(self.profile)
        bad['executable_argv'] = []
        for context in (None, replace(self.context, profile=bad),
                        replace(self.context, native_tuple=dict(self.native, runtime='pi')),
                        replace(self.context, session=dict(self.session, id='x' * 1025)),
                        replace(self.context, session=dict(self.session, cwd='\x85'))):
            with self.subTest(context=context):
                with self.assertRaisesRegex(RuntimeRefused, '^runtime_context_invalid$'):
                    self.registry.plan(context)
        self.assertEqual(calls, [])

    def test_restore_setup_explicitly_registers_same_codex_policy_no_legacy_default(self):
        from identity_restore import runtime_registry
        from codex_plugin import native_policy
        registry = runtime_registry()
        self.assertIs(registry.require('codex', 'codex').native_policy, native_policy)
        with self.assertRaisesRegex(RuntimeRefused, '^runtime_unavailable$'):
            registry.require('unknown', 'codex')
        with self.assertRaisesRegex(RuntimeRefused, '^runtime_unavailable$'):
            RuntimeRegistry().require('codex', 'codex')

    def test_file_target_uses_exact_recorded_file_without_extra_effects(self):
        self.registry.register(RuntimeHooks('pi', 'pi', 'PI_CODING_AGENT_DIR',
                                          lambda context: ResumeTemplate(('--session',), 'file'),
                                          lambda snapshots: {'supported': False}))
        context = replace(self.context, profile=dict(self.profile, runtime='pi', family='pi', native_mode='tui'),
                          native_tuple=dict(self.native, runtime='pi', version_stdout='0.87.0', native_mode='tui'))
        self.assertEqual(self.registry.plan(context).argv[-2:], ('--session', '/saved/exact.jsonl'))


if __name__ == '__main__':
    unittest.main()
