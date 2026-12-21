"""Failed-launch diagnostics are read-only status, never terminal/native output."""
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_launch
from vqro_ext import VqroError
from agent_fixture import FakeCore


class Core:
    def __init__(self, *, state='finished', exit=None, available=True, read_error=False, spawn_exit=None):
        self.calls, self.geometry = [], (132, 47)
        self.state, self.exit, self.available, self.read_error = state, exit, available, read_error
        self.spawn_exit, self.sinks = spawn_exit, {}
    def register_stream(self, stream, sink):
        self.sinks[stream] = sink
        sink.data(b'private native output must never leave its terminal\n')
        sink.ended('closed', None)
    def call(self, method, params=None, on_result=None):
        self.calls.append((method, params))
        if method == 'command.list':
            assert params == {'paged': True, 'name': 'collections.observe', 'limit': 1, 'summary': True}
            return {'commands': []}  # Collections is not part of this failed-launch fixture.
        if method == 'resource.spawn':
            return {'outcome': 'accepted', 'resource': {'id': 'bridge-fixture', 'exit': self.spawn_exit}}
        if method == 'resource.list':
            if 'id' not in params: return {'resources': []}
            if self.read_error: raise VqroError('private error details', 'unavailable')
            return {'resources': ([{'id': 'bridge-fixture', 'kind': 'terminal', 'state': self.state,
                                   'exit': self.exit}] if self.available else [])}
        if method == 'resource.attach':
            # Model the documented backend effect, not just an explicit resize RPC.
            self.geometry = (params.get('cols', 80), params.get('rows', 24))
            reply = {'stream': 7, 'initial': 'history'}
            if on_result: on_result(reply)
            return reply
        raise AssertionError(method)


class Ext(FakeCore):
    def __init__(self, **kwargs):
        super().__init__('pi')
        self.vqro, self.notices = Core(**kwargs), []
        self.notice_seen = threading.Event()
        self.notice_styles, self.shown = [], []
        self.resources['bridge-fixture'] = {'id': 'bridge-fixture', 'kind': 'terminal',
            'state': self.vqro.state, 'available': self.vqro.available, 'exit': self.vqro.exit}
    def command_deadline(self, **kwargs): return time.monotonic() + 5
    def notify(self, text, style):
        self.notices.append(text)
        self.notice_styles.append(style)
        self.notice_seen.set()
    def close_stream(self, stream): pass
    def invoke(self, command, args):
        self.shown.append((command, args))
        return {}


class LaunchError(unittest.TestCase):
    def launch(self, ext):
        answer = agent_launch.launch(ext, {}, brand='Pi', initialize_route=lambda _: self.fail('no agent'))
        self.assertTrue(ext.notice_seen.wait(5), 'notice worker barrier')
        return answer
    def assert_readonly_failure(self, ext, result):
        self.assertFalse(result['ready'])
        methods = [method for method, _ in ext.vqro.calls]
        self.assertEqual(methods.count('resource.spawn'), 1)
        self.assertFalse(set(methods) & {'resource.attach', 'resource.kill', 'resource.forget', 'stream.input', 'stream.resize'})
        self.assertEqual(ext.vqro.geometry, (132, 47))
        self.assertNotIn('private native output', str(result) + str(ext.notices))
        self.assertNotIn('output_tail', result['launch_error'])
        self.assertIn('open the launch terminal to see its last output', result['launch_error']['message'])
        if 'headline' in result:
            self.assertIn(result['headline'], ext.notices)
            self.assertIn('open the launch terminal to see its last output', result['details'])
        else:
            self.assertTrue(any('open the launch terminal to see its last output' in notice for notice in ext.notices))
    def test_ended_pi_has_plain_warn_headline_and_retains_evidence_under_details(self):
        for code in (23, 75):
            with self.subTest(code=code):
                ext = Ext(exit={'code': code, 'success': False})
                result = self.launch(ext)
                headline = 'Pi could not finish starting. Nothing was sent.'
                self.assertEqual(result['notice'], headline)
                self.assertEqual(result['headline'], headline)
                self.assertEqual(ext.notices, [headline])
                self.assertEqual(ext.notice_styles, ['warn'])
                for internal in ('bridge-fixture', 'bridge_nonzero', str(code), 'resource-event', 'Do not blindly retry'):
                    self.assertNotIn(internal, headline)
                self.assertEqual(result['launch_error']['classification'], 'bridge_nonzero')
                self.assertEqual(result['launch_error']['bridge_exit'], {'code': code, 'success': False})
                self.assertEqual(result['launch_error']['status_source'], 'resource-event')
                self.assertIsNone(result['launch_error']['native_exit_if_observed'])
                self.assertIn('bridge_nonzero', result['details'])
                self.assertIn('bridge exit ' + str(code), result['details'])
                self.assertIn('resource-event', result['details'])
                self.assertIn('Do not blindly retry', result['details'])
                if code == 75:
                    self.assertIn('75 can also come from Pi itself', result['details'])
                    self.assertIn('does not identify the cause', result['details'])
                self.assertEqual(ext.shown, [('tabs.show', {'resource': 'bridge-fixture'})])

    def test_other_brands_keep_existing_failure_notice(self):
        for brand in ('Codex', 'Claude Code'):
            with self.subTest(brand=brand):
                ext = Ext(exit={'code': 75, 'success': False})
                result = agent_launch.launch(ext, {}, brand=brand, initialize_route=lambda _: self.fail('no agent'))
                self.assertEqual(result['notice'], 'Terminal bridge-fixture spawned; ' + brand
                                 + ' agent not ready (host ended). Do not blindly retry.')
                self.assertNotIn('headline', result)
                self.assertNotIn('details', result)
                self.assertNotIn('launch_error', result)

    def test_failed_host_reports_only_readonly_bridge_status_and_classification(self):
        ext = Ext(exit={'code': 23, 'success': False})
        result = self.launch(ext)
        self.assert_readonly_failure(ext, result)
        self.assertEqual(result['launch_error']['bridge_exit'], {'code': 23, 'success': False})
        self.assertEqual(result['launch_error']['classification'], 'bridge_nonzero')
        self.assertIsNone(result['launch_error']['native_exit_if_observed'])
        self.assertEqual(result['launch_error']['diagnostic_ref']['resource'], 'bridge-fixture')
    def test_live_host_geometry_is_not_changed_to_default_attach_dimensions(self):
        ext = Ext(state='live')
        result = self.launch(ext)
        self.assert_readonly_failure(ext, result)
        self.assertEqual(result['launch_error']['classification'], 'bridge_start_unconfirmed')
        self.assertIsNone(result['launch_error']['bridge_exit'])
    def test_missing_host_and_exit_remain_explicitly_unknown(self):
        ext = Ext(available=False)
        result = self.launch(ext)
        self.assert_readonly_failure(ext, result)
        self.assertEqual(result['launch_error']['classification'], 'bridge_exit_unavailable')
        self.assertIsNone(result['launch_error']['bridge_exit'])
    def test_observed_launch_result_is_available_when_later_status_read_fails(self):
        ext = Ext(read_error=True, spawn_exit={'code': 23, 'success': False})
        result = self.launch(ext)
        self.assert_readonly_failure(ext, result)
        self.assertEqual(result['launch_error']['bridge_exit']['code'], 23)
        self.assertEqual(result['launch_error']['status_source'], 'launch-result')
        self.assertNotIn('private error details', str(result) + str(ext.notices))
    def test_native_classification_is_never_inferred_from_ambiguous_bridge_codes(self):
        for code in (0, 71, 72, 73, 75):
            ext = Ext(exit={'code': code, 'success': code == 0})
            result = self.launch(ext)
            self.assert_readonly_failure(ext, result)
            self.assertEqual(result['launch_error']['classification'], 'bridge_clean' if code == 0 else 'bridge_nonzero')
            self.assertIsNone(result['launch_error']['native_exit_if_observed'])

if __name__ == '__main__': unittest.main()
