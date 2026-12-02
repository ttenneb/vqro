"""Powerless execution of the real nested snapshot loop: completed frames are not cycle state."""
import ast
from contextlib import nullcontext
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
import weakref


SOURCE = Path(__file__).resolve().parents[1] / 'scripts/probes/tasking_interference.py'
SNAPSHOTS = next(node for node in ast.walk(ast.parse(SOURCE.read_text()))
                 if isinstance(node, ast.FunctionDef) and node.name == 'snapshots')


class SnapshotLifetimeTests(unittest.TestCase):
    def run_loop(self, wire=None, send_error=False):
        if wire is None:
            wire = json.dumps({'result': {'value': 'x' * 8192}}).encode() + b'\n'
        refs, peers, samples, records, failures, timed_calls = [], [], [], [], [], []
        clock = SimpleNamespace(now=0)
        def sleep(seconds):
            clock.now += seconds
        class Buffer(bytearray):
            def __init__(self):
                super().__init__()
                refs.append(weakref.ref(self))
        class Reply(dict):
            pass
        def loads(data):
            value = Reply(json.loads(data))
            refs.append(weakref.ref(value))
            return value
        class Socket:
            def __init__(self):
                self.chunks = [wire[n:n + 4096] for n in range(0, len(wire), 4096)]
                self.sent = []
            def sendall(self, payload):
                self.sent.append(json.loads(payload))
                if send_error:
                    raise OSError('send failed')
            def recv(self, count):
                return self.chunks.pop(0) if self.chunks else b''
        class Peer:
            def __init__(self):
                self.s, self.closed = Socket(), False
            def close(self):
                self.closed = True
        def client():
            peer = Peer()
            peers.append(peer)
            return peer
        def rss_family(pid):
            local = inspect.currentframe().f_back.f_locals
            self.assertTrue({'data', 'reply', 'part'}.isdisjoint(local), local.keys())
            self.assertTrue(all(ref() is None for ref in refs))
            samples.append(pid)
            return {'rss_bytes': 1}
        result = {'cycle_rss': []}
        ns = {'client': client, 'time': SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep),
              'plan': {'traffic': {'snapshot_cycles': 2, 'snapshot_interval_ms': 16000,
                                  'slow_reader_pause_ms': 1000}, 'budgets': {'call_max_ms': 3000}},
              'stop': SimpleNamespace(wait=lambda delay: sleep(delay) or False), 'deadline': 1000,
              'timed': lambda *args: timed_calls.append(args), 'json': SimpleNamespace(dumps=json.dumps, loads=loads),
              'bytearray': Buffer, 'Refusal': RuntimeError, 'lock': nullcontext(), 'result': result,
              'record_call': lambda *args, **kwargs: records.append((args, kwargs)),
              'rss_family': rss_family, 'instance': SimpleNamespace(process=SimpleNamespace(pid=7)),
              'fail': lambda where, error: failures.append((where, error))}
        exec(compile(ast.Module(body=[SNAPSHOTS], type_ignores=[]), str(SOURCE), 'exec'), ns)
        ns['snapshots']()
        return peers, samples, records, failures, timed_calls

    def test_frames_are_released_before_every_cycle_sample_without_changing_traffic(self):
        peers, samples, records, failures, timed = self.run_loop()
        self.assertEqual(failures, [])
        self.assertEqual(samples, [7, 7])
        self.assertEqual(len(timed), 2)
        self.assertEqual([p.s.sent[0]['id'] for p in peers[1:]], [9000, 9001])
        self.assertTrue(all(p.closed for p in peers))
        self.assertEqual([row[0][2] for row in records], [1000, 1000])
        self.assertTrue(all(row[1]['kind'] == 'paused_reader_including_deliberate_pause' for row in records))

    def test_refused_reply_still_records_call_closes_peers_and_never_samples_success(self):
        peers, samples, records, failures, timed = self.run_loop(b'{"error":{"kind":"refused"}}\n')
        self.assertEqual(samples, [])
        self.assertEqual(len(records), 1)
        self.assertEqual(len(timed), 1)
        self.assertEqual(failures[0][0], 'snapshot')
        self.assertIn('refused', str(failures[0][1]))
        self.assertTrue(all(p.closed for p in peers))

    def test_send_failure_before_buffer_creation_does_not_mask_the_original_error(self):
        peers, samples, records, failures, _ = self.run_loop(send_error=True)
        self.assertEqual(samples, [])
        self.assertEqual(len(records), 1)
        self.assertEqual(str(failures[0][1]), 'send failed')
        self.assertTrue(all(p.closed for p in peers))


if __name__ == '__main__':
    unittest.main()
