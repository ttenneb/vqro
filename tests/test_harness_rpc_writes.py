"""Pure short-write controls: no sockets, threads, workers or installer imports."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import unittest


TESTS = Path(__file__).resolve().parent


def function(filename, name, **namespace):
    # Some harnesses have executable module-level setup. Load only the real helper.
    tree = ast.parse((TESTS / filename).read_text())
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
    scope = {'json': json, **namespace}
    exec(compile(ast.Module(body=[node], type_ignores=[]), filename, 'exec'), scope)
    return scope[name]


class ShortSocket:
    """A peer that accepts at most seven bytes per low-level send/write."""
    def __init__(self):
        self.pending = bytearray()
        self.requests, self.replies, self.timeouts = [], [], []
        self.parts = self.file_writes = 0
        self.connected = self.closed = False
        self.error = None
        self.rpc_error = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def connect(self, endpoint):
        self.connected = endpoint

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def makefile(self, mode, buffering):
        assert (mode, buffering) == ('rwb', 0)
        return ShortFile(self)

    def send(self, data):
        if self.error:
            raise self.error
        size = min(7, len(data))
        self.parts += 1
        self.pending.extend(data[:size])
        if self.pending.endswith(b'\n'):
            row = json.loads(self.pending)
            self.pending.clear()
            self.requests.append(row)
            if 'method' in row:
                reply = {'id': row['id'], 'result': {'ok': row['method']}}
                if self.rpc_error and row['method'] != 'hello':
                    reply = {'id': row['id'], 'error': self.rpc_error}
                self.replies.extend([{'method': 'event', 'params': {}}, reply])
        return size

    def sendall(self, data):
        pending = memoryview(data)
        while pending:
            pending = pending[self.send(pending):]


class ShortFile:
    def __init__(self, sock):
        self.sock = sock

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def write(self, data):
        self.sock.file_writes += 1
        return self.sock.send(data)

    def readline(self):
        if not self.sock.replies:
            raise AssertionError('read before a complete JSONL request: short write was ignored')
        return json.dumps(self.sock.replies.pop(0)).encode() + b'\n'


class Trace:
    def __init__(self):
        self.sent_rows, self.received_rows, self.failures, self.launches = [], [], [], []

    def sent(self, *args):
        self.sent_rows.append(args)
        return args[1]

    def received(self, *args):
        self.received_rows.append(args)

    def failed(self, *args):
        self.failures.append(args)

    def launch_result(self, *args):
        self.launches.append(args)


class UpgradeWrites(unittest.TestCase):
    def rpc(self, sock):
        return function('e2e_upgrade.py', 'rpc',
                        socket=SimpleNamespace(socket=lambda *args: sock, AF_UNIX='fake'),
                        time=SimpleNamespace(monotonic=lambda: 10))

    def test_large_request_is_complete_despite_short_low_level_sends(self):
        sock = ShortSocket()
        params = {'text': '\u03bb' * 20000, 'rows': list(range(100))}
        result = self.rpc(sock)('private-endpoint', 'workspace.transact', params)
        self.assertEqual(result, {'ok': 'workspace.transact'})
        self.assertEqual([row['method'] for row in sock.requests], ['hello', 'workspace.transact'])
        self.assertEqual(sock.requests[1]['params'], params)
        self.assertGreater(sock.parts, 100)
        self.assertFalse(sock.pending)
        self.assertTrue(sock.closed)
        self.assertEqual(set(sock.timeouts), {25})

    def test_fake_reproduces_the_original_unchecked_write_failure(self):
        sock = ShortSocket()
        with sock.makefile('rwb', buffering=0) as wire:
            payload = json.dumps({'id': 0, 'method': 'hello'}).encode() + b'\n'
            self.assertLess(wire.write(payload), len(payload))
            with self.assertRaisesRegex(AssertionError, 'short write was ignored'):
                wire.readline()

    def test_deadline_context_trace_and_launch_result_are_preserved(self):
        sock, trace = ShortSocket(), Trace()
        self.rpc(sock)('private', 'command.invoke', {'name': 'pi.new'},
                       trace=trace, context={'panel': 'p'}, deadline=30)
        self.assertEqual(set(sock.timeouts), {20})
        self.assertEqual([row[:2] for row in trace.sent_rows], [('hello', 0), ('command.invoke', 1)])
        self.assertTrue(all(row[3] == {'panel': 'p'} for row in trace.sent_rows))
        self.assertEqual([row[0] for row in trace.received_rows], [0, 1])
        self.assertEqual(trace.launches, [(1, str(id(sock)), {'ok': 'command.invoke'})])
        self.assertFalse(trace.failures)

    def test_send_timeout_is_traced_without_retry(self):
        sock, trace = ShortSocket(), Trace()
        sock.error = TimeoutError('short-write peer stalled')
        with self.assertRaisesRegex(TimeoutError, 'peer stalled'):
            self.rpc(sock)('private', 'workspace.snapshot', trace=trace)
        self.assertEqual(len(trace.sent_rows), 1)
        self.assertEqual(len(trace.failures), 1)
        self.assertIs(trace.failures[0][1], sock.error)
        self.assertFalse(sock.requests)
        self.assertTrue(sock.closed)

    def test_expired_deadline_refuses_before_connect_or_dispatch(self):
        sock = ShortSocket()
        with self.assertRaisesRegex(TimeoutError, 'before RPC dispatch'):
            self.rpc(sock)('private', 'workspace.snapshot', deadline=10)
        self.assertFalse(sock.connected)
        self.assertFalse(sock.requests)
        self.assertTrue(sock.closed)

    def test_indeterminate_reply_keeps_received_and_failed_trace(self):
        sock, trace = ShortSocket(), Trace()
        sock.rpc_error = {'data': {'outcome': 'indeterminate'}}
        with self.assertRaisesRegex(RuntimeError, 'indeterminate'):
            self.rpc(sock)('private', 'command.invoke', trace=trace)
        self.assertEqual(trace.received_rows[-1], (1, str(id(sock)), True))
        self.assertEqual(len(trace.failures), 1)


class ReplyWrites(unittest.TestCase):
    def test_file_only_reply_helper_loops_until_complete(self):
        sock = ShortSocket()
        value = {'id': 12, 'result': 'reply' * 1000}
        function('test_harness_deadlines.py', 'send')(ShortFile(sock), value)
        self.assertEqual(sock.requests, [value])
        self.assertGreater(sock.file_writes, 1)
        self.assertFalse(sock.pending)

    def test_file_only_reply_helper_refuses_zero_progress(self):
        for result in (0, None):
            with self.subTest(result=result):
                wire = SimpleNamespace(write=lambda data: result)
                with self.assertRaisesRegex(ConnectionError, 'during reply write'):
                    function('test_harness_deadlines.py', 'send')(wire, {'id': 12})


if __name__ == '__main__':
    unittest.main()
