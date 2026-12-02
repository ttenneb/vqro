"""Private wire/activation fixtures only; no native CLI, profile store or real core."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest

BINARY = os.environ.get('VQRO_SESSION_REPORT')


@unittest.skipUnless(BINARY and os.name == 'posix', 'set VQRO_SESSION_REPORT on POSIX')
class Reporter(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vqobs-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.marker = self.root / 'integrations/profiles/test/activation.json'
        self.marker.parent.mkdir(parents=True, mode=0o700)
        self.marker.write_text(json.dumps({'v': 1, 'id': 'test', 'revision': 1, 'family': 'claude-code',
            'integration': 'identity-only', 'enabled': True, 'installed_asset_revision': 'fixture-only'}))
        self.marker.chmod(0o600)
        self.requests = []
        self.endpoint = self.root / 'c.sock'

    def env(self):
        return {'HOME': str(self.root), 'PATH': os.environ['PATH'], 'VQRO_SOCKET': str(self.endpoint),
                'VQRO_OBSERVATION_CONTEXT': 'synthetic-private-proof', 'VQRO_PRINCIPAL': 'owner',
                'VQRO_EXTENSION': 'do-not-adopt', 'VQRO_EXTENSION_TOKEN': 'do-not-adopt'}

    def argv(self, runtime='claude'):
        return [BINARY, runtime, '--profile', 'test', '--revision', '1', '--profile-state', str(self.marker)]

    def run_fixture(self, payload=None, *, mode='valid', env=None, runtime='claude'):
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(self.endpoint))
        server.listen()
        server.settimeout(0.4)
        def serve():
            try:
                connection, _ = server.accept()
                connection.settimeout(0.5)
                with connection, connection.makefile('rb') as reader:
                    for _ in range(2):
                        raw = reader.readline(65537)
                        if not raw:
                            break
                        request = json.loads(raw)
                        self.requests.append(request)
                        if request['method'] == 'hello':
                            binding = {'verified': True, 'resource': 'r7', 'provider': 'backend',
                                'terminal_incarnation': 'terminal', 'context_id': 'public-id', 'epoch': 'core'}
                            if mode == 'partial':
                                binding.pop('terminal_incarnation')
                            if mode == 'unverified':
                                binding['verified'] = False
                            result = ({'provides': []} if mode == 'old-core' else {
                                'provides': ['ability/vqro.terminal-observation@1'], 'observation': binding})
                        else:
                            result = {'outcome': 'observed', 'seq': 9}
                        if mode == 'silent':
                            time.sleep(0.35)
                            break
                        reply = {'jsonrpc': '2.0', 'id': request['id'], 'result': result}
                        connection.sendall((json.dumps(reply) + '\n').encode())
            except (TimeoutError, OSError):
                pass
            finally:
                server.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        before = time.monotonic()
        result = subprocess.run(self.argv(runtime), input=json.dumps(payload if payload is not None else {
            'hook_event_name': 'SessionStart', 'session_id': 'native', 'cwd': '/native/project', 'source': 'startup'}),
            text=True, capture_output=True, env=env or self.env(), timeout=2)
        elapsed = time.monotonic() - before
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        return elapsed

    def test_report_is_metadata_only_and_never_adopts_inherited_owner(self):
        self.run_fixture({'hook_event_name': 'SessionStart', 'session_id': 'native', 'cwd': '/native/project',
                          'transcript_path': '/native/file', 'source': 'resume', 'prompt': 'secret prompt',
                          'auth': 'secret auth', 'env': {'token': 'secret env'}})
        self.assertEqual([row['method'] for row in self.requests], ['hello', 'terminal.observe'])
        hello = self.requests[0]['params']
        self.assertNotIn('identity', hello)
        self.assertNotIn('extension_token', hello)
        self.assertNotIn('host_context', hello)
        report = self.requests[1]['params']['payload']
        self.assertEqual(report['session'], {'id': 'native', 'cwd': '/native/project', 'file': '/native/file'})
        self.assertEqual(report['root'], 'native-root')
        self.assertNotIn('resource', self.requests[1]['params'])
        self.assertNotIn('secret', json.dumps(report))

    def test_codex_native_start_metadata_uses_its_own_family(self):
        marker = json.loads(self.marker.read_text())
        marker['family'] = 'codex'
        self.marker.write_text(json.dumps(marker))
        self.run_fixture({'hook_event_name': 'SessionStart', 'session_id': 'codex-native', 'cwd': '/private/project',
                          'source': 'fork', 'transcript_path': None}, runtime='codex')
        report = self.requests[-1]['params']['payload']
        self.assertEqual(report['family'], 'codex')
        self.assertEqual(report['session'], {'id': 'codex-native', 'cwd': '/private/project'})

    def test_restore_artifact_report_does_not_copy_unknown_environment_fields(self):
        env = self.env()
        env['VQRO_TIER1_ARTIFACTS'] = json.dumps({'v': 1, 'launch': 'fresh', 'bundle_sha256': 'a' * 64,
                                               'secret': 'never publish'})
        self.run_fixture(env=env)
        proof = self.requests[-1]['params']['payload']['artifacts']
        self.assertEqual(set(proof), {'v', 'launch', 'bundle_sha256'})

    def test_final_encoded_payload_exact_cap_and_one_byte_over(self):
        expected = {'v': 1, 'profile': 'test', 'profile_revision': 1, 'family': 'claude-code',
                    'event': 'start', 'root': 'native-root', 'native_mode': 'not-reported',
                    'writer': {'id': '0' * 32, 'seq': 1}, 'source': 'startup',
                    'session': {'id': 'native', 'cwd': '/', 'file': '/'}}
        encoded = lambda value: len(json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode())
        remaining = 16384 - encoded(expected)
        escaped, odd = divmod(remaining, 2)
        first = min(4094, escaped)
        cwd = '/' + '\\' * first
        file = '/' + '\\' * (escaped - first) + ('a' if odd else '')
        native = {'hook_event_name': 'SessionStart', 'session_id': 'native', 'cwd': cwd,
                  'transcript_path': file, 'source': 'startup'}
        self.run_fixture(native)
        report = self.requests[-1]['params']['payload']
        self.assertEqual(report['event'], 'start')
        self.assertEqual(encoded(report), 16384)
        self.endpoint.unlink()
        self.requests.clear()
        native['transcript_path'] += 'a'
        self.run_fixture(native)
        report = self.requests[-1]['params']['payload']
        self.assertEqual(report['event'], 'unknown')
        self.assertEqual(report['source'], 'native_payload_too_large')
        self.assertIsNone(report['session'])
        self.assertLess(encoded(report), 16384)

    def test_end_reports_only_matching_identity_and_reason(self):
        self.run_fixture({'hook_event_name': 'SessionEnd', 'session_id': 'native', 'reason': 'quit'})
        report = self.requests[-1]['params']['payload']
        self.assertEqual((report['event'], report['session'], report['source']), ('end', {'id': 'native'}, 'quit'))

    def test_native_child_is_not_reported_as_another_root(self):
        self.run_fixture({'hook_event_name': 'SessionStart', 'session_id': 'parent', 'cwd': '/work', 'agent_id': 'child'})
        self.assertEqual(self.requests, [])

    def test_missing_identity_with_valid_context_publishes_unknown_not_old_identity(self):
        self.run_fixture({'hook_event_name': 'SessionStart', 'cwd': '/work'})
        report = self.requests[-1]['params']['payload']
        self.assertEqual((report['event'], report['session'], report['root']), ('unknown', None, 'unknown'))

    def test_no_context_does_not_connect_or_read_even_a_missing_marker(self):
        env = self.env()
        env.pop('VQRO_OBSERVATION_CONTEXT')
        self.marker.unlink()
        self.run_fixture(env=env)
        self.assertEqual(self.requests, [])

    def test_full_tier1_context_does_not_create_a_second_consumer(self):
        env = self.env()
        env['VQRO_AGENT'] = 'r7'
        self.run_fixture(env=env)
        self.assertEqual(self.requests, [])

    def test_private_marker_does_not_decide_activation_consumer_is_authoritative(self):
        data = json.loads(self.marker.read_text())
        data['enabled'] = False
        self.marker.write_text(json.dumps(data))
        self.run_fixture()
        self.assertEqual([row['method'] for row in self.requests], ['hello', 'terminal.observe'])

    def test_marker_is_not_read_even_when_symlinked_to_non_json(self):
        other = self.marker.with_name('outside.json')
        self.marker.rename(other)
        other.write_text('not a profile; must never be read')
        self.marker.symlink_to(other)
        self.run_fixture()
        self.assertEqual([row['method'] for row in self.requests], ['hello', 'terminal.observe'])

    def test_missing_marker_does_not_trigger_any_state_discovery(self):
        self.marker.unlink()
        self.run_fixture()
        self.assertEqual([row['method'] for row in self.requests], ['hello', 'terminal.observe'])

    def test_old_or_partial_hello_cannot_authorize_observation(self):
        self.run_fixture(mode='partial')
        self.assertEqual([row['method'] for row in self.requests], ['hello'])

    def test_unverified_hello_cannot_authorize_observation(self):
        self.run_fixture(mode='unverified')
        self.assertEqual([row['method'] for row in self.requests], ['hello'])

    def test_old_core_ignoring_proof_is_not_success(self):
        self.run_fixture(mode='old-core')
        self.assertEqual([row['method'] for row in self.requests], ['hello'])

    def test_silent_core_does_not_hold_runtime_startup(self):
        elapsed = self.run_fixture(mode='silent')
        self.assertLess(elapsed, 0.2, 'entire caller lifetime, including process load/worker exit')
        self.assertEqual(len(self.requests), 1)

    def test_stalled_stdin_does_not_outlive_frontend_budget(self):
        before = time.monotonic()
        process = subprocess.Popen(self.argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
        try:
            self.assertEqual(process.wait(timeout=1), 0)
            self.assertLess(time.monotonic() - before, 0.2)
            self.assertEqual((process.stdout.read(), process.stderr.read()), (b'', b''))
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()


if __name__ == '__main__':
    unittest.main()
