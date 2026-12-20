"""Slow-only send diagnostics use injected monotonic delays, never prompt contents."""
import hashlib
import pathlib
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
import agents
import vqro_send_timing as timing
import test_agents


class SendTiming(unittest.TestCase):
    def test_wall_timestamp_is_captured_before_detached_sink(self):
        lines = []
        reporter = timing.Reporter(lambda line: lines.append(line) or True)
        with mock.patch.object(timing.time, 'time_ns', return_value=1797633000123456789):
            self.assertTrue(reporter.offer('fixture', 2.0, {}, now=10.0))
        self.assertEqual(lines[0].count('ts_unix_ms='), 1)
        self.assertIn('ts_unix_ms=1797633000123', lines[0])

    def test_owned_core_start_stop_lines_have_wall_timestamps(self):
        source = (pathlib.Path(__file__).resolve().parents[1] / 'src/main.rs').read_text()
        for marker in ('listening on', 'stopping core'):
            line = next(line for line in source.splitlines() if 'eprintln!' in line and marker in line)
            self.assertEqual(line.count('ts_unix_ms='), 1, line)

    def fixture(self):
        fixture = test_agents.AgentV0Tests()
        fixture.setUp()
        agent, core = fixture.agents, fixture.core
        rid = core.resources['r2']
        stamp, _, _, epoch, _ = agent.invocation_inventory(rid)
        args = {'resource': 'r2', 'text': 'PRIVATE PROMPT /private/session token=SECRET', 'mode': 'start',
                'caps_rev': 3, 'inventory_rev': stamp, 'inventory_epoch': epoch,
                'context': {'send_id': 'd:' + 'a' * 32}}
        lines = []
        agent.send_timing = timing.Reporter(lambda line: lines.append(line) or True)
        return agent, core, args, lines

    def test_each_compose_wait_has_one_line_and_correct_stage(self):
        for stage in timing.STAGES:
            with self.subTest(stage=stage):
                agent, core, args, lines = self.fixture()
                clock = [0.0]
                advance = lambda: clock.__setitem__(0, clock[0] + 1.5)
                if stage in ('snapshot', 'second_snapshot'):
                    count = [0]
                    def fresh():
                        count[0] += 1
                        if count[0] == (1 if stage == 'snapshot' else 2):
                            advance()
                    core.fresh = fresh
                elif stage == 'inventory':
                    old = agent.invocation_inventory
                    agent.invocation_inventory = lambda r: (advance(), old(r))[1]
                elif stage in ('lock_wait', 'lock_hold'):
                    class Lock:
                        charged = False
                        def acquire(self):
                            if stage == 'lock_wait' and not self.charged:
                                advance()
                                self.charged = True
                        def release(self):
                            if stage == 'lock_hold' and not self.charged:
                                advance()
                                self.charged = True
                    agent.lock = Lock()
                elif stage == 'invoke':
                    old = core.call
                    core.call = lambda method, params: (advance() if method == 'resource.invoke' else None, old(method, params))[1]
                elif stage == 'notify':
                    core.notify = lambda *a: advance()
                with mock.patch.object(timing.time, 'monotonic', side_effect=lambda: clock[0]):
                    # Isolate synchronous send stages from queue admission/publication (which has its own tests).
                    with agent.send_timing.trace(args) as trace:
                        agent._compose(args, trace)
                self.assertEqual(len(lines), 1, lines)
                line = lines[0]
                self.assertIn(f'{stage}_ms=1500', line)
                self.assertIn(f'slow={stage}', line)
                correlation = 'vqro-send:' + hashlib.sha256(args['context']['send_id'].encode()).hexdigest()
                expected = hashlib.sha256(correlation.encode()).hexdigest()[:16]
                self.assertIn(f'send=h:{expected}', line)
                for secret in ('PRIVATE', '/private/session', 'SECRET', 'aaaaaaaa'):
                    self.assertNotIn(secret, line)
                send = next(p for m, p in core.calls if m == 'resource.invoke')
                self.assertNotEqual(send['args']['delivery'], args['context']['send_id'])
                self.assertRegex(send['args']['delivery'], r'^d:[0-9a-f]{32}$')
                self.assertEqual(send['args']['correlation'], 'vqro-send:' + hashlib.sha256(args['context']['send_id'].encode()).hexdigest())
                delivery_hash = hashlib.sha256(send['args']['delivery'].encode()).hexdigest()[:16]
                self.assertIn(f'delivery=h:{delivery_hash}', line)
                self.assertLess(len(line), 512)

    def test_fast_compose_logs_nothing(self):
        agent, _, args, lines = self.fixture()
        with mock.patch.object(timing.time, 'monotonic', return_value=0):
            agent.compose(args)
        self.assertEqual(lines, [])

    def test_failed_send_is_timed_without_error_or_prompt_contents(self):
        agent, core, args, lines = self.fixture()
        now = [0.0]
        def fail(*_):
            now[0] = 2.0
            raise ValueError('SECRET failure with PRIVATE prompt')
        core.call = fail
        with mock.patch.object(timing.time, 'monotonic', side_effect=lambda: now[0]):
            with self.assertRaises(ValueError):
                with agent.send_timing.trace(args) as trace:
                    agent._compose(args, trace)
        self.assertEqual(len(lines), 1)
        self.assertIn('invoke_ms=2000', lines[0])
        self.assertNotIn('SECRET', lines[0])

    def test_direct_send_has_one_span_and_ignores_untrusted_correlation(self):
        agent, core, args, lines = self.fixture()
        args['context']['send_id'] = args['text']
        clock = [0.0]
        def notify(*_):
            clock[0] += 1.5
        core.notify = notify
        with mock.patch.object(timing.time, 'monotonic', side_effect=lambda: clock[0]):
            agent.send(args)
        self.assertEqual(len(lines), 1)
        self.assertIn('notify_ms=1500', lines[0])
        delivery = next(p['args']['delivery'] for m, p in core.calls if m == 'resource.invoke')
        self.assertRegex(delivery, r'^d:[0-9a-f]{32}$')
        self.assertNotIn('PRIVATE', lines[0])

    def test_reused_diagnostic_id_never_reuses_semantic_delivery_identity(self):
        agent, core, args, _ = self.fixture()
        with mock.patch.object(timing.time, 'monotonic', return_value=0):
            agent.compose(args)
            agent.compose(args)
        sends = [p['args'] for m, p in core.calls if m == 'resource.invoke']
        self.assertEqual(len(sends), 2)
        self.assertNotEqual(sends[0]['delivery'], sends[1]['delivery'])
        self.assertEqual(sends[0]['correlation'], sends[1]['correlation'])

    def test_blocked_extension_log_is_a_bounded_nonblocking_handoff(self):
        entered, release, drained = threading.Event(), threading.Event(), threading.Event()
        def logger(_):
            entered.set()
            release.wait(5)
        try:
            self.assertTrue(timing._enqueue(logger, 'first'))
            self.assertTrue(entered.wait(2))
            self.assertTrue(timing._enqueue(lambda _: drained.set(), 'second'))
            self.assertFalse(timing._enqueue(logger, 'full'))
        finally:
            release.set()
        self.assertTrue(drained.wait(2))

    def test_rate_limit_counts_only_accepted_records(self):
        lines, accept = [], [False]
        reporter = timing.Reporter(lambda line: lines.append(line) is None and accept[0])
        self.assertFalse(reporter.offer('d:test', 2.0, {'invoke': 2.0}, now=3.0))
        accept[0] = True
        self.assertTrue(reporter.offer('d:test', 2.0, {'invoke': 2.0}, now=3.0))
        self.assertFalse(reporter.offer('d:test', 2.0, {'invoke': 2.0}, now=3.1))
        self.assertTrue(reporter.offer('d:test', 2.0, {'invoke': 2.0}, now=4.0))
        self.assertIn('suppressed=1', lines[-1])


if __name__ == '__main__':
    unittest.main()
