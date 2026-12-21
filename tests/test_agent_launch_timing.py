"""Metadata-only stage/RPC timing controls; no runtime, core or filesystem effects."""
from types import SimpleNamespace
import os
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import agent_launch_timing as timing
from vqro_ext import Extension, Vqro
from vqro_logs import _event, STAGES


class LaunchTimingTests(unittest.TestCase):
    def facade(self):
        rows = []
        context = threading.local()
        ext = SimpleNamespace(vqro=SimpleNamespace(_command_context=context), epoch='core-epoch',
            info={'diagnostic': {'connection': 31}}, _launch_timing=SimpleNamespace(try_emit=rows.append),
            command_diagnostic=lambda: {'connection': 2, 'request': '101', 'ts_unix_ms': 17})
        return ext, rows, context

    def test_slow_stage_and_exact_rpc_have_separate_qualified_request_locators(self):
        ext, rows, context = self.facade()
        with patch.object(timing.time, 'monotonic', side_effect=[0, 2.5]):
            with timing.phase(ext, 'setup', 'host'):
                context.rpc_timing(73, 1.2)
        self.assertEqual([r['operation'] for r in rows], ['agent.launch.rpc', 'agent.launch'])
        self.assertEqual([r['parent']['id'] for r in rows], ['31:73', '2:101'])
        self.assertEqual([r['duration_ms'] for r in rows], [1200, 2500])
        self.assertTrue(all(isinstance(_event(row), dict) for row in rows))
        self.assertIsNone(context.rpc_timing)
        self.assertTrue({'spawn', 'registration', 'setup'} <= STAGES)
        self.assertNotIn('invocation', str(rows))

    def test_fast_stage_does_not_log_and_failure_cannot_mask_original_exception(self):
        ext, rows, context = self.facade()
        previous = object(); context.rpc_timing = previous
        with patch.object(timing.time, 'monotonic', side_effect=[0, .01]):
            with timing.phase(ext, 'spawn'): pass
        self.assertEqual(rows, [])
        ext._launch_timing.try_emit = lambda _: (_ for _ in ()).throw(RuntimeError('blocked logger'))
        with patch.object(timing.time, 'monotonic', side_effect=[0, 2]), self.assertRaisesRegex(ValueError, 'original'):
            with timing.phase(ext, 'spawn'): raise ValueError('original')
        self.assertIs(context.rpc_timing, previous)

    def test_sdk_locator_is_bounded_and_only_taken_from_callback_context(self):
        ext, _, context = self.facade()
        ext.command_diagnostic = lambda: Extension.command_diagnostic(ext)
        context.diagnostic = {'connection': 3, 'request': 'h:1234abcd', 'ts_unix_ms': 123}
        self.assertEqual(ext.command_diagnostic(), context.diagnostic)
        for bad in ({'connection': 3, 'request': 'SECRET' * 50, 'ts_unix_ms': 123},
                    {'connection': True, 'request': '2', 'ts_unix_ms': 123},
                    {'connection': 3, 'request': '2', 'ts_unix_ms': 123, 'invocation': 'secret'}):
            context.diagnostic = bad
            self.assertIsNone(ext.command_diagnostic())

    def test_callback_locator_is_restored_and_args_cannot_spoof_it(self):
        peer = Vqro.__new__(Vqro)
        peer._command_context = threading.local()
        peer._command_context.diagnostic = 'previous'
        ext = SimpleNamespace(vqro=peer)
        seen = []
        peer.handler = lambda method, params: seen.append(Extension.command_diagnostic(ext)) or {}
        peer._send = lambda _: None
        locator = {'connection': 2, 'request': '101', 'ts_unix_ms': 17}
        peer._dispatch({'id': 8, 'method': 'command.invoke', 'params': {
            'diagnostic': locator, 'args': {'diagnostic': {'invocation': 'never-log'}}}})
        self.assertEqual(seen, [locator])
        self.assertEqual(peer._command_context.diagnostic, 'previous')
        peer._dispatch({'id': 9, 'method': 'probe', 'params': {'diagnostic': locator}})
        self.assertIsNone(seen[-1])

    def test_timing_helper_is_in_the_installed_closure(self):
        mapping = json.loads((Path(__file__).resolve().parents[1] / 'scripts/extension-install-map.json').read_text())['files']
        self.assertIn({'source': 'extensions/agent_launch_timing.py', 'destination': 'agent_launch_timing.py'}, mapping)

    def test_rpc_observer_runs_after_pending_lock_release_and_cannot_change_result(self):
        peer = Vqro.__new__(Vqro)
        peer.lock, peer.send_lock = threading.Lock(), threading.Lock()
        peer.waiting, peer.next = {}, 73
        peer._command_context = threading.local()
        called = []
        def observed(request, elapsed):
            self.assertTrue(peer.lock.acquire(blocking=False)); peer.lock.release()
            self.assertEqual(peer.waiting, {})
            called.append(request)
            raise RuntimeError('diagnostic failure')
        peer._command_context.rpc_timing = observed
        def send(message):
            slot = peer.waiting[message['id']]
            slot[1] = {'result': {'observed': True}}; slot[0].set()
        peer._send = send
        self.assertEqual(peer.call('resource.spawn', {'secret': 'never-observed'}), {'observed': True})
        self.assertEqual(called, [73])


if __name__ == '__main__':
    unittest.main()
