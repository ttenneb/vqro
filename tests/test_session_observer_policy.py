"""Pure observation policy controls; no native runtime, filesystem or core."""
import copy
import os
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
import session_observer_policy as policy


class Ownership(unittest.TestCase):
    def setUp(self):
        self.profiles = {key: {'id': key, 'revision': 1, 'family': family, 'integration': 'identity-only', 'enabled': True, 'lifecycle_qualified': True, 'native_mode': 'tui'}
                         for key, family in (('pi', 'pi'), ('pi1', 'pi'), ('claude', 'claude-code'), ('codex', 'codex'))}
        self.seq = 0
        self.writer_sequences = {}
        self.state = None

    def send(self, ident='s1', event='start', profile='pi', writer='runtime', sequence=None, **extra):
        self.seq += 1
        sequence = sequence if sequence is not None else self.writer_sequences.get(writer, 0) + 1
        self.writer_sequences[writer] = sequence
        report = {'v': 1, 'profile': profile, 'profile_revision': 1, 'family': self.profiles[profile]['family'],
                  'event': event, 'root': 'native-root', 'native_mode': 'tui' if self.profiles[profile]['family'] == 'pi' else 'not-reported',
                  'writer': {'id': writer, 'seq': sequence},
                  'session': {'id': ident, 'cwd': '/native/work', 'file': '/native/' + ident}}
        report.update(extra)
        data = {'v': 1, 'stream': policy.STREAM, 'resource': 'r1', 'provider': 'backend',
                'terminal_incarnation': 'terminal-1', 'context_id': 'public-context', 'epoch': 'core-1',
                'seq': self.seq, 'packet_id': 'packet-' + str(self.seq), 'payload': report}
        self.state = policy.apply_observation(self.state, data, self.profiles, 'core-1')
        return data

    def test_single_native_root_selects_without_minting_restore_or_coordination_rights(self):
        self.send()
        self.assertEqual(self.state['status'], 'unique')
        self.assertEqual(self.state['selection']['session']['id'], 's1')
        self.assertNotIn('pull', self.state)
        self.assertNotIn('grants', self.state)
        self.assertNotIn('restorable', self.state)

    def test_independent_nested_roots_compete_not_last_arrival_wins(self):
        self.send()
        self.send('child', profile='codex', writer='nested')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIsNone(self.state['selection'])
        self.send('child', event='end', profile='codex', writer='nested')
        self.assertEqual(self.state['status'], 'unique')
        self.assertEqual(self.state['selection']['session']['id'], 's1')

    def test_native_child_does_not_steal_parent(self):
        self.send()
        self.send('child', root='native-child')
        self.assertEqual(self.state['status'], 'unique')
        self.assertEqual(len(self.state['candidates']), 1)

    def test_end_matches_exact_identity_never_a_different_current_session(self):
        self.send()
        self.send('s2')
        self.send('s1', event='end')
        self.assertEqual(self.state['selection']['session']['id'], 's2')
        self.send('s1', event='end')
        self.assertEqual(self.state['selection']['session']['id'], 's2')

    def test_end_without_start_is_missing_evidence_not_a_guessed_primary(self):
        self.send('missing', event='end')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.send()
        self.assertIsNone(self.state['selection'])

    def test_exact_native_previous_file_retires_only_predecessor(self):
        self.send()
        self.send('s2', previous={'file': '/native/s1'}, writer='reloaded')
        self.assertEqual(self.state['status'], 'unique')
        self.assertEqual(self.state['selection']['session']['id'], 's2')

    def test_fork_reason_alone_does_not_prove_continuity(self):
        self.send()
        self.send('s2', source='fork', writer='different')
        self.assertEqual(self.state['status'], 'ambiguous')

    def test_contradictory_previous_identity_cannot_retire_parent(self):
        self.send()
        self.send('s2', previous={'id': 's1', 'file': '/different'})
        self.assertEqual(self.state['status'], 'ambiguous')

    def test_reload_shutdown_is_not_end(self):
        self.send()
        self.send(event='transition', source='reload')
        self.assertEqual(self.state['status'], 'unique')
        self.send(writer='new-module', source='reload')
        self.assertEqual(self.state['status'], 'unique')

    def test_quit_with_matching_native_identity_retires_eligibility(self):
        self.send()
        self.send(event='end', source='quit')
        self.assertEqual(self.state['status'], 'ended')
        self.assertIsNone(self.state['selection'])

    def test_late_unsequenced_start_cannot_reopen_ended_identity(self):
        self.send()
        self.send(event='end')
        self.send('s2')
        self.send('s1', writer='late')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIsNone(self.state['selection'])

    def test_duplicate_packet_and_older_writer_sequence_are_inert(self):
        data = self.send(sequence=10)
        old = copy.deepcopy(self.state['candidates'])
        duplicate = copy.deepcopy(data)
        duplicate['seq'] = 20
        duplicate['payload']['session']['id'] = 'cannot-steal'
        self.state = policy.apply_observation(self.state, duplicate, self.profiles, 'core-1')
        self.send('cannot-steal', sequence=9)
        self.assertEqual(self.state['candidates'], old)

    def test_stale_core_origin_never_retags_another_terminal(self):
        data = self.send()
        before = copy.deepcopy(self.state)
        for field, value in (('resource', 'r2'), ('context_id', 'other'), ('terminal_incarnation', 'old'), ('epoch', 'old-core')):
            changed = copy.deepcopy(data)
            changed[field] = value
            changed['seq'] = before['core_seq']
            self.assertEqual(policy.apply_observation(before, changed, self.profiles, 'core-1'), before)

    def test_payload_pane_claim_downgrades_instead_of_selecting_other_pane(self):
        self.send(resource='r999')
        self.assertEqual(self.state['binding']['resource'], 'r1')
        self.assertEqual(self.state['status'], 'ambiguous')

    def test_unknown_or_missing_identity_withdraws_old_selection(self):
        self.send()
        self.send(event='unknown', session=None, root='unknown', source='missing_native_identity')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIsNone(self.state['selection'])

    def test_native_child_unknown_and_malformed_strings_do_not_crash(self):
        self.send(session={'id': '\ud800', 'cwd': '/work'})
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertFalse(policy.text('\ud800'))

    def test_disabled_or_changed_profile_cannot_keep_old_eligibility(self):
        self.send()
        self.profiles['pi']['enabled'] = False
        self.state = policy.reconcile_profiles(self.state, self.profiles)
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIsNone(self.state['selection'])

    def test_pi_and_pi1_same_native_id_with_different_profiles_is_conflict(self):
        self.send()
        self.send(profile='pi1', writer='pi1-runtime')
        self.assertEqual(self.state['status'], 'ambiguous')

    def test_observation_gap_or_epoch_change_never_infers_uniqueness(self):
        data = self.send()
        marked = policy.mark_gap(self.state, self.profiles)
        self.assertEqual(marked['status'], 'ambiguous')
        data.update(epoch='core-2', seq=1, packet_id='new-core')
        changed = policy.apply_observation(self.state, data, self.profiles, 'core-2')
        self.assertEqual(changed['status'], 'ambiguous')

    def test_candidate_capacity_is_not_eviction_of_competing_sessions(self):
        for n in range(policy.MAX_CANDIDATES + 1):
            self.send('s' + str(n))
        self.assertEqual(len(self.state['candidates']), policy.MAX_CANDIDATES)
        self.assertIn('candidate_capacity', self.state['issues'])
        self.assertEqual(self.state['status'], 'ambiguous')

    def test_artifact_extra_fields_are_not_copied(self):
        self.send(artifacts={'v': 1, 'launch': 'nonce', 'bundle_sha256': 'a' * 64, 'secret': 'do-not-copy'})
        self.assertEqual(set(self.state['selection']['artifacts']), {'v', 'launch', 'bundle_sha256'})

    def test_corrupt_saved_state_withdraws_instead_of_crashing_or_trusting_status(self):
        self.send()
        self.state['candidates'] = ['corrupt']
        self.send('s2')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIn('corrupt_history', self.state['issues'])

    def test_start_only_qualification_records_identity_but_cannot_select_for_restore(self):
        self.profiles['pi']['lifecycle_qualified'] = False
        self.send()
        self.assertTrue(self.state['candidates'])
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIn('end_not_qualified', self.state['issues'])
        self.assertIsNone(self.state['selection'])

    def test_reported_pi_mode_must_match_qualified_mode_not_profile_intent(self):
        self.send(native_mode='rpc')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIn('native_mode_unqualified', self.state['issues'])
        self.assertEqual(next(iter(self.state['candidates'].values()))['native_mode'], 'rpc')

    def test_missing_pi_mode_is_not_inferred_from_tui_profile(self):
        self.send(native_mode=None)
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIsNone(self.state['selection'])

    def test_claude_codex_mode_is_explicitly_not_reported(self):
        self.send(profile='codex')
        self.assertEqual(self.state['selection']['native_mode'], 'not-reported')

    def test_old_writer_end_after_native_reload_cannot_retire_current_writer(self):
        self.send(writer='old')
        self.send(writer='current', source='reload')
        self.send(event='end', writer='old', sequence=2)
        self.assertEqual(self.state['status'], 'unique')
        self.assertEqual(self.state['selection']['session']['id'], 's1')
        self.assertEqual(next(iter(self.state['candidates'].values()))['lifecycle'], 'live')

    def test_first_and_later_sequence_gaps_withdraw_selection(self):
        self.send()
        self.assertEqual(self.state['status'], 'unique')
        self.send(sequence=3)
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIn('writer_sequence_gap', self.state['issues'])
        self.state = None
        self.send(sequence=3)
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIsNone(self.state['selection'])

    def test_unproved_same_identity_new_writer_does_not_choose_incarnation(self):
        self.send(writer='old')
        self.assertEqual(self.state['status'], 'unique')
        self.send(writer='new')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIn('writer_replacement_unknown', self.state['issues'])

    def test_retired_writer_late_start_and_end_cannot_make_competing_root_unique(self):
        self.send('a', writer='old')
        self.send('b', writer='new', previous={'id': 'a'})
        self.send('a', writer='new', previous={'id': 'b'})
        self.assertEqual(self.state['status'], 'unique')
        self.assertEqual(self.state['selection']['session']['id'], 'a')
        self.send('c', writer='other')
        self.send('a', writer='old', source='reload')
        self.send('a', event='end', writer='old')
        self.assertEqual(self.state['status'], 'ambiguous')
        live = [c['session']['id'] for c in self.state['candidates'].values() if c['lifecycle'] == 'live']
        self.assertEqual(sorted(live), ['a', 'c'])

    def test_newer_core_binding_withdraws_old_unique_without_retagging_identity(self):
        data = self.send()
        self.assertEqual(self.state['status'], 'unique')
        old_binding = copy.deepcopy(self.state['binding'])
        data.update(context_id='replacement', terminal_incarnation='replacement-incarnation', seq=99, packet_id='replacement')
        self.state = policy.apply_observation(self.state, data, self.profiles, 'core-1')
        self.assertEqual(self.state['status'], 'ambiguous')
        self.assertIsNone(self.state['selection'])
        self.assertEqual(self.state['binding'], old_binding)
        self.assertEqual(self.state['replacement_binding']['context_id'], 'replacement')
        self.assertIn('binding_replaced', self.state['issues'])

    def test_profile_registry_duplicate_ids_are_not_a_preference(self):
        registry = {'v': 1, 'profiles': [self.profiles['pi'], self.profiles['pi']]}
        self.assertEqual(policy.profile_map(registry), {})


if __name__ == '__main__':
    unittest.main()
