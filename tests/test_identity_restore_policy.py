"""Identity-only restore policy through existing pane/claim mechanisms; no native process."""
import copy
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_restore
import identity_restore
import tier1
from agent_restore import PREFIX
import test_tier1_restore as fixtures
from vqro_ext import VqroError


class Policy(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.TerminalRestore()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ext, self.policy = self.fixture.ext, self.fixture.policy
        self.profile = {'v': 1, 'id': 'pi1-profile', 'revision': 3, 'runtime': 'pi1', 'family': 'pi',
            'integration': 'identity-only', 'enabled': True, 'native_mode': 'tui', 'lifecycle_qualified': True,
            'config_dir': '/private/agent1', 'executable_argv': ['pi1'], 'installed_asset_revision': 'synthetic-reviewed'}
        self.session = {'id': 'native', 'cwd': '/work', 'file': '/private/session.jsonl'}
        self.cut = {'v': 1, 'resource': 'old', 'registry_version': 4, 'observation_version': 8,
                    'binding': {'resource': 'old'}, 'selection': {'family': 'pi', 'profile': 'pi1-profile',
                    'profile_revision': 3, 'native_mode': 'tui', 'session': self.session}, 'profile': self.profile}
        row = self.ext.entries[PREFIX + 'pane']
        row['value'] = identity_restore.launch_record(self.ext.resources['old'], self.cut)
        self.ext.entries['doc/agents/terminals/old']['value'].pop('pull')
        self.fixture.stopped()
        self.effects = []
        self.outcome = 'resumed'
        original = self.ext.invoke
        def invoke(name, args):
            self.effects.append((name, copy.deepcopy(args)))
            if name == 'tier1.restore':
                self.assertEqual(self.fixture.attempts.get('pane')['state'], 'claimed')
                self.assertIn('identity', args)
                if self.outcome == 'timeout': raise VqroError('uncertain dispatch', 'timeout')
                if self.outcome == 'pre-refused': raise VqroError('profile changed after claim', 'restore_pre_spawn_refused')
                self.ext.resources['new'] = {'id': 'new', 'kind': 'terminal', 'state': 'live', 'available': True}
                return {'resource': 'new', 'principal': None, 'outcome': self.outcome}
            return original(name, args)
        self.ext.invoke = invoke
        self.patched = patch.object(identity_restore, 'decision', return_value=copy.deepcopy(self.cut))
        self.patched.start(); self.addCleanup(self.patched.stop)

    def restore(self):
        row = self.ext.entries[PREFIX + 'pane']
        record = copy.deepcopy(row['value'])
        binding = self.policy.binding_snapshot('pane', record)
        self.policy.restore_terminal('pane', record, row['version'], binding, {'epoch': self.ext.epoch},
                                     set(), self.policy.terminal_inventory())

    def test_success_reuses_original_pane_without_pull_grants_pause_or_unpause(self):
        self.restore()
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        record = self.ext.value(PREFIX + 'pane')
        self.assertEqual(record['argv'], ['pi1'])
        self.assertIsNone(record['principal'])
        self.assertNotIn('pause_reason', record)
        self.assertFalse(any(name.startswith('coord.') for name, _ in self.effects))
        self.assertEqual(self.fixture.attempts.get('pane')['state'], 'resumed')
        self.assertNotIn('pull', str(record))

    def test_unknown_dispatch_never_native_or_shell_replays(self):
        self.outcome = 'timeout'
        with self.assertRaises(VqroError): self.restore()
        self.restore()
        self.assertEqual(sum(name == 'tier1.restore' for name, _ in self.effects), 1)
        self.assertEqual(self.fixture.shells, [])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')

    def test_postclaim_pre_dispatch_change_releases_to_owned_plain_shell(self):
        self.outcome = 'pre-refused'
        self.restore()
        self.assertEqual(len(self.fixture.shells), 1)
        self.assertNotIn('argv', self.fixture.shells[0])
        self.assertTrue(self.fixture.shells[0]['observation'])
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))

    def actual_launcher(self):
        root = tempfile.TemporaryDirectory(prefix='vq-identity-source-')
        self.addCleanup(root.cleanup)
        self.ext.info = {'state_dir': root.name, 'provides': ['ability/vqro.terminal-observation@1']}
        self.ext.files_shared_posix = lambda rid: 'yes'
        self.fixture.inventory_providers['fake']['generation'] = 1
        self.ext.resources['old'].update(provider_generation=1, machine={'os_family': 'posix'},
            files_shared={'state': 'yes', 'root': root.name, 'epoch': self.ext.epoch, 'connection': 'private-proof'})
        self.ext.value = lambda key, default=None: copy.deepcopy(self.ext.entries.get(key, {}).get('value', default))
        self.cut['asset'] = {'path': '/private/agent1/extensions/vqro-session.ts', 'sha256': 'a' * 64, 'size': 5}
        self.patched.stop()
        self.patched = patch.object(identity_restore, 'decision', return_value=copy.deepcopy(self.cut))
        self.patched.start()
        self.addCleanup(self.patched.stop)
        launcher = tier1.Tier1.__new__(tier1.Tier1)
        launcher.ext, launcher.restore_lock, launcher.restore_attempted = self.ext, threading.Lock(), set()
        launcher.confirm_identity = lambda *args: {'outcome': 'unknown'}
        previous = self.ext.invoke
        def invoke(name, args):
            if name == 'tier1.restore':
                self.assertEqual(self.fixture.attempts.get('pane')['state'], 'claimed')
                return launcher.restore(args)
            if name == 'agent-integrations.observation.inspect': return {'status': 'unknown', 'selection': None}
            return previous(name, args)
        self.ext.invoke = invoke
        return launcher

    def test_actual_launcher_registry_change_after_claim_is_zero_native_dispatch(self):
        self.actual_launcher()
        changed = copy.deepcopy(self.cut); changed['registry_version'] += 1
        with patch.object(identity_restore, 'decision', side_effect=[copy.deepcopy(self.cut), changed]):
            self.restore()
        self.assertEqual(len(self.fixture.shells), 1)
        self.assertNotIn('argv', self.fixture.shells[0])
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))

    def test_actual_launcher_observation_change_after_claim_is_zero_native_dispatch(self):
        self.actual_launcher()
        changed = copy.deepcopy(self.cut); changed['observation_version'] += 1
        with patch.object(identity_restore, 'decision', side_effect=[copy.deepcopy(self.cut), changed]):
            self.restore()
        self.assertEqual(len(self.fixture.shells), 1)
        self.assertNotIn('argv', self.fixture.shells[0])

    def test_actual_launcher_stages_only_wrapper_and_transport_then_unknown_no_retry(self):
        self.actual_launcher()
        with patch.object(identity_restore, 'decision', return_value=copy.deepcopy(self.cut)):
            self.restore()
            self.restore()
        self.assertEqual(len(self.fixture.shells), 1)
        params = self.fixture.shells[0]
        self.assertTrue(params['observation'])
        self.assertEqual(params['argv'][-3:], ['pi1', '--session', '/private/session.jsonl'])
        self.assertNotIn('-e', params['argv'])
        for key in ('VQRO_AGENT', 'VQRO_PRINCIPAL', 'VQRO_EXTENSION_TOKEN'):
            self.assertNotIn(key, params['env'])
        import json
        manifest = json.loads(Path(params['env']['VQRO_TIER1_MANIFEST']).read_text())
        self.assertEqual({row['path'] for row in manifest['files']}, {'tier1_run.py', 'vqro_transport.py'})
        restored = self.ext.value('view/pane')['resource']
        declaration = self.ext.value('doc/agents/terminals/' + restored)
        self.assertNotIn('pull', declaration)
        self.assertEqual(declaration['integration'], 'identity-only')
        self.assertEqual(self.fixture.attempts.get('pane')['state'], 'unknown')
        self.assertFalse(any(name.startswith('coord.') for name, _ in self.effects))

    def test_actual_dispatch_refusal_collision_never_authorizes_shell_replay(self):
        self.actual_launcher()
        previous = self.ext.call
        def call(method, args):
            result = previous(method, args)
            if method == 'resource.spawn' and args.get('argv'):
                raise VqroError('provider replied after dispatch', 'restore_pre_spawn_refused')
            return result
        self.ext.call = call
        with patch.object(identity_restore, 'decision', return_value=copy.deepcopy(self.cut)):
            with self.assertRaises(VqroError) as error: self.restore()
            self.assertEqual(error.exception.kind, 'indeterminate')
            self.restore()
        self.assertEqual(len(self.fixture.shells), 1)
        self.assertIn('argv', self.fixture.shells[0])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')

    def test_positive_finished_wrapper_can_release_to_plain_shell(self):
        launcher = self.actual_launcher()
        def finished(rid, *args):
            self.ext.resources[rid]['state'] = 'finished'
            return {'outcome': 'failed'}
        launcher.confirm_identity = finished
        with patch.object(identity_restore, 'decision', return_value=copy.deepcopy(self.cut)):
            self.restore()
        self.assertEqual(len(self.fixture.shells), 2)
        self.assertIn('argv', self.fixture.shells[0])
        self.assertNotIn('argv', self.fixture.shells[1])
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))

    def test_legacy_argument_shape_cannot_opt_identity_or_unknown_record_into_full_plugin(self):
        launcher = self.actual_launcher()
        calls = []
        def full_spawn(*args, **kwargs):
            calls.append((args, kwargs))
            return {'resource': 'full-spy', 'principal': 'not-allowed', 'problems': []}
        launcher.spawn = full_spawn
        launcher.confirm_restore = lambda *args, **kwargs: {'outcome': 'unknown'}
        for integration in ('identity-only', 'unknown', None):
            with self.subTest(integration=integration):
                record = copy.deepcopy(self.ext.entries[PREFIX + 'pane']['value'])
                record['integration'] = integration
                self.ext.entries[PREFIX + 'pane']['value'] = copy.deepcopy(record)
                with self.assertRaises(VqroError) as error:
                    launcher.restore({'view': 'pane', 'record': record})
                self.assertEqual(error.exception.kind, 'restore_pre_spawn_refused')
        self.assertEqual(calls, [])
        self.assertEqual(self.fixture.shells, [])

    def adoption_source(self):
        self.ext.resources['old'].update(state='live', available=True)
        self.ext.entries.pop(PREFIX + 'pane')
        self.ext.entries['doc/agent-integrations/observations/old'] = {'version': 8,
            'value': {'status': 'unique', 'selection': {'session': {'id': 'RAW_NOT_AUTHORITY'}}}}

    def test_adoption_uses_fresh_identity_not_raw_hint_or_fabricated_pull(self):
        self.adoption_source()
        identity_restore.adopt_views(self.ext)
        record = self.ext.value(PREFIX + 'pane')
        self.assertEqual(record['session']['id'], 'native')
        self.assertEqual(record['profile']['runtime'], 'pi1')
        self.assertNotIn('pull', self.ext.value('doc/agents/terminals/old'))
        self.assertEqual(self.effects, [])

    def test_ambiguous_fresh_identity_does_not_adopt_raw_unique_hint(self):
        self.adoption_source()
        with patch.object(identity_restore, 'decision', side_effect=VqroError('ambiguous', 'unavailable')):
            identity_restore.adopt_views(self.ext)
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))

    def test_existing_full_pull_declaration_is_not_reinterpreted_as_identity_only(self):
        self.adoption_source()
        self.ext.entries['doc/agents/terminals/old']['value']['pull'] = {'v': 0}
        with patch.object(identity_restore, 'decision') as inspect:
            identity_restore.adopt_views(self.ext)
        inspect.assert_not_called()
        self.assertIsNone(self.ext.value(PREFIX + 'pane'))

    def test_even_owner_cannot_unpause_identity_only_as_an_inbox_agent(self):
        self.ext.owner = lambda: 'owner'
        self.ext.caller = lambda: {'principal': 'owner'}
        with self.assertRaisesRegex(VqroError, 'identity-only'):
            self.policy.unpause({'view': 'pane'})
        self.assertEqual(self.effects, [])


if __name__ == '__main__':
    unittest.main()
