"""Owned UI groups: real TERM-resistant controls and survivor-failure classification.

The stuck control drops KILL in the signal adapter; the actual private child stays
alive and cleanup must FAIL. It is not a claim to reproduce a kernel D-state hang.
"""
import errno
import os
import signal
import unittest
from unittest.mock import patch

import pi_provider_e2e as harness
import test_herdr_cleanup as group_controls
import test_pi_provider_cleanup as provider_controls
import ui_process_cleanup as cleanup


class GroupCustody(unittest.TestCase):
    def setUp(self):
        self.group = os.getpgrp() + 10000000
        self.member = {'pid': 424242, 'birth': 'first', 'state': 'S',
                       'group': self.group, 'exe': '/exact/bun'}
        self.home = '/private/ui-fixture'
        self.captured = {'group': self.group, 'home': self.home, 'witnesses': [self.member]}
        self.env = {b'HOME': self.home.encode(), b'VQRO_SOCKET': b'/private/ui.sock'}

    def test_caller_group_is_refused_without_a_signal(self):
        with patch.object(cleanup, 'process_identity', return_value={**self.member, 'group': os.getpgrp()}), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaisesRegex(AssertionError, 'caller'):
                cleanup.capture_ui_groups([self.member['pid']], {'HOME': self.home})
            with self.assertRaisesRegex(AssertionError, 'caller'):
                cleanup.stop_ui_groups([{**self.captured, 'group': os.getpgrp()}])
            sent.assert_not_called()

    def test_foreign_home_is_not_group_kill_authority(self):
        with patch.object(cleanup, 'live_members', return_value=[self.member]), \
             patch.object(cleanup, 'process_environment', return_value={b'HOME': b'/someone/else'}), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaisesRegex(AssertionError, 'foreign'):
                cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            sent.assert_not_called()

    def test_birth_group_and_executable_reuse_each_refuse_signaling(self):
        for changed in ({'birth': 'reused'}, {'group': self.group + 1}, {'exe': '/different/executable'}):
            with self.subTest(changed=changed), \
                 patch.object(cleanup, 'live_members', return_value=[{**self.member, **changed}]), \
                 patch.object(cleanup, 'process_environment', return_value=self.env), \
                 patch.object(cleanup.os, 'killpg') as sent:
                with self.assertRaisesRegex(AssertionError, 'unwitnessed'):
                    cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
                sent.assert_not_called()

    def test_no_signal_after_all_captured_members_exit(self):
        with patch.object(cleanup, 'live_members', return_value=[]), \
             patch.object(cleanup.os, 'killpg') as sent:
            cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            sent.assert_not_called()

    def test_birth_is_rechecked_before_kill_not_only_before_term(self):
        calls = [0]
        def members(group):
            calls[0] += 1
            return [self.member if calls[0] <= 2 else {**self.member, 'birth': 'reused'}]
        with patch.object(cleanup, 'live_members', side_effect=members), \
             patch.object(cleanup, 'process_environment', return_value=self.env), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaisesRegex(AssertionError, 'unwitnessed'):
                cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            self.assertEqual(sent.call_args_list, [unittest.mock.call(self.group, signal.SIGTERM)])

    def test_survivor_after_kill_is_failure_and_other_groups_are_still_attempted(self):
        second = {**self.captured, 'group': self.group + 1,
                  'witnesses': [{**self.member, 'group': self.group + 1}]}
        def members(group):
            return [{**self.member, 'group': group}]
        with patch.object(cleanup, 'live_members', side_effect=members), \
             patch.object(cleanup, 'process_environment', return_value=self.env), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaisesRegex(AssertionError, 'survived bounded SIGKILL'):
                cleanup.stop_ui_groups([self.captured, second], grace=0, forced=0)
            self.assertEqual(sent.call_count, 4)
            self.assertEqual([call.args[0] for call in sent.call_args_list],
                             [self.group, self.group, second['group'], second['group']])

    def test_missing_environment_cannot_prove_exit_or_authorize_a_signal(self):
        with patch.object(cleanup, 'live_members', return_value=[self.member]), \
             patch.object(cleanup, 'process_environment', return_value=None), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaisesRegex(AssertionError, 'metadata stayed unavailable'):
                cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            sent.assert_not_called()

    def test_missing_exe_link_keeps_native_live_state_until_gone_or_zombie(self):
        for state, count in (('R', 1), ('D', 1), ('Z', 0)):
            with self.subTest(state=state), \
                 patch.object(cleanup.os, 'listdir', return_value=[str(self.member['pid'])]), \
                 patch.object(cleanup, 'process_identity', return_value={**self.member, 'state': state}), \
                 patch.object(cleanup.os, 'readlink', side_effect=FileNotFoundError):
                members = cleanup.live_members(self.group)
                self.assertEqual(len(members), count)
                if members:
                    self.assertIsNone(members[0]['exe'])
                    self.assertEqual(members[0]['state'], state)
        with patch.object(cleanup.os, 'listdir', return_value=[str(self.member['pid'])]), \
             patch.object(cleanup, 'process_identity', return_value=None):
            self.assertEqual(cleanup.live_members(self.group), [])

    def test_exit_transition_waits_for_native_exit_after_exe_and_environment_disappear(self):
        clock, observations, signaled = [0.0], [0], [False]
        def members(group):
            if not signaled[0]:
                return [self.member]
            observations[0] += 1
            return [{**self.member, 'state': 'R', 'exe': None}] if observations[0] < 3 else []
        def signal_group(group, sig):
            self.assertEqual(sig, signal.SIGTERM)
            signaled[0] = True
        with patch.object(cleanup, 'live_members', side_effect=members), \
             patch.object(cleanup, 'process_environment', side_effect=lambda pid: None if signaled[0] else self.env), \
             patch.object(cleanup.os, 'killpg', side_effect=signal_group) as sent, \
             patch.object(cleanup.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(cleanup.time, 'sleep', side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)):
            cleanup.stop_ui_groups([self.captured], grace=.2, forced=.2)
            self.assertEqual(observations[0], 3, 'vanished exe/env must not end the wait early')
            self.assertGreater(clock[0], 0, 'the control must actually exercise bounded polling')
            self.assertEqual(sent.call_count, 1)

    def test_standalone_discovery_skips_foreign_permission_errors_and_exit_races(self):
        for failure in ('stat', 'exe', 'environment'):
            for error in (PermissionError, ProcessLookupError, FileNotFoundError):
                with self.subTest(failure=failure, error=error):
                    def identity(pid):
                        if pid == 20 and failure == 'stat': raise error('foreign or vanished process')
                        return {**self.member, 'pid': pid}
                    def executable(path):
                        if path.split('/')[2] == '20' and failure == 'exe': raise error('foreign or vanished process')
                        return '/exact/bun'
                    def environment(pid):
                        if pid == 20 and failure == 'environment': raise error('foreign or vanished process')
                        return self.env
                    with patch.object(cleanup.os, 'listdir', return_value=['20', '10']), \
                         patch.object(cleanup, 'process_identity', side_effect=identity), \
                         patch.object(cleanup.os, 'readlink', side_effect=executable), \
                         patch.object(cleanup, 'process_environment', side_effect=environment), \
                         patch.object(cleanup, 'capture_ui_groups', return_value=['owned']) as capture, \
                         patch.object(cleanup.os, 'killpg') as sent:
                        self.assertEqual(cleanup.capture_bun_groups('/exact/bun',
                            {'HOME': self.home, 'VQRO_SOCKET': '/private/ui.sock'}), ['owned'])
                        capture.assert_called_once_with([10], {'HOME': self.home, 'VQRO_SOCKET': '/private/ui.sock'})
                        sent.assert_not_called()

    def test_known_owned_permission_error_remains_failure_without_signaling(self):
        with patch.object(cleanup, 'live_members', return_value=[self.member]), \
             patch.object(cleanup, 'process_environment', side_effect=PermissionError('owned metadata denied')), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaisesRegex(AssertionError, 'PermissionError'):
                cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            sent.assert_not_called()
        with patch.object(cleanup, 'process_identity', side_effect=PermissionError('owned PID denied')):
            with self.assertRaises(PermissionError):
                cleanup.capture_ui_groups([self.member['pid']], {'HOME': self.home})

    def test_permission_denied_signal_requires_native_exit_and_records_note(self):
        for number in (errno.EACCES, errno.EPERM):
            for denied_signal in (signal.SIGTERM, signal.SIGKILL):
                with self.subTest(errno=number, signal=denied_signal):
                    alive = [True]
                    def signal_group(group, sig):
                        if sig == denied_signal:
                            alive[0] = False
                            raise PermissionError(number, 'signal exit race')
                    with patch.object(cleanup, 'live_members', side_effect=lambda group: [self.member] if alive[0] else []), \
                         patch.object(cleanup, 'process_identity', side_effect=lambda pid: self.member if alive[0] else None), \
                         patch.object(cleanup, 'process_environment', return_value=self.env), \
                         patch.object(cleanup.os, 'killpg', side_effect=signal_group) as sent:
                        notes = cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
                        self.assertFalse(alive[0])
                        self.assertEqual(notes[0]['outcome'], 'native exit proven after permission denial')
                        denial = notes[0]['permission_denials'][0]
                        self.assertEqual((denial['operation'], denial['signal'], denial['errno']),
                                         ('killpg', int(denied_signal), number))
                        self.assertEqual([c.args[1] for c in sent.call_args_list],
                                         [signal.SIGTERM] if denied_signal == signal.SIGTERM else [signal.SIGTERM, signal.SIGKILL])

    def test_denied_signal_does_not_lose_a_known_witness_that_changed_group(self):
        alive = [True]
        def signal_group(group, sig):
            alive[0] = False  # the original group vanished, NOT the owned process
            raise PermissionError(errno.EPERM, 'group changed during signal')
        moved = {**self.member, 'group': self.group + 1}
        with patch.object(cleanup, 'live_members', side_effect=lambda group: [self.member] if alive[0] else []), \
             patch.object(cleanup, 'process_identity', return_value=moved), \
             patch.object(cleanup, 'process_environment', return_value=self.env), \
             patch.object(cleanup.os, 'killpg', side_effect=signal_group) as sent:
            with self.assertRaisesRegex(AssertionError, 'owned UI witness still alive'):
                cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            self.assertEqual(sent.call_count, 1, 'never chase the moved PID into another group')

    def test_permission_denied_signal_with_live_observation_fails_without_replay(self):
        for number in (errno.EACCES, errno.EPERM):
            with self.subTest(errno=number), \
                 patch.object(cleanup, 'live_members', return_value=[self.member]), \
                 patch.object(cleanup, 'process_environment', return_value=self.env), \
                 patch.object(cleanup.os, 'killpg', side_effect=PermissionError(number, 'denied while alive')) as sent:
                with self.assertRaisesRegex(AssertionError, 'exit not proven after denied signal'):
                    cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
                self.assertEqual(sent.call_args_list, [unittest.mock.call(self.group, signal.SIGTERM)])

    def test_owned_metadata_permission_is_live_without_signal_authority_until_native_exit(self):
        for operation in ('exe', 'environment'):
            for exits in (False, True):
                with self.subTest(operation=operation, exits=exits):
                    alive, clock = [True], [0.0]
                    def identity(pid):
                        return dict(self.member) if alive[0] else None
                    def denied(*args):
                        if exits: alive[0] = False
                        raise PermissionError(errno.EACCES, 'metadata exit race')
                    with patch.object(cleanup.os, 'listdir', return_value=[str(self.member['pid'])]), \
                         patch.object(cleanup, 'process_identity', side_effect=identity), \
                         patch.object(cleanup.os, 'readlink', side_effect=denied if operation == 'exe' else None,
                                      return_value=self.member['exe']), \
                         patch.object(cleanup, 'process_environment', side_effect=denied if operation == 'environment' else None,
                                      return_value=self.env), \
                         patch.object(cleanup.os, 'killpg') as sent, \
                         patch.object(cleanup.time, 'monotonic', side_effect=lambda: clock[0]), \
                         patch.object(cleanup.time, 'sleep', side_effect=lambda dt: clock.__setitem__(0, clock[0]+dt)):
                        if exits:
                            notes = cleanup.stop_ui_groups([self.captured], grace=.1, forced=.1)
                            self.assertEqual(notes[0]['permission_denials'][0]['operation'],
                                             'readlink exe' if operation == 'exe' else 'read environ')
                            self.assertFalse(alive[0])
                            self.assertGreater(clock[0], 0)
                        else:
                            with self.assertRaisesRegex(AssertionError, 'metadata stayed unavailable.*PermissionError'):
                                cleanup.stop_ui_groups([self.captured], grace=.1, forced=.1)
                            self.assertTrue(alive[0], 'unreadable metadata must not become an exit observation')
                        sent.assert_not_called()

    def test_metadata_can_recover_before_one_authorized_signal(self):
        alive, reads, clock = [True], [0], [0.0]
        def environment(pid):
            reads[0] += 1
            if reads[0] < 3: raise PermissionError(errno.EACCES, 'temporarily inaccessible')
            return self.env
        def signal_group(group, sig):
            alive[0] = False
        with patch.object(cleanup, 'live_members', side_effect=lambda group: [self.member] if alive[0] else []), \
             patch.object(cleanup, 'process_identity', side_effect=lambda pid: self.member if alive[0] else None), \
             patch.object(cleanup, 'process_environment', side_effect=environment), \
             patch.object(cleanup.os, 'killpg', side_effect=signal_group) as sent, \
             patch.object(cleanup.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(cleanup.time, 'sleep', side_effect=lambda dt: clock.__setitem__(0, clock[0]+dt)):
            notes = cleanup.stop_ui_groups([self.captured], grace=.1, forced=.1)
            self.assertEqual(reads[0], 3)
            self.assertEqual(notes[0]['permission_denials'][0]['observations'], 2)
            self.assertEqual(sent.call_args_list, [unittest.mock.call(self.group, signal.SIGTERM)])

    def test_group_absence_after_denied_signal_does_not_hide_an_unreadable_witness(self):
        alive = [True]
        def signal_group(group, sig):
            alive[0] = False
            raise PermissionError(errno.EACCES, 'signal denied')
        with patch.object(cleanup, 'live_members', side_effect=lambda group: [self.member] if alive[0] else []), \
             patch.object(cleanup, 'process_identity', side_effect=PermissionError(errno.EACCES, 'cannot prove witness exit')), \
             patch.object(cleanup, 'process_environment', return_value=self.env), \
             patch.object(cleanup.os, 'killpg', side_effect=signal_group) as sent:
            with self.assertRaisesRegex(AssertionError, 'cannot prove witness exit'):
                cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            self.assertEqual(sent.call_count, 1)

    def test_permission_at_initial_capture_stays_strict_and_unreadable_stat_is_not_exit(self):
        with patch.object(cleanup, 'live_members', return_value=[self.member]), \
             patch.object(cleanup, 'process_environment', side_effect=PermissionError(errno.EACCES, 'capture denied')), \
             patch.object(cleanup, 'process_identity', return_value=self.member), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaises(PermissionError):
                cleanup.capture_ui_groups([self.member['pid']], {'HOME': self.home})
            sent.assert_not_called()
        with patch.object(cleanup, 'live_members', side_effect=PermissionError(errno.EACCES, 'stat denied', '/proc/424242/stat')), \
             patch.object(cleanup.os, 'killpg') as sent:
            with self.assertRaises(AssertionError) as caught:
                cleanup.stop_ui_groups([self.captured], grace=0, forced=0)
            self.assertIn('/proc/424242/stat', str(caught.exception))
            self.assertIn('traceback', str(caught.exception))
            sent.assert_not_called()

    def test_stop_ui_records_success_notes_in_the_harness_log(self):
        obj, _, _ = provider_controls.ProviderCleanup().fixture()
        obj.ui_running = True
        obj.ui = lambda *args: str(self.member['pid']) if args[0] == 'list-panes' else ''
        note = {'group': self.group, 'outcome': 'native exit proven after permission denial'}
        with patch.object(harness, 'capture_ui_groups', return_value=[self.captured]), \
             patch.object(harness, 'stop_ui_groups', return_value=[note]):
            harness.E2E.stop_ui(obj)
        self.assertIn({'ui_stop_notes': [note]}, obj.log)
        self.assertIn({'pid': self.member['pid'], 'birth': self.member['birth'], 'state': self.member['state']}, obj.tracked)
        self.assertFalse(obj.ui_running)

    def test_standalone_discovery_does_not_hide_unexpected_io_errors(self):
        with patch.object(cleanup.os, 'listdir', return_value=['20']), \
             patch.object(cleanup, 'process_identity', side_effect=OSError('unexpected read failure')):
            with self.assertRaisesRegex(OSError, 'unexpected read failure'):
                cleanup.capture_bun_groups('/exact/bun', {'HOME': self.home, 'VQRO_SOCKET': '/private/ui.sock'})

    def test_standalone_selection_requires_exact_executable_and_both_markers(self):
        identities = {pid: {**self.member, 'pid': pid} for pid in (10, 11, 12, 13)}
        markers = {10: self.env, 11: {**self.env, b'HOME': b'/foreign'},
                   12: {**self.env, b'VQRO_SOCKET': b'/foreign.sock'}, 13: self.env}
        def executable(path):
            return '/different/bun' if path.split('/')[2] == '13' else '/exact/bun'
        with patch.object(cleanup.os, 'listdir', return_value=['10', '11', '12', '13']), \
             patch.object(cleanup, 'process_identity', side_effect=lambda pid: identities[pid]), \
             patch.object(cleanup, 'process_environment', side_effect=lambda pid: markers[pid]), \
             patch.object(cleanup.os, 'readlink', side_effect=executable), \
             patch.object(cleanup, 'capture_ui_groups', return_value=['captured']) as capture:
            self.assertEqual(cleanup.capture_bun_groups('/exact/bun',
                             {'HOME': self.home, 'VQRO_SOCKET': '/private/ui.sock'}), ['captured'])
            capture.assert_called_once_with([10], {'HOME': self.home, 'VQRO_SOCKET': '/private/ui.sock'})


@unittest.skipUnless(os.name == 'posix' and os.path.isdir('/proc'), 'Linux process-group fixtures')
class RealOwnedGroups(unittest.TestCase):
    def test_term_immune_child_exits_and_group_is_empty_even_when_leader_exited_first(self):
        fixture = group_controls.GroupCleanup()
        for leader_exits in (False, True):
            with self.subTest(leader_exits=leader_exits), fixture.owned_group(leader_exits) as (leader, child):
                home = cleanup.process_environment(child.pid)[b'HOME'].decode()
                groups = cleanup.capture_ui_groups([child.pid], {'HOME': home})
                cleanup.stop_ui_groups(groups, grace=.05, forced=2)
                child.wait(timeout=2)
                leader.wait(timeout=2)
                fixture.assert_empty(leader, child)

    def test_real_child_cleanup_pass_and_actual_survivor_cleanup_fail(self):
        fixture = group_controls.GroupCleanup()
        for drop_kill in (False, True):
            with self.subTest(drop_kill=drop_kill), fixture.owned_group(leader_exits=True) as (leader, child):
                obj, actions, contexts = provider_controls.ProviderCleanup().fixture()
                obj.env['HOME'] = cleanup.process_environment(child.pid)[b'HOME'].decode()
                obj.tracked = [harness.identity(child.pid)]
                obj.ui_running = True
                obj.stop_ui = harness.E2E.stop_ui.__get__(obj)
                obj.ui = lambda *args: str(child.pid) if args[0] == 'list-panes' else ''
                # Native fixtures must use the real bounded wait, not the older
                # fault-double's one-shot predicate sample. Production stays at5s.
                def real_wait(predicate, label, **kwargs):
                    actions.append(label)
                    return harness.E2E.wait(obj, predicate, label, **kwargs)
                obj.wait = real_wait
                native_kill = os.killpg
                def signal_group(group, sig):
                    if sig != signal.SIGKILL or not drop_kill:
                        return native_kill(group, sig)
                def bounded_stop(groups):
                    cleanup.stop_ui_groups(groups, grace=.05, forced=.05 if drop_kill else 2)
                    now = cleanup.process_identity(child.pid)
                    self.assertTrue(now is None or now['state'] == 'Z',
                                    'group shutdown must prove native exit before the final check')
                with contexts[0] as native_live, contexts[1], \
                     patch.object(cleanup.os, 'killpg', side_effect=signal_group), \
                     patch.object(harness, 'stop_ui_groups', side_effect=bounded_stop):
                    backend_live = native_live.side_effect
                    def live(info):
                        if info and info['pid'] == child.pid:
                            now = cleanup.process_identity(child.pid)
                            return now and now['birth'] == info['birth'] and now['state'] != 'Z'
                        return backend_live(info)
                    native_live.side_effect = live
                    if drop_kill:
                        with self.assertRaisesRegex(RuntimeError, 'cleanup failed'):
                            obj.cleanup()
                        self.assertIsNone(child.poll(), 'fault-injected survivor must really still be alive')
                        self.assertEqual(obj.log[-1]['cleanup'], 'FAIL')
                        stages = {error['stage'] for error in obj.log[-1]['errors']}
                        self.assertIn('UI stop', stages)
                        self.assertIn('owned children exit', stages)
                    else:
                        obj.cleanup()
                        self.assertEqual(obj.log[-1]['cleanup'], 'PASS')
                        child.wait(timeout=2)
                        leader.wait(timeout=2)
                        fixture.assert_empty(leader, child)
                    for name in ('server stop', 'private hc exit', 'serve reap', 'socket verification'):
                        self.assertIn(name, actions)
                # The fixture releases retained private stdin, not another numeric group signal.


if __name__ == '__main__':
    unittest.main()
