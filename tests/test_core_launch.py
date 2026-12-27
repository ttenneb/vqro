"""Mock-only controls for installer launch custody; never starts a core or user unit."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import full_install


class LaunchControls(unittest.TestCase):
    def launch(self, reply=None, error=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "literal %n 'quoted'" / 'vqro'
            env = {'HOME': str(root), 'VQRO_PRINCIPAL': 'configured-agent', 'TOKEN': 'never-an-argument'}
            effects = {}
            result = subprocess.CompletedProcess([], 0, json.dumps(reply or {
                'pid': 1234, 'mechanism': 'user-service', 'caller_isolation_limited': False}))
            handle = Mock(pid=1234)
            stderr = io.StringIO()
            with patch.object(full_install.sys, 'platform', 'linux'), \
                 patch.object(full_install.subprocess, 'run', return_value=result, side_effect=error) as run, \
                 patch.object(full_install.subprocess, 'Popen') as popen, \
                 patch.object(full_install, 'DetachedCore', return_value=handle) as custody, \
                 contextlib.redirect_stderr(stderr):
                try:
                    observed = full_install.launch_core(binary, root, env, effects)
                except BaseException as caught:
                    return root, binary, env, effects, run, popen, custody, stderr.getvalue(), caught
                return root, binary, env, effects, run, popen, custody, stderr.getvalue(), observed

    def test_installer_uses_shared_launcher_literal_data_and_actual_core_pid(self):
        root, binary, env, effects, run, popen, custody, warning, handle = self.launch()
        self.assertFalse(isinstance(handle, BaseException))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [str(binary), '__detach', '--report', '--log-file',
                                                str(root / 'install-core.log'), '--', str(binary), 'serve'])
        self.assertEqual(run.call_args.kwargs['env'], env)
        self.assertNotIn('never-an-argument', run.call_args.args[0])
        self.assertNotIn('shell', run.call_args.kwargs)
        self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs['stdout'], subprocess.PIPE)
        self.assertTrue(run.call_args.kwargs['check'])
        self.assertEqual(run.call_args.kwargs['timeout'], 15)
        custody.assert_called_once_with(1234)
        popen.assert_not_called()
        self.assertEqual(effects['core_start_mechanism'], 'user-service')
        self.assertEqual(warning, '')

    def test_limited_fallback_is_plainly_visible_not_a_success_guarantee(self):
        *_, effects, run, popen, custody, warning, handle = self.launch({
            'pid': 1234, 'mechanism': 'session-detach', 'caller_isolation_limited': True})
        self.assertIn(full_install.CORE_CALLER_WARNING, warning)
        self.assertIn('next:', warning)
        self.assertEqual(effects['core_start_warning'], full_install.CORE_CALLER_WARNING)
        run.assert_called_once()
        popen.assert_not_called()

    def test_failed_submission_is_not_replayed_as_popen_or_another_launch(self):
        for error in (subprocess.CalledProcessError(1, 'launcher'), subprocess.TimeoutExpired('launcher', 15)):
            with self.subTest(error=type(error).__name__):
                _, _, _, effects, run, popen, custody, _, caught = self.launch(error=error)
                self.assertIs(caught, error)
                self.assertTrue(effects['core_start_submitted'])
                run.assert_called_once()
                popen.assert_not_called()
                custody.assert_not_called()

    def test_invalid_pid_or_limited_flag_never_becomes_custody(self):
        for pid, limited in ((0, False), (-1, False), (True, False), ('1234', False), (1234, 'false')):
            with self.subTest(pid=pid, limited=limited):
                _, _, _, _, run, popen, custody, _, caught = self.launch({
                    'pid': pid, 'mechanism': 'user-service', 'caller_isolation_limited': limited})
                self.assertIsInstance(caught, ValueError)
                run.assert_called_once()
                popen.assert_not_called()
                custody.assert_not_called()

    def test_non_linux_installer_keeps_known_child_and_warns(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            effects = {}
            warning = io.StringIO()
            with patch.object(full_install.sys, 'platform', 'darwin'), \
                 patch.object(full_install.subprocess, 'run') as run, \
                 patch.object(full_install.subprocess, 'Popen', return_value=Mock(pid=42)) as popen, \
                 contextlib.redirect_stderr(warning):
                child = full_install.launch_core(root / 'vqro', root, {'HOME': str(root)}, effects)
            self.assertEqual(child.pid, 42)
            run.assert_not_called()
            self.assertTrue(popen.call_args.kwargs['start_new_session'])
            self.assertEqual(popen.call_args.kwargs['env']['VQRO_CORE_CALLER_ISOLATION_LIMITED'], '1')
            self.assertIn(full_install.CORE_CALLER_WARNING, warning.getvalue())

    def test_installer_verifies_reported_core_not_launcher_and_keeps_native_package_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            endpoint = Mock(spec=Path)
            endpoint.exists.side_effect = [False, True]
            core = Mock(pid=1234)
            core.poll.return_value = None
            peer = Mock()
            proof = {'pid': 1234, 'package_root': 'independently-observed-root'}
            release = Mock()
            release.Peer.return_value = peer
            release.verify_runtime.return_value = proof
            effects = {}
            with patch.dict(os.environ, {'HOME': str(root), 'VQRO_STATE_DIR': str(root),
                                         'VQRO_HOST_CONTEXT': 'must-not-forward',
                                         'VQRO_OBSERVATION_CONTEXT': 'must-not-forward',
                                         'VQRO_INSTALL_LOCKED': 'must-not-forward'}, clear=True), \
                 patch.object(full_install.sys, 'platform', 'linux'), \
                 patch.object(full_install, 'launch_core', return_value=core) as launch, \
                 patch.object(full_install.time, 'sleep'):
                returned, observed = full_install.start_core(release, root / 'vqro', root / 'package', endpoint, effects)
            self.assertIs(returned, core)
            self.assertIs(observed, peer)
            release.verify_runtime.assert_called_once_with(peer, root / 'vqro', root, expected_pid=1234)
            self.assertEqual(proof['package_root'], 'independently-observed-root')
            self.assertEqual(effects['installer_start_pid'], 1234)
            self.assertFalse(effects['adopted_competing_start'])
            env = launch.call_args.args[2]
            for key in ('VQRO_HOST_CONTEXT', 'VQRO_OBSERVATION_CONTEXT', 'VQRO_INSTALL_LOCKED', 'VQRO_SOCKET_SOURCE'):
                self.assertNotIn(key, env)
            self.assertEqual(env['VQRO_EXTENSIONS_DIR'], str(root / 'package'))

    def test_racing_start_can_adopt_a_verified_successor_after_a_lost_pid_report_without_replay(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            endpoint = Mock(spec=Path)
            endpoint.exists.side_effect = [False, True]
            release = Mock()
            peer = release.Peer.return_value
            release.verify_runtime.return_value = {'pid': 900, 'package_root': 'native-root'}
            effects = {}
            warning = io.StringIO()
            with patch.dict(os.environ, {'HOME': str(root), 'VQRO_STATE_DIR': str(root)}, clear=True), \
                 patch.object(full_install, 'launch_core', side_effect=subprocess.CalledProcessError(1, 'candidate')) as launch, \
                 patch.object(full_install.time, 'sleep'), contextlib.redirect_stderr(warning):
                returned, observed = full_install.start_core(release, root / 'vqro', root / 'package', endpoint, effects)
            self.assertIsNone(returned)
            self.assertIs(observed, peer)
            launch.assert_called_once()
            release.verify_runtime.assert_called_once_with(peer, root / 'vqro', root, expected_pid=None)
            self.assertTrue(effects['adopted_competing_start'])
            self.assertEqual(effects['new_core_pid'], 900)
            self.assertIn('core_start_unconfirmed', effects)
            self.assertIn('without replay', warning.getvalue())

    def test_detached_pid_is_an_observation_not_a_waitable_child_or_signal_authority(self):
        with patch.object(full_install.DetachedCore, '_identity', side_effect=['birth-a', 'birth-a', 'birth-b']):
            core = full_install.DetachedCore(1234)
            self.assertIsNone(core.poll())
            self.assertEqual(core.poll(), 0)
        self.assertFalse(hasattr(full_install.DetachedCore, 'terminate'))
        self.assertFalse(hasattr(full_install.DetachedCore, 'kill'))

    def test_unreadable_known_identity_does_not_turn_into_exit(self):
        with patch.object(full_install.DetachedCore, '_identity', side_effect=['birth-a', PermissionError(13, 'denied')]):
            core = full_install.DetachedCore(1234)
            with self.assertRaises(PermissionError):
                core.poll()

    def test_absent_known_identity_is_exited(self):
        with patch.object(full_install.DetachedCore, '_identity', side_effect=['birth-a', None]):
            core = full_install.DetachedCore(1234)
            self.assertEqual(core.poll(), 0)

    def test_losing_detached_start_is_only_observed_with_a_bound(self):
        with patch.object(full_install.DetachedCore, '_identity', return_value='birth-a'), \
             patch.object(full_install.time, 'monotonic', side_effect=[0, 3]), \
             patch.object(full_install.time, 'sleep'):
            core = full_install.DetachedCore(1234)
            with self.assertRaises(subprocess.TimeoutExpired):
                core.wait(timeout=2)


class ManagerEnvironmentFixtureControls(unittest.TestCase):
    def test_manager_fixture_deliberately_omits_config_and_preserves_empty_caller_value(self):
        import core_detach_e2e as fixture
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {'PATH': '/usr/bin:/bin', 'XDG_RUNTIME_DIR': '/private/runtime',
                                     'CORE_DETACH_MANAGER_ONLY_CONFIG': 'must-not-be-selected'}, clear=True):
            root = Path(temporary)
            ordinary = fixture.environment(root)
            self.assertEqual(ordinary['VQRO_HERDR'], '["/bin/false"]')
            (root / 'manager-environment').touch()
            selected = fixture.environment(root)
            self.assertNotIn('VQRO_HERDR', selected)
            self.assertNotIn('CORE_DETACH_MANAGER_ONLY_CONFIG', selected)
            self.assertEqual(selected['CORE_DETACH_CALLER_EMPTY'], '')
            self.assertEqual(selected['CORE_DETACH_CALLER_LITERAL'], "space %n $HOME 'quoted' literal")
            self.assertNotEqual(selected['HC_SOCKET'], '/private/runtime')
            self.assertEqual(selected['HC_SESSION'], 'core-detach-private')

    def test_proc_observation_retains_only_named_inert_fixture_keys(self):
        import core_detach_e2e as fixture
        sample = b'CORE_DETACH_CALLER_EMPTY=\0CORE_DETACH_CALLER_LITERAL=literal %n $HOME\0OTHER_PRIVATE_VALUE=never-publish\0'
        with patch.object(Path, 'read_bytes', return_value=sample):
            selected = fixture.selected_environment(1234, {'CORE_DETACH_CALLER_EMPTY', 'CORE_DETACH_CALLER_LITERAL'})
        self.assertEqual(selected, {'CORE_DETACH_CALLER_EMPTY': '', 'CORE_DETACH_CALLER_LITERAL': 'literal %n $HOME'})
        self.assertNotIn('OTHER_PRIVATE_VALUE', selected)


if __name__ == '__main__':
    unittest.main()
