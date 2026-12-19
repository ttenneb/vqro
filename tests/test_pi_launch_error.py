"""Failed launch observation only: fake public SDK, no core/native/model/session."""
from pathlib import Path
import sys
import unittest
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_launch
from vqro_ext import VqroError


class Core:
    def __init__(self, chunks=(), *, attach_error=False, available=True, end='closed'):
        self.calls, self.chunks = [], chunks
        self.attach_error, self.available, self.end = attach_error, available, end
        self.sinks = {}
    def register_stream(self, stream, sink):
        self.sinks[stream] = sink
        for chunk in self.chunks:
            sink.data(chunk)
        sink.ended(self.end, None)
    def call(self, method, params=None, on_result=None):
        self.calls.append((method, params))
        if method == 'resource.spawn':
            return {'outcome': 'accepted', 'resource': {'id': 'bridge-fixture'}}
        if method == 'resource.list':
            return {'resources': ([{'id': 'bridge-fixture', 'kind': 'terminal', 'state': 'finished',
                                  'exit': {'code': 23, 'success': False}}] if 'id' in params and self.available else [])}
        if method == 'resource.attach':
            if self.attach_error:
                raise VqroError('gone', 'not_found')
            reply = {'stream': 7, 'initial': 'history'}
            if on_result: on_result(reply)
            return reply
        raise AssertionError(method)


class Ext:
    def __init__(self, *args, **kwargs):
        self.vqro, self.notices, self.closed = Core(*args, **kwargs), [], []
    def notify(self, text, style): self.notices.append(text)
    def close_stream(self, stream): self.closed.append(stream)
    def invoke(self, command, args): return {}


class LaunchError(unittest.TestCase):
    def launch(self, ext):
        with mock.patch.object(agent_launch.time, 'monotonic', side_effect=[0, 13]):
            return agent_launch.launch(ext, {}, brand='Pi', initialize_route=lambda _: self.fail('no agent'))
    def test_failed_launch_reply_and_notice_include_backend_terminal_tail(self):
        ext = Ext([b'old\nline2\nline3\nline4\nline5\n',
                   b'\x1b[31mnative startup failed\x1b[0m\nPi bridge exit: classification=native_nonzero native_exit=23\n'])
        result = self.launch(ext)
        error = result['launch_error']
        self.assertFalse(result['ready'])
        self.assertEqual(error['bridge_exit']['code'], 23)
        self.assertEqual(error['native_exit_if_observed'], 23)
        self.assertEqual(error['classification'], 'native_nonzero')
        self.assertIn('native startup failed', error['output_tail'])
        self.assertNotIn('\x1b', error['output_tail'])
        self.assertLessEqual(len(error['output_tail'].splitlines()), 5)
        self.assertTrue(error['truncated'])
        self.assertEqual(error['diagnostic_ref']['resource'], 'bridge-fixture')
        self.assertIn('terminal-history', error['diagnostic_ref']['source'])
        self.assertTrue(any('native startup failed' in notice and 'Terminal output' in notice for notice in ext.notices))
        self.assertEqual(ext.closed, [7])
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in ext.vqro.calls), 1)
        self.assertFalse(any(method in ('resource.kill', 'resource.forget', 'stream.input', 'stream.resize') for method, _ in ext.vqro.calls))
    def test_credentials_control_sequences_and_prompt_lines_are_not_disclosed(self):
        ext = Ext([b'Authorization: Bearer credential-one\nAPI_KEY=credential-two\n',
                   b'prompt: private prompt text\n\x1b]52;c;clipboard-secret\x07normal failure\n'])
        error = self.launch(ext)['launch_error']
        text = str(error) + str(ext.notices)
        for secret in ('credential-one', 'credential-two', 'private prompt text', 'clipboard-secret', '\x1b'):
            self.assertNotIn(secret, text)
        self.assertIn('[redacted private diagnostic block]', error['output_tail'])
    def test_terminal_controls_and_known_environment_credentials_are_redacted(self):
        ext = Ext([b'\x1b]52;c;clipboard-secret\x07\x1b[31mnormal failure\x1b[0m\nvalue private-env-value\n'])
        with mock.patch.dict('os.environ', {'FIXTURE_API_KEY': 'private-env-value'}):
            error = self.launch(ext)['launch_error']
        self.assertIn('normal failure', error['output_tail'])
        self.assertNotIn('clipboard-secret', error['output_tail'])
        self.assertNotIn('private-env-value', error['output_tail'])
    def test_tail_bytes_and_stream_are_bounded_even_on_gap(self):
        ext = Ext([b'x' * 100000 + b'\nlast failure\n'], end='gap')
        error = self.launch(ext)['launch_error']
        self.assertLessEqual(len(error['output_tail'].encode()), 2048)
        self.assertTrue(error['truncated'])
        self.assertEqual(ext.closed, [7])
    def test_missing_history_and_exit_remain_unavailable_and_spawn_is_not_replayed(self):
        ext = Ext(attach_error=True, available=False)
        error = self.launch(ext)['launch_error']
        self.assertIsNone(error['bridge_exit'])
        self.assertIsNone(error['native_exit_if_observed'])
        self.assertIsNone(error['output_tail'])
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in ext.vqro.calls), 1)

if __name__ == '__main__': unittest.main()
