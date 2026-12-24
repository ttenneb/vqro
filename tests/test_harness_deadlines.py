"""Native fixture/registration delay is not a stalled public event observer.

Legacy 5/15-second guards are scaled only in the RED controls; actual private
Unix sockets and the real harness methods are used, without a core or backend.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if sys.platform == 'win32':
    raise unittest.SkipTest('private Unix-socket/FIFO harness controls are POSIX-only')

from pi_provider_e2e import E2E
from codex_launcher_e2e import CodexLaunch

OriginalSocket = socket.socket


class LegacyGuardSocket(OriginalSocket):
    def settimeout(self, value):
        # Reproduce each old guard under a short synthetic load interval.
        super().settimeout(value / 100 if value in (5, 15) else value)


@contextmanager
def peer(handler):
    with tempfile.TemporaryDirectory(prefix='hwait-') as directory:
        root = Path(directory)
        stop = threading.Event()
        errors = []
        with OriginalSocket(socket.AF_UNIX) as listener:
            listener.bind(str(root / 'p.sock')); listener.listen(1); listener.settimeout(2)
            def serve():
                try:
                    connection, _ = listener.accept()
                    with connection, connection.makefile('rwb', buffering=0) as wire:
                        handler(root, wire, stop)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Expected when the bounded observer refuses a stalled peer.
                except BaseException as error:
                    errors.append(error)
            thread = threading.Thread(target=serve)
            thread.start()
            try:
                yield root
            finally:
                stop.set(); thread.join(3)
                if thread.is_alive(): raise AssertionError('fixture peer did not stop')
                if errors: raise errors[0]


def send(wire, value):
    pending = memoryview(json.dumps(value).encode() + b'\n')
    while pending:
        written = wire.write(pending)
        if not written:
            raise ConnectionError('fixture peer closed during reply write')
        pending = pending[written:]


def pi_peer(native_delay=0, framework_delay=0, hang=False, noise=False, early_accept=False, delay_once=False):
    def run(root, wire, stop):
        prompts = 0
        while line := wire.readline():
            row = json.loads(line)
            if row['method'] in ('hello', 'events.subscribe'):
                send(wire, {'id': row['id'], 'result': {}}); continue
            if hang:
                while not stop.wait(.002):
                    if noise:
                        send(wire, {'method': 'event', 'params': {'type': 'view.content', 'data': {'view': 'other', 'content': 'Running'}}})
                return
            receive = time.monotonic_ns()
            if early_accept:
                send(wire, {'id': row['id'], 'result': {'outcome': 'accepted'}})
            stop.wait(native_delay if not delay_once or prompts == 0 else 0)
            prompts += 1
            emit = time.monotonic_ns()
            with (root / 'timing.jsonl').open('a') as timing:
                for event, stamp in [('receive', receive), ('emit', emit)]:
                    timing.write(json.dumps({'event': event, 'ns': stamp, 'id': str(row['id']), 'command': 'prompt'})+'\n')
            stop.wait(framework_delay)
            if not early_accept:
                send(wire, {'id': row['id'], 'result': {'outcome': 'accepted'}})
            send(wire, {'method': 'event', 'params': {'type': 'resource', 'data': {'id': 'r', 'data': {'run': {'active': True}}}}})
            send(wire, {'method': 'event', 'params': {'type': 'view.content', 'data': {'view': 'agent-status-r', 'content': 'Running'}}})
    return run


# Successful peers need scheduler headroom under concurrent fsync load. Keep
# failing latency/hang controls explicit and tight; these fixture-only values
# never change the harness's production 15 s / 5 s bounds.
def pi(root, timeout=5, budget=2):
    run = object.__new__(E2E)
    run.root, run.env, run.log = root, {'VQRO_SOCKET': str(root/'p.sock')}, []
    run.args = SimpleNamespace(agents_extension=False)
    run.PROMPT_SAMPLE_TIMEOUT, run.PROMPT_LATENCY_BUDGET = timeout, budget
    run.invoke = lambda *args: None
    run.agent = lambda *args: None
    return run


class Observed(Exception): pass


def codex_peer(delay=0, hang=False, noise=False):
    def run(root, wire, stop):
        for _ in range(2):
            row = json.loads(wire.readline()); send(wire, {'id': row['id'], 'result': {}})
        with (root / 'bridge-registration.fifo').open('rb', buffering=0) as gate:
            gate.read(1)
        if hang:
            while not stop.wait(.002):
                if noise:
                    send(wire, {'method': 'event', 'params': {'type': 'resource', 'data': {'kind': 'agent', 'host': 'other', 'available': True}}})
            return
        stop.wait(delay)
        send(wire, {'method': 'event', 'params': {'type': 'resource', 'data': {'id': 'r', 'kind': 'agent', 'host': 'h', 'available': True}}})
    return run


def codex(root, budget_ms=250, launch_delay=0):
    run = object.__new__(CodexLaunch)
    run.root, run.env, run.log, run.tracked = root, {'VQRO_SOCKET': str(root/'p.sock')}, [], []
    run.args = SimpleNamespace(bridge=root/'fake-bridge')
    run.LAUNCH_BUDGET_MS = budget_ms
    def call(method, params):
        if method == 'command.invoke':
            time.sleep(launch_delay)
            return {'host': 'h', 'state': 'starting', 'ready': False,
                    'notice': 'NOT set up yet; agents.finish_launch', 'finish_launch': {'args': {}}}
    run.call = call
    run.resource = lambda *args: {'backend_ref': 'fixture'}
    run.hc = lambda *args: {'pid': os.getpid()}
    def captured(): raise Observed()
    run.snapshot = captured
    return run


class HarnessDeadlines(unittest.TestCase):
    def test_pi_slow_native_fixture_is_excluded_from_latency_budget(self):
        with peer(pi_peer(native_delay=.12)) as root:
            run = pi(root)
            with patch.object(socket, 'socket', LegacyGuardSocket):
                run.prompt_latency('r')
            samples = run.log[-1]['prompt_latency']
            self.assertEqual(len(samples), 7)
            self.assertTrue(all(sample['accept_ms'] > 80 for sample in samples))
            self.assertTrue(all(0 <= sample['vqro_accept_ms'] < 2000 for sample in samples))
            self.assertTrue(all(sample['vqro_panel_ms'] < 2000 for sample in samples))
            for sample in samples:
                self.assertAlmostEqual(sample['accept_ms']-sample['vqro_accept_ms'], sample['fake_pi_ms'], places=5)

    def test_pi_early_admission_never_subtracts_future_native_time(self):
        with peer(pi_peer(native_delay=.12, early_accept=True)) as root:
            run = pi(root)
            run.args.agents_extension = True
            run.prompt_latency('r')
            for sample in run.log[-1]['prompt_latency']:
                self.assertGreaterEqual(sample['vqro_accept_ms'], 0)
                self.assertLessEqual(sample['vqro_accept_ms'], sample['accept_ms'])
                self.assertLess(sample['vqro_panel_ms'], 2000)

    def test_pi_framework_latency_still_fails(self):
        with peer(pi_peer(framework_delay=.12)) as root:
            with self.assertRaisesRegex(AssertionError, 'latency budget'):
                pi(root, budget=.08).prompt_latency('r')

    def test_pi_real_hang_fails_at_whole_sample_deadline(self):
        for noise in (False, True):
            with self.subTest(noise=noise), peer(pi_peer(hang=True, noise=noise)) as root:
                start = time.monotonic()
                with self.assertRaises(TimeoutError):
                    pi(root, timeout=.12).prompt_latency('r')
                self.assertLess(time.monotonic()-start, 3)

    def test_codex_delayed_connect_within_observer_budget_is_reported_late(self):
        with peer(codex_peer(delay=.18)) as root:
            # Spend most of the synthetic launch budget before returning
            # starting; give the observer independent scheduling headroom.
            run = codex(root, budget_ms=2000, launch_delay=1.9)
            with patch.object(socket, 'socket', LegacyGuardSocket):
                with self.assertRaises(Observed):
                    run.delayed_finish({'principal': 'p:parent'})
            report = next(row['late_agent_observation'] for row in run.log if 'late_agent_observation' in row)
            self.assertTrue(report['past_launch_deadline'])
            self.assertGreater(report['observed_ms'], 2000)
            self.assertLess(report['registration_wait_ms'], 2000)

    def test_codex_hang_and_unrelated_events_do_not_reset_deadline(self):
        for noise in (False, True):
            with self.subTest(noise=noise), peer(codex_peer(hang=True, noise=noise)) as root:
                start = time.monotonic()
                with self.assertRaises(TimeoutError):
                    codex(root, budget_ms=120).delayed_finish({'principal': 'p:parent'})
                self.assertLess(time.monotonic()-start, 3)


if __name__ == '__main__': unittest.main()
