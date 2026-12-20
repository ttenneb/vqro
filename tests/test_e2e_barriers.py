"""Deterministic RED controls for private e2e readiness and shutdown."""
import ast
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import e2e_barriers as barriers
from harness_evidence import Trace, MUTATIONS


class LayoutControls(unittest.TestCase):
    def test_delayed_registration_and_publish(self):
        state = {'registered': False, 'published': False, 'invocations': 0}
        snapshot = {'entries': {}}

        def call(method, params=None):
            if method == 'command.list':
                return {'commands': [{'name': 'tabs.open', 'available': state['registered']}]}
            if method == 'command.invoke':
                state['invocations'] += 1
                if not state['registered']:
                    return {'error': 'command unavailable'}
                return {'client': {'focus': {'view': 'term-1'}}}
            if state['published']:
                return {'entries': {'workspace/active': {'value': {'layout': 'main'}},
                                    'layout/main': {'value': {'tabs': [{'node': {'view': 'term-1'}}]}},
                                    'view/term-1': {'value': {'kind': 'terminal'}}}}
            return snapshot

        # RED: the old sequence discards this command error and shows no layout.
        self.assertIn('error', call('command.invoke'))
        self.assertFalse(call('workspace.snapshot')['entries'])
        state['invocations'] = 0

        def wait(pred):
            self.assertFalse(pred())
            if not state['registered']:
                state['registered'] = True  # release registration barrier
            else:
                # An unrelated automatic shell must not satisfy this invocation's barrier.
                snapshot['entries'] = {
                    'workspace/active': {'value': {'layout': 'main'}},
                    'layout/main': {'value': {'view': 'automatic-shell'}},
                    'view/automatic-shell': {'value': {'kind': 'terminal'}}}
                self.assertFalse(pred())
                state['published'] = True  # release publication barrier
            return pred()

        barriers.initial_layout(call, wait)
        self.assertEqual(state['invocations'], 1)

    def test_uncertain_command_is_not_replayed(self):
        calls = []
        def call(method, params=None):
            calls.append(method)
            if method == 'command.list':
                return {'commands': [{'name': 'tabs.open', 'available': True}]}
            if method == 'command.invoke':
                return {'error': 'indeterminate'}
            return {'entries': {}}
        with self.assertRaisesRegex(RuntimeError, 'indeterminate.*snapshot'):
            barriers.initial_layout(call, lambda pred: pred())
        self.assertEqual(calls.count('command.invoke'), 1)


class NativeControls(unittest.TestCase):
    def test_native_command_time_does_not_consume_observation_budget(self):
        from types import SimpleNamespace
        clock = SimpleNamespace(now=0.)
        def sleep(seconds): clock.now += seconds
        timeouts = []
        def run(argv, **kwargs):
            clock.now += .8
            timeouts.append(kwargs['timeout'])
            return SimpleNamespace(returncode=0, stdout='ack', stderr='')
        row = {'42': {'start': 'birth', 'kind': 'tmux-server'}}
        def alive(pid): return 'birth' if clock.now < 2. else None
        with patch.object(barriers, 'owned_processes', return_value=row), \
             patch.object(barriers, 'identity', alive), \
             patch.object(barriers, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)), \
             patch.object(barriers.subprocess, 'run', run), contextlib.redirect_stdout(io.StringIO()):
            report = barriers.native_stop('private-root', [(['fake-tmux'], {}), (['fake-hc'], {})], 1)
        self.assertEqual(report['survivors'], {})
        self.assertEqual(timeouts, [10, 10])
        self.assertGreaterEqual(clock.now, 2.)
        self.assertLess(clock.now, 2.6)

    def test_delayed_native_teardown_and_real_survivor(self):
        with tempfile.TemporaryDirectory(prefix='stop-control-') as root:
            # Both identities are real. One exits only when the observation barrier releases it.
            env = {'PATH': os.environ['PATH'], 'CONTROL_ROOT': root}
            delayed = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.readline()'],
                                       env=env, stdin=subprocess.PIPE)
            survivor = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.readline()'],
                                        env=env, stdin=subprocess.PIPE)
            try:
                original = barriers.owned_processes
                recorded = original(root)
                self.assertIn(str(delayed.pid), recorded)
                # Old one-shot census necessarily fails before the delayed teardown is released.
                self.assertEqual(barriers.identity(delayed.pid), recorded[str(delayed.pid)]['start'])
                polls = 0
                def observe(root):
                    nonlocal polls
                    polls += 1
                    if polls == 2:
                        delayed.stdin.write(b'go\n'); delayed.stdin.flush()
                    return original(root)
                with patch.object(barriers, 'owned_processes', observe), contextlib.redirect_stdout(io.StringIO()):
                    report = barriers.native_stop(root, [([sys.executable, '-c',
                        'print("fake tmux native stop acknowledged")'], env)], .3, recorded)
                self.assertNotIn(str(delayed.pid), report['survivors'])
                self.assertIn(str(survivor.pid), report['survivors'])
                self.assertEqual(report['stop'][0]['returncode'], 0)
                self.assertIn('acknowledged', report['stop'][0]['stdout'])
                self.assertGreaterEqual(polls, 2)
            finally:
                for proc in (delayed, survivor):
                    if proc.poll() is None: proc.kill()
                    proc.wait()
                    proc.stdin.close()


class HelloControls(unittest.TestCase):
    def test_successful_hello_does_not_leave_reader_timeout(self):
        path = Path(__file__).with_name('e2e_coordination_review.py')
        tree = ast.parse(path.read_text())
        selected = [node for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                    and node.name in ('RPCError', 'Client', 'describe_timeout')]
        with tempfile.TemporaryDirectory(prefix='quiet-hello-') as root:
            namespace = dict(socket=socket, threading=threading, time=time, json=json,
                             ROOT=Path(root), STEP={'case': 'quiet-owner'}, TRACE=Trace(), MUTATIONS=MUTATIONS)
            exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), namespace)
            server = socket.socket(socket.AF_UNIX)
            server.bind(str(Path(root) / 'p')); server.listen()
            release = threading.Event()
            errors = []
            def answer():
                try:
                    conn, _ = server.accept()
                    with conn, conn.makefile('rb') as stream:
                        hello = json.loads(stream.readline())
                        conn.sendall((json.dumps({'id': hello['id'], 'result': {}})+'\n').encode())
                        release.wait(2)
                        request = json.loads(stream.readline())
                        conn.sendall((json.dumps({'id': request['id'], 'result': {'ok': True}})+'\n').encode())
                except Exception as error:
                    errors.append(error)
            thread = threading.Thread(target=answer)
            thread.start()
            client = None
            try:
                client = namespace['Client'](deadline=time.monotonic()+.2)
                # Deterministically let a pending recv outlive the startup budget.
                self.assertIsNone(client.sock.gettimeout())
                self.assertFalse(release.wait(.4))
                release.set()
                self.assertEqual(client.call('probe', timeout=1), {'ok': True})
            finally:
                release.set()
                if client: client.close()
                server.close(); thread.join(2)
            self.assertEqual(errors, [])

    def test_accept_without_hello_is_bounded_and_closed(self):
        # Load only definitions: importing the e2e driver would start its core.
        path = Path(__file__).with_name('e2e_coordination_review.py')
        tree = ast.parse(path.read_text())
        selected = [node for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                    and node.name in ('RPCError', 'Client', 'wait', 'error_detail', 'describe_timeout')]
        with tempfile.TemporaryDirectory(prefix='hello-control-') as root:
            namespace = dict(socket=socket, threading=threading, time=time, json=json,
                             ROOT=Path(root), STEP={'case': 'startup-control'}, TRACE=Trace(), MUTATIONS=MUTATIONS)
            exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), namespace)
            server = socket.socket(socket.AF_UNIX)
            server.bind(str(Path(root) / 'p')); server.listen()
            disconnected = threading.Event()
            def silent_core():
                conn, _ = server.accept()
                with conn:
                    # Read requests but deliberately never answer hello; observe client EOF.
                    while conn.recv(4096): pass
                disconnected.set()
            thread = threading.Thread(target=silent_core)
            thread.start()
            class Core:
                def poll(self): return None
            started = time.monotonic()
            try:
                with self.assertRaisesRegex(TimeoutError, 'elapsed_s=.*last error.*hello'):
                    namespace['wait'](lambda deadline: namespace['Client'](deadline=deadline, core=Core()),
                                      seconds=.2, label='startup connect', pass_deadline=True, core=Core())
                self.assertLess(time.monotonic() - started, 1)
                self.assertTrue(disconnected.wait(1))
            finally:
                server.close()
                thread.join(1)


if __name__ == '__main__':
    unittest.main()
