"""Script interaction is a callback control, not a TTY or args convention."""
import json
import pathlib
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
from vqro_ext import Extension, Vqro, VqroError

ABILITY = 'ability/vqro.command-interaction@1'


class CommandInteraction(unittest.TestCase):
    def peer(self, abilities=(ABILITY,), command_result=None):
        peer = Vqro.__new__(Vqro)
        peer.lock, peer.send_lock = threading.Lock(), threading.Lock()
        peer.waiting, peer.next = {}, 1
        peer._command_context = threading.local()
        sent = []
        def send(msg):
            sent.append(msg)
            if msg.get('method'):
                result = {'provides': list(abilities)} if msg['method'] == 'hello' else (command_result if command_result is not None else {})
                peer._line({'id': msg['id'], 'result': result}, 0)
        peer._send = send
        peer.call('hello', {})
        sent.clear()
        return peer, sent

    def test_old_core_does_not_gate_dispatch_even_through_raw_sdk(self):
        peer, sent = self.peer(())
        peer.call('command.invoke', {'name': 'fixture', 'interaction': 'script'})
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['params'], {'name': 'fixture', 'interaction': 'script'})

    def test_nested_script_propagates_without_rejecting_legacy_interactive_calls(self):
        peer, sent = self.peer()
        peer._command_context.interaction = 'outer'
        seen = []
        def handler(method, params):
            seen.append(Extension.script_mode(SimpleNamespace(vqro=peer)))
            peer.call('command.invoke', {'name': 'nested', 'args': {}})
            peer.call('command.invoke', {'name': 'nested', 'interaction': 'interactive'})
            return {}
        peer.handler = handler
        peer._dispatch({'id': 42, 'method': 'command.invoke', 'params': {
            'interaction': 'script', 'args': {'context': {'interaction': 'interactive'}}}})
        self.assertEqual(seen, [True])
        invokes = [m for m in sent if m.get('method') == 'command.invoke']
        self.assertEqual(len(invokes), 2)
        self.assertTrue(all(call['params']['interaction'] == 'script' for call in invokes))
        self.assertEqual(peer._command_context.interaction, 'outer')

    def test_old_core_popup_is_refused_on_raw_extension_and_inherited_sdk_returns(self):
        result = {'receipt': 'existing-effect', 'client': {'popup': {'view': 'legacy-choice'}}}
        for route in ('raw', 'extension', 'nested', 'nested-interactive'):
            with self.subTest(route=route):
                peer, sent = self.peer((), command_result=result)
                ext = Extension.__new__(Extension)
                ext.info, ext.vqro = {}, peer
                params = {'name': 'legacy', 'interaction': 'script'}
                if route.startswith('nested'):
                    peer._command_context.interaction = 'script'
                    params = {'name': 'legacy'}
                    if route == 'nested-interactive':
                        params['interaction'] = 'interactive'
                with self.assertRaises(VqroError) as raised:
                    if route == 'extension':
                        ext.invoke('legacy', interaction='script')
                    else:
                        peer.call('command.invoke', params)
                self.assertEqual(raised.exception.kind, 'unsupported')
                self.assertEqual(raised.exception.data, {'outcome': 'indeterminate', 'result': result,
                    'next': {'text': 'inspect the original delivery; do not resend.'}})
                self.assertEqual(len(sent), 1, 'no fallback or replay')
                self.assertEqual(sent[0]['params']['interaction'], 'script')
                self.assertEqual(peer.waiting, {})
        peer, sent = self.peer((), command_result=result)
        self.assertEqual(peer.call('command.invoke', {'name': 'legacy'}), result)

    def test_outbound_script_result_hook_cannot_open_popup_and_success_is_unchanged(self):
        for popup in ({'view': 'legacy-choice'}, {}, False, '', None):
            with self.subTest(popup=popup):
                result = {'receipt': 'existing-effect', 'client': {'popup': popup}}
                peer, sent = self.peer((), command_result=result)
                observed = []
                if popup is None:
                    self.assertEqual(peer.call('command.invoke', {'name': 'legacy', 'interaction': 'script'}, observed.append), result)
                    self.assertEqual(observed, [result])
                else:
                    with self.assertRaises(VqroError) as raised:
                        peer.call('command.invoke', {'name': 'legacy', 'interaction': 'script'}, observed.append)
                    self.assertEqual(raised.exception.data['result'], result)
                    self.assertEqual(observed, [])
                self.assertEqual(len(sent), 1)

    def test_popup_after_dispatch_is_unknown_not_rejected(self):
        peer, sent = self.peer()
        peer.handler = lambda *_: {'client': {'popup': {'view': 'chooser'}}}
        peer._dispatch({'id': 42, 'method': 'command.invoke', 'params': {'interaction': 'script'}})
        error = sent[-1]['error']
        self.assertEqual(error['data']['kind'], 'unsupported')
        self.assertEqual(error['data']['outcome'], 'indeterminate')
        self.assertIn('do not resend', error['data']['next']['text'])

    def test_popup_fallback_retains_known_unknown_effect_and_safe_next(self):
        for result, cap in (({'delivery': 'recorded-receipt', 'receipt': 'x' * 290,
                              'client': {'popup': {'view': 'chooser'}}}, 512),
                            ({'receipt': {1}, 'client': {'popup': {'view': 'chooser'}}}, 64 * 1024 * 1024)):
            with self.subTest(cap=cap):
                peer, sent = self.peer()
                peer.handler = lambda *_: result
                with patch('vqro_ext.MAX_RECORD_BYTES', cap):
                    peer._dispatch({'id': 7, 'method': 'command.invoke', 'params': {'interaction': 'script'}})
                data = sent[-1]['error']['data']
                self.assertEqual(data['kind'], 'unsupported')
                self.assertEqual(data['outcome'], 'indeterminate')
                self.assertTrue(data['incomplete'])
                self.assertEqual(data['next']['text'], 'inspect the original delivery; do not resend.')
                self.assertLessEqual(len((json.dumps(sent[-1]) + '\n').encode()), cap)

    def test_declaration_and_explicit_invoke_use_existing_seam(self):
        ext = Extension.__new__(Extension)
        ext.handlers, ext.titles, ext.inputs = {}, {}, {}
        ext.seq, ext.epoch, ext.event_types, ext.view_content = 0, 'fixture', [], None
        calls = []
        ext.info = {'provides': [ABILITY]}
        ext.vqro = SimpleNamespace(call=lambda method, params: calls.append((method, params)))
        ext.command('safe', 'Safe', execution={'script': True})(lambda _: {})
        with patch('vqro_ext.threading.Event'):
            ext.run()
        self.assertEqual(calls[0], ('command.register', {'name': 'safe', 'title': 'Safe', 'execution': {'script': True}}))
        ext.invoke('safe', interaction='script')
        self.assertEqual(calls[-1][1]['interaction'], 'script')
        ext.info = {}
        ext.invoke('safe', interaction='script')
        self.assertEqual(calls[-1][1]['interaction'], 'script')


if __name__ == '__main__':
    unittest.main()
