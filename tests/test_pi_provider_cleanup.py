"""Shared launcher teardown must not skip backend stop after an earlier failure.

Fault-injection doubles only: no core, backend, process or signal is started.
"""
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pi_provider_e2e as harness


class ProviderCleanup(unittest.TestCase):
    def fixture(self, failed=None, error=RuntimeError, backend_alive=True):
        obj = harness.E2E.__new__(harness.E2E)
        actions = []
        alive = [backend_alive]
        listings = [0]
        obj.log, obj.tracked = [], [{'pid': 42, 'birth': 'fixture'}]
        obj.hc_process = {'pid': 43, 'birth': 'private-backend'}
        obj.env = {'HC_SOCKET': 'private-fixture.sock'}
        def action(name):
            actions.append(name)
            if name == failed:
                raise error('injected ' + name)
        obj.stop_ui = lambda: action('ui stop')
        obj.stop = lambda: action('serve stop')
        obj.core = SimpleNamespace(wait=lambda **kwargs: action('serve reap'))
        def hc(*args):
            name = ' '.join(args)
            if args == ('ls', '--all'):
                listings[0] += 1
                action('terminal list' if listings[0] == 1 else 'terminal empty')
                return {'terminals': [{'address': 't1', 'state': 'live'}, {'address': 't2', 'state': 'finished'}]
                        if listings[0] == 1 else []}
            action(name)
            if args == ('server', 'stop'):
                alive[0] = False
            return {}
        obj.hc = hc
        def wait(predicate, label, **kwargs):
            action(label)
            if not predicate():
                raise AssertionError(label)
        obj.wait = wait
        def live(process):
            return alive[0] if process is obj.hc_process else False
        def socket_exists():
            action('socket verification')
            return False
        context = (patch.object(harness, 'live', side_effect=live),
                   patch.object(harness, 'Path', return_value=SimpleNamespace(exists=socket_exists)))
        return obj, actions, context

    def cleanup(self, obj, context):
        with context[0], context[1]:
            obj.cleanup()

    def test_codex_and_claude_use_the_same_unconditional_cleanup(self):
        from codex_launcher_e2e import CodexLaunch
        from claude_launcher_e2e import ClaudeLaunch
        self.assertIs(CodexLaunch.cleanup, harness.E2E.cleanup)
        self.assertIs(ClaudeLaunch.cleanup, harness.E2E.cleanup)

    def test_success_retains_backend_cleanup_and_explicit_final_reap(self):
        obj, actions, context = self.fixture()
        self.cleanup(obj, context)
        self.assertEqual(actions, ['ui stop', 'serve stop', 'terminal list', 'kill t1', 'rm t1', 'rm t2',
                                  'terminal empty', 'server stop', 'private hc exit', 'serve reap',
                                  'owned children exit', 'socket verification'])
        self.assertEqual(obj.log[-1]['cleanup'], 'PASS')

    def test_earlier_errors_cannot_skip_backend_stop_or_later_verification(self):
        for failed in ('ui stop', 'serve stop', 'terminal list', 'kill t1', 'rm t1', 'terminal empty',
                       'private hc exit', 'serve reap', 'owned children exit', 'socket verification'):
            with self.subTest(failed=failed):
                obj, actions, context = self.fixture(failed)
                with self.assertRaises(Exception):
                    self.cleanup(obj, context)
                self.assertIn('server stop', actions)
                self.assertIn('private hc exit', actions)
                self.assertIn('serve reap', actions)
                self.assertIn('owned children exit', actions)
                self.assertIn('socket verification', actions)
                if failed in ('kill t1', 'rm t1'):
                    self.assertIn('rm t2', actions, 'one terminal failure cannot skip another terminal')
                self.assertEqual(obj.log[-1]['cleanup'], 'FAIL')
                self.assertTrue(obj.log[-1]['errors'])

    def test_real_ui_timeout_is_aggregated_after_other_cleanup_finishes(self):
        obj, actions, context = self.fixture()
        obj.ui_running = True
        obj.stop_ui = harness.E2E.stop_ui.__get__(obj)
        def timeout(*args):
            raise subprocess.TimeoutExpired(['private-tmux', 'kill-server'], 5)
        obj.ui = timeout
        with self.assertRaises(RuntimeError):
            self.cleanup(obj, context)
        self.assertFalse(obj.ui_running)
        self.assertIn('ui_stop_error', obj.log[0])
        self.assertEqual(obj.log[-1]['cleanup'], 'FAIL')
        self.assertTrue(any(error['stage'] == 'UI stop' for error in obj.log[-1]['errors']))
        for action in ('serve stop', 'server stop', 'serve reap', 'owned children exit', 'socket verification'):
            self.assertIn(action, actions)

    def test_backend_stop_error_still_reaps_and_checks_other_owned_processes(self):
        obj, actions, context = self.fixture('server stop')
        with self.assertRaises(Exception):
            self.cleanup(obj, context)
        self.assertIn('serve reap', actions)
        self.assertIn('owned children exit', actions)
        self.assertIn('socket verification', actions)
        self.assertEqual(obj.log[-1]['cleanup'], 'FAIL')
        self.assertGreaterEqual(len(obj.log[-1]['errors']), 2)

    def test_interrupt_during_serve_stop_still_stops_private_backend(self):
        obj, actions, context = self.fixture('serve stop', error=KeyboardInterrupt)
        with self.assertRaises(BaseException):
            self.cleanup(obj, context)
        self.assertIn('server stop', actions)
        self.assertIn('serve reap', actions)
        self.assertIn('socket verification', actions)
        self.assertEqual(obj.log[-1]['cleanup'], 'FAIL')

    def test_no_backend_commands_when_original_private_process_is_absent(self):
        obj, actions, context = self.fixture(backend_alive=False)
        self.cleanup(obj, context)
        self.assertFalse(any(name in actions for name in ('terminal list', 'terminal empty', 'server stop')),
                         'cleanup must not auto-start a new backend')
        self.assertIn('serve reap', actions)
        self.assertEqual(obj.log[-1]['cleanup'], 'PASS')


if __name__ == '__main__':
    unittest.main()
