"""Synthetic native hook reports; no runtime, model or real core required.

VQRO_CLAUDE_HOOK=/path/to/vqro-claude-hook python3 tests/test_tier1_claude_session.py
"""
import copy
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest


@unittest.skipUnless(os.environ.get('VQRO_CLAUDE_HOOK'), 'set VQRO_CLAUDE_HOOK')
class NativeSession(unittest.TestCase):
    def run_hook(self, payload, row, reject=False, artifacts=None):
        calls = []
        with tempfile.TemporaryDirectory(prefix='t1c-') as root:
            endpoint = os.path.join(root, 'c.sock')
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(endpoint)
                server.listen()
                server.settimeout(5)

                def serve():
                    conn, _ = server.accept()
                    with conn, conn.makefile('rb') as reader:
                        for line in reader:
                            request = json.loads(line)
                            calls.append(request)
                            method = request['method']
                            result = row if method == 'workspace.get' else {}
                            reply = {'jsonrpc': '2.0', 'id': request['id'], 'result': result}
                            if reject and method == 'workspace.apply':
                                reply = {'jsonrpc': '2.0', 'id': request['id'], 'error': {
                                    'message': 'refused', 'data': {'kind': 'conflict'}}}
                            conn.sendall((json.dumps(reply) + '\n').encode())

                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                env = {k: v for k, v in os.environ.items() if not k.startswith(('HERDR_', 'VQRO_'))}
                env.update(VQRO_AGENT='r1', VQRO_SOCKET=endpoint, VQRO_PRINCIPAL='p:fixture',
                           VQRO_CLAUDE_STATE=os.path.join(root, 'state'))
                if artifacts is not None:
                    env['VQRO_TIER1_ARTIFACTS'] = json.dumps(artifacts)
                result = subprocess.run([os.environ['VQRO_CLAUDE_HOOK']], input=json.dumps(payload),
                                        text=True, capture_output=True, env=env, timeout=10)
                thread.join(6)
                self.assertFalse(thread.is_alive())
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        return calls

    def test_start_and_prompt_report_native_session_preserving_declaration(self):
        for event in ('SessionStart', 'UserPromptSubmit'):
            with self.subTest(event=event):
                declaration = {'pull': {'version': 0}, 'app': 'claude', 'launch': 'nonce',
                               'session': {'id': 'old', 'cwd': '/old'}}
                calls = self.run_hook({'hook_event_name': event, 'session_id': 'native-new',
                                       'cwd': '/native/work', 'source': 'resume'},
                                      {'version': 7, 'value': declaration})
                self.assertEqual(calls[0]['params']['identity'],
                                 {'kind': 'principal', 'principal': 'p:fixture'})
                writes = [c for c in calls if c['method'] == 'workspace.apply']
                self.assertEqual(len(writes), 1)
                op = writes[0]['params']['ops'][0]
                expected = copy.deepcopy(declaration)
                expected['session'] = {'id': 'native-new', 'cwd': '/native/work'}
                self.assertEqual(op, {'op': 'set', 'key': 'doc/agents/terminals/r1',
                                      'expect': 7, 'value': expected})

    def test_artifact_report_requires_fresh_matching_launch_and_digest(self):
        for launch in ('fresh', 'wrong'):
            proof = {'v': 1, 'launch': launch, 'bundle_sha256': 'a' * 64}
            calls = self.run_hook({'hook_event_name': 'SessionStart', 'session_id': 'native-new'},
                                  {'version': 1, 'value': {'launch': 'fresh', 'pull': {}}}, artifacts=proof)
            value = next(call['params']['ops'][0]['value'] for call in calls if call['method'] == 'workspace.apply')
            if launch == 'fresh':
                self.assertEqual(value['artifacts'], proof)
            else:
                self.assertNotIn('artifacts', value)

    def test_missing_declaration_and_unchanged_report_do_not_write(self):
        for row in (None, {'version': 3, 'value': {'session': {'id': 'native'}}}):
            calls = self.run_hook({'hook_event_name': 'UserPromptSubmit', 'session_id': 'native'}, row)
            self.assertFalse(any(c['method'] == 'workspace.apply' for c in calls))

    def test_invalid_session_does_not_invent_identity(self):
        for session in (None, '', 123):
            calls = self.run_hook({'hook_event_name': 'UserPromptSubmit', 'session_id': session},
                                  {'version': 3, 'value': {'pull': {}}})
            self.assertFalse(any(c['method'].startswith('workspace.') for c in calls))

    def test_refused_cas_is_not_retried(self):
        calls = self.run_hook({'hook_event_name': 'UserPromptSubmit', 'session_id': 'native'},
                              {'version': 3, 'value': {'pull': {}}}, reject=True)
        self.assertEqual(sum(c['method'] == 'workspace.apply' for c in calls), 1)


if __name__ == '__main__':
    unittest.main()
