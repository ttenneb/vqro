import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import identity_restore as identity
from vqro_ext import VqroError


class Decisions(unittest.TestCase):
    def setUp(self):
        self.profile = {'v': 1, 'id': 'pi1-private', 'revision': 7, 'runtime': 'pi1', 'family': 'pi',
            'executable_argv': ['pi1'], 'config_dir': '/private/agent1', 'integration': 'identity-only',
            'enabled': True, 'installed_asset_revision': 'reviewed', 'native_mode': 'tui', 'lifecycle_qualified': True}
        self.registry = {'version': 11, 'value': {'v': 1, 'profiles': [self.profile]}}
        self.observed = {'v': 1, 'status': 'unique', 'resource': 'r1', 'record_version': 19,
            'profile_registry_version': 11, 'cursor': {'epoch': 'core-1', 'seq': 31},
            'binding': {'resource': 'r1', 'provider': 'p', 'terminal_incarnation': 'inc1', 'context_id': 'ctx1'},
            'selection': {'family': 'pi', 'profile': 'pi1-private', 'profile_revision': 7, 'native_mode': 'tui',
                'session': {'id': 'native', 'cwd': '/private/work', 'file': '/private/saved/native.jsonl'}}}
        self.calls = []
        self.ext = SimpleNamespace(info={'provides': ['ability/vqro.terminal-observation@1']}, epoch='core-1',
                                   vqro=SimpleNamespace(call=self.call), invoke=self.invoke)
        self.options = {'assets': SimpleNamespace(installed=self.installed), 'store': object(), 'require_resume': True}

    def call(self, method, args):
        self.calls.append((method, copy.deepcopy(args)))
        self.assertEqual((method, args), ('workspace.get', {'key': identity.REGISTRY}))
        return copy.deepcopy(self.registry)

    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        self.assertEqual((name, args), ('agent-integrations.observation.inspect', {'resource': 'r1'}))
        return copy.deepcopy(self.observed)

    def installed(self, profile, store, require_resume=False):
        self.assertTrue(require_resume)
        if not profile['enabled'] or not profile['lifecycle_qualified']:
            raise ValueError('disabled or unqualified')
        return {'asset': {'path': profile['config_dir'] + '/extensions/vqro-session.ts', 'size': 5, 'sha256': 'a' * 64}}

    def decide(self):
        return identity.decision(self.ext, 'r1', **self.options)

    def test_positive_preserves_pi1_and_reads_no_runtime_or_workspace_effect(self):
        cut = self.decide()
        self.assertEqual(cut['profile']['executable_argv'], ['pi1'])
        self.assertEqual((cut['registry_version'], cut['observation_version']), (11, 19))
        self.assertEqual(identity.unchanged(self.ext, cut, **self.options), cut)
        self.assertTrue(all(name in ('workspace.get', 'agent-integrations.observation.inspect') for name, _ in self.calls))

    def test_registry_race_between_selection_and_registry_read_refuses(self):
        self.registry['version'] += 1
        with self.assertRaises(VqroError): self.decide()

    def test_registry_change_between_claim_and_dispatch_prevents_native_effect(self):
        cut = self.decide()
        trace = ['claim']
        self.registry['version'] += 1
        self.observed['profile_registry_version'] += 1
        with self.assertRaises(VqroError):
            identity.unchanged(self.ext, cut, **self.options)
            trace.append('native dispatch')
        self.assertEqual(trace, ['claim'])

    def test_observation_change_between_claim_and_dispatch_prevents_native_effect(self):
        cut = self.decide()
        self.observed['record_version'] += 1
        with self.assertRaises(VqroError): identity.unchanged(self.ext, cut, **self.options)

    def test_lost_volatile_seal_with_unchanged_versions_refuses(self):
        cut = self.decide()
        self.observed.update(status='ambiguous', selection=None)
        with self.assertRaises(VqroError): identity.unchanged(self.ext, cut, **self.options)

    def test_disabled_or_liveness_unqualified_profile_refuses(self):
        for field in ('enabled', 'lifecycle_qualified'):
            with self.subTest(field=field):
                self.profile[field] = False
                with self.assertRaises(VqroError): self.decide()
                self.profile[field] = True

    def test_profile_revision_or_native_mode_mismatch_refuses(self):
        for field, value in (('profile_revision', 8), ('native_mode', 'rpc')):
            old = self.observed['selection'][field]
            self.observed['selection'][field] = value
            with self.assertRaises(VqroError): self.decide()
            self.observed['selection'][field] = old

    def test_old_core_without_positive_ability_refuses_before_inspection(self):
        self.ext.info = {'provides': []}
        with self.assertRaises(VqroError): self.decide()
        self.assertEqual(self.calls, [])

    def test_raw_unique_history_is_not_used_when_inspection_fails(self):
        def absent(*args): raise VqroError('observer unavailable', 'unavailable')
        self.ext.invoke = absent
        with self.assertRaises(VqroError): self.decide()
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
