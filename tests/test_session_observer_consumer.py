"""Offline observer controls using only the fake public core surface."""
import copy
import os
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
from agent_fixture import FakeCore
from session_observer import Observer, REGISTRY, VIEW, PREFIX
from session_observer_policy import STREAM


class Consumer(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore()
        self.ext.epoch = 'core-1'
        self.ext.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'provider': 'backend', 'state': 'live', 'available': True}
        self.ext.entries[REGISTRY] = {'version': 1, 'value': {'v': 1, 'profiles': [
            {'v': 1, 'id': 'p', 'revision': 1, 'family': 'pi', 'runtime': 'pi1', 'enabled': True, 'integration': 'identity-only',
             'lifecycle_qualified': True, 'native_mode': 'tui', 'executable_argv': ['pi1'], 'config_dir': '/native/config',
             'installed_asset_revision': 'legacy-observer'}]}}
        self.observer = Observer(self.ext)
        self.sequence = 0

    def emit(self, ident='native-1', event='start', **overrides):
        self.sequence += 1
        data = {'v': 1, 'stream': STREAM, 'resource': 'r1', 'provider': 'backend',
            'terminal_incarnation': 'terminal-1', 'context_id': 'public-context', 'epoch': self.ext.epoch,
            'seq': self.sequence, 'packet_id': 'packet-' + str(self.sequence), 'payload': {'v': 1,
                'profile': 'p', 'profile_revision': 1, 'family': 'pi', 'event': event, 'root': 'native-root', 'native_mode': 'tui',
                'writer': {'id': 'emitter', 'seq': self.sequence},
                'session': {'id': ident, 'cwd': '/native/work', 'file': '/native/' + ident}}}
        data.update(overrides)
        self.observer.on_event('terminal.observation', data)
        return data

    def status(self):
        return self.ext.live[VIEW]['profiles']['p']

    def test_proven_origin_materializes_only_own_metadata_and_live_status(self):
        startup_transactions = len(self.ext.transactions)
        self.emit()
        inspected = self.observer.inspect({'resource': 'r1'})
        self.assertEqual(inspected['status'], 'unique')
        self.assertEqual(inspected['selection']['profile'], 'p')
        keys = [op['key'] for ops in self.ext.transactions[startup_transactions:] for op in ops]
        self.assertTrue(keys and all(key.startswith(PREFIX) for key in keys))
        self.assertEqual(self.status()['observation'], 'observed')
        self.assertEqual(self.status()['unique_panes'], 1)
        self.assertNotIn('VQRO_OBSERVATION_CONTEXT', str(self.ext.entries))

    def test_payload_reported_resource_cannot_select_another_record(self):
        data = self.emit()
        data['seq'] = 2
        data['packet_id'] = 'spoof'
        data['payload']['resource'] = 'r999'
        self.observer.on_event('terminal.observation', data)
        self.assertNotIn(PREFIX + 'r999', self.ext.entries)
        self.assertEqual(self.observer.inspect({'resource': 'r1'})['status'], 'ambiguous')

    def test_nonterminal_or_wrong_provider_origin_is_ignored(self):
        self.emit(provider='other')
        self.assertNotIn(PREFIX + 'r1', self.ext.entries)
        self.ext.resources['r1']['kind'] = 'panel'
        self.emit()
        self.assertNotIn(PREFIX + 'r1', self.ext.entries)

    def test_parallel_root_ambiguity_is_not_inferred_from_installation(self):
        self.assertEqual(self.status()['observation'], 'unobserved')
        self.emit()
        self.emit('native-2')
        self.assertEqual(self.status()['observation'], 'ambiguous')
        self.assertEqual(self.status()['ambiguous_panes'], 1)
        self.assertIsNone(self.observer.inspect({'resource': 'r1'})['selection'])

    def test_registry_revocation_withdraws_eligibility_without_deleting_history(self):
        self.emit()
        self.ext.entries[REGISTRY]['value']['profiles'][0]['enabled'] = False
        self.observer.on_event('entries', {'changes': [{'key': REGISTRY}]})
        self.assertEqual(self.status()['observation'], 'revoked-loaded')
        self.assertEqual(self.observer.inspect({'resource': 'r1'})['status'], 'ambiguous')
        self.assertTrue(self.ext.entries[PREFIX + 'r1']['value']['candidates'])

    def test_missed_events_and_consumer_restart_are_not_assumed_complete(self):
        self.emit()
        self.observer.on_event('missed', {})
        self.assertEqual(self.observer.inspect({'resource': 'r1'})['status'], 'ambiguous')
        restarted = Observer(self.ext)
        self.assertEqual(restarted.inspect({'resource': 'r1'})['status'], 'ambiguous')

    def test_workspace_edit_is_not_a_new_proven_observation(self):
        self.emit()
        state = self.ext.entries[PREFIX + 'r1']['value']
        state['candidates'][next(iter(state['candidates']))]['session']['cwd'] = '/edited'
        self.assertEqual(self.observer.inspect({'resource': 'r1'})['status'], 'ambiguous')
        self.emit()
        self.assertEqual(self.observer.inspect({'resource': 'r1'})['status'], 'ambiguous')

    def test_unknown_first_fact_is_ambiguous_in_profile_view_not_unobserved(self):
        data = self.emit()
        self.ext.entries.pop(PREFIX + 'r1')
        self.observer.confirmed.clear()
        data['seq'] += 1
        data['packet_id'] = 'unknown-first'
        data['payload'].update(event='unknown', session=None, root='unknown')
        self.observer.on_event('terminal.observation', data)
        self.assertEqual(self.status()['observation'], 'ambiguous')
        self.assertEqual(self.status()['ambiguous_panes'], 1)

    def test_previous_file_transition_is_not_fabricated_end_hook_coverage(self):
        data = self.emit()
        data['seq'] += 1
        data['packet_id'] = 'native-switch'
        data['payload']['writer']['seq'] += 1
        data['payload']['session'] = {'id': 'native-2', 'cwd': '/native/work', 'file': '/native/native-2'}
        data['payload']['previous'] = {'file': '/native/native-1'}
        self.observer.on_event('terminal.observation', data)
        self.assertEqual(self.status()['events_observed'], ['start'])

    def test_history_edit_cannot_invent_end_hook_observation(self):
        self.emit()
        state = self.ext.entries[PREFIX + 'r1']['value']
        state['candidates'][next(iter(state['candidates']))]['end_observed'] = True
        self.observer.publish()
        self.assertEqual(self.status()['events_observed'], ['start'])
        self.assertEqual(self.status()['observation'], 'ambiguous')

    def test_tampered_end_coverage_cannot_be_resealed_by_later_packet_or_restart(self):
        self.emit()
        state = self.ext.entries[PREFIX + 'r1']['value']
        state['candidates'][next(iter(state['candidates']))]['end_observed'] = True
        self.emit()
        self.assertEqual(self.status()['events_observed'], ['start'])
        self.assertTrue(all('end_observed' not in c for c in self.ext.entries[PREFIX + 'r1']['value']['candidates'].values()))
        state = self.ext.entries[PREFIX + 'r1']['value']
        state['candidates'][next(iter(state['candidates']))]['end_observed'] = True
        self.observer = Observer(self.ext)
        self.assertEqual(self.status()['events_observed'], [])
        # Raw history is retained as unverified evidence, not transformed/cleaned into a new seal.
        self.assertNotIn('r1', self.observer.confirmed)
        self.assertIsNone(self.observer.inspect({'resource': 'r1'})['selection'])

    def test_actual_matching_end_packet_is_public_coverage(self):
        self.emit()
        self.emit(event='end')
        self.assertEqual(self.status()['events_observed'], ['end', 'start'])

    def test_newer_core_binding_cannot_leave_inspect_old_unique(self):
        data = self.emit()
        data.update(context_id='new-proof', terminal_incarnation='new-incarnation', seq=99, packet_id='new-proof')
        self.observer.on_event('terminal.observation', data)
        result = self.observer.inspect({'resource': 'r1'})
        self.assertEqual(result['status'], 'ambiguous')
        self.assertIsNone(result['selection'])
        self.assertIn('binding_replaced', result['issues'])

    def test_inspect_fresh_registry_withdraws_without_waiting_for_cache_event(self):
        self.emit()
        self.assertEqual(self.observer.inspect({'resource': 'r1'})['status'], 'unique')
        fresh = copy.deepcopy(self.ext.entries[REGISTRY])
        fresh['version'] += 1
        fresh['value']['profiles'][0]['enabled'] = False
        original = self.ext.vqro.call
        def call(method, args):
            if method == 'workspace.get' and args == {'key': REGISTRY}:
                return fresh
            return original(method, args)
        self.ext.vqro.call = call
        result = self.observer.inspect({'resource': 'r1'})
        self.assertEqual(result['status'], 'ambiguous')
        self.assertIsNone(result['selection'])
        self.assertIn('profile_changed_or_revoked', result['issues'])
        self.assertEqual(result['profile_registry_version'], fresh['version'])
        self.assertTrue(self.ext.entries[REGISTRY]['value']['profiles'][0]['enabled'])

    def restore_after_startup(self, mutate):
        self.emit()
        self.assertEqual(self.observer.inspect({'resource': 'r1'})['status'], 'unique')
        restored = copy.deepcopy(self.ext.entries[PREFIX + 'r1'])
        mutate(restored['value'])
        self.ext.entries.pop(PREFIX + 'r1')
        self.observer = Observer(self.ext)
        self.assertNotIn('r1', self.observer.confirmed)
        self.ext.entries[PREFIX + 'r1'] = restored

    def test_same_binding_restored_raw_cannot_be_sealed_by_registry_update(self):
        self.restore_after_startup(lambda state: None)
        self.observer.on_event('entries', {'changes': [{'key': REGISTRY}]})
        self.assertNotIn('r1', self.observer.confirmed)
        self.assertNotEqual(self.observer.inspect({'resource': 'r1'})['status'], 'unique')

    def test_raw_retired_writer_cannot_suppress_genuine_end_then_seal_unique(self):
        def mutate(state):
            next(iter(state['candidates'].values()))['retired_writers'] = ['emitter']
        self.restore_after_startup(mutate)
        self.emit(event='end')
        result = self.observer.inspect({'resource': 'r1'})
        self.assertNotEqual(result['status'], 'unique')
        self.assertIsNone(result['selection'])
        self.assertEqual(self.ext.entries[PREFIX + 'r1']['value']['candidates'], {})

    def test_raw_artifact_cannot_survive_a_genuine_start_without_packet_proof(self):
        def mutate(state):
            next(iter(state['candidates'].values()))['artifacts'] = {
                'v': 1, 'launch': 'raw-not-verified', 'bundle_sha256': 'a' * 64}
        self.restore_after_startup(mutate)
        self.emit()
        result = self.observer.inspect({'resource': 'r1'})
        self.assertNotEqual(result['status'], 'unique')
        self.assertTrue(all(not candidate.get('artifacts') for candidate in
                            self.ext.entries[PREFIX + 'r1']['value']['candidates'].values()))

    def test_startup_never_seals_raw_candidates_or_writer_tombstones(self):
        self.emit()
        self.observer = Observer(self.ext)
        self.assertNotIn('r1', self.observer.confirmed)
        self.assertIsNone(self.observer.inspect({'resource': 'r1'})['selection'])
        self.assertEqual(self.status()['events_observed'], [])

    def test_unsealed_raw_finished_history_is_warning_not_proven_ended(self):
        self.emit()
        next(iter(self.ext.entries[PREFIX + 'r1']['value']['candidates'].values()))['lifecycle'] = 'ended'
        self.ext.resources['r1']['state'] = 'finished'
        self.observer = Observer(self.ext)
        self.assertEqual(self.status()['observation'], 'ambiguous')
        self.assertEqual(self.status()['events_observed'], [])
        self.assertIn('history_unconfirmed', self.status()['reasons'])

    def test_read_inspection_cannot_publish_or_mint_an_identity(self):
        count = len(self.ext.transactions)
        result = self.observer.inspect({'resource': 'r999'})
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(len(self.ext.transactions), count)


if __name__ == '__main__':
    unittest.main()
