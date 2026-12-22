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
    def peer(self, abilities=(ABILITY,)):
        peer = Vqro.__new__(Vqro)
        peer.lock, peer.send_lock = threading.Lock(), threading.Lock()
        peer.waiting, peer.next = {}, 1
        peer._command_context = threading.local()
        sent = []
        def send(msg):
            sent.append(msg)
            if msg.get('method'):
                slot = peer.waiting[msg['id']]
                slot[1] = {'result': {'provides': list(abilities)} if msg['method'] == 'hello' else {}}
                slot[0].set()
        peer._send = send
        peer.call('hello', {})
        sent.clear()
        return peer, sent

    def test_strict_old_core_refuses_without_dispatch_even_through_raw_sdk(self):
        peer, sent = self.peer(())
        with self.assertRaises(VqroError) as raised:
            peer.call('command.invoke', {'name': 'fixture', 'interaction': 'script'})
        self.assertEqual(raised.exception.kind, 'unsupported')
        self.assertEqual(raised.exception.data['outcome'], 'rejected')
        self.assertEqual(sent, [])

    def test_nested_script_propagates_and_explicit_interactive_cannot_downgrade(self):
        peer, sent = self.peer()
        peer._command_context.interaction = 'outer'
        seen = []
        def handler(method, params):
            seen.append(Extension.script_mode(SimpleNamespace(vqro=peer)))
            peer.call('command.invoke', {'name': 'nested', 'args': {}})
            with self.assertRaises(VqroError):
                peer.call('command.invoke', {'name': 'nested', 'interaction': 'interactive'})
            return {}
        peer.handler = handler
        peer._dispatch({'id': 42, 'method': 'command.invoke', 'params': {
            'interaction': 'script', 'args': {'context': {'interaction': 'interactive'}}}})
        self.assertEqual(seen, [True])
        invokes = [m for m in sent if m.get('method') == 'command.invoke']
        self.assertEqual(len(invokes), 1)
        self.assertEqual(invokes[0]['params']['interaction'], 'script')
        self.assertEqual(peer._command_context.interaction, 'outer')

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
        before = list(calls)
        with self.assertRaises(VqroError):
            ext.invoke('safe', interaction='script')
        self.assertEqual(calls, before)


if __name__ == '__main__':
    unittest.main()
