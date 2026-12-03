"""Private fake-peer CLI controls only; no native runtime, login, model or real core."""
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
FEATURES = {'identity_restore': True, 'state': True, 'inbox': True,
            'testing': False, 'accounts': False, 'shared_tasks': False}


def config():
    return {'v': 1, 'runtime': 'codex', 'requested': dict(FEATURES), 'binding': {
        'v': 1, 'kind': 'package', 'profile': 'codex-default', 'profile_revision': 1,
        'package_id': 'vqro.codex', 'asset_revision': 'reviewed-bytes', 'selection': 'installed'}}


def marker(cfg):
    bind = cfg['binding']
    return {'v': 1, 'source': 'installed', 'profile': bind['profile'],
            'revision': bind['profile_revision'], 'package_id': bind['package_id'],
            'asset_revision': bind['asset_revision']}


@unittest.skipUnless(BINARY and os.name == 'posix', 'set VQRO_SESSION_REPORT on POSIX')
class PluginReporter(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / '.run'
        scratch.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='pc-', dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.endpoint = self.root / 's'
        self.requests = []
        self.errors = []
        self.env = {'HOME': str(self.root / 'unavailable-home'), 'PATH': os.environ['PATH'],
                    'VQRO_SOCKET': str(self.endpoint), 'VQRO_OBSERVATION_CONTEXT': 'private-fixture-proof',
                    'VQRO_PRINCIPAL': 'must-not-adopt-owner', 'VQRO_EXTENSION_TOKEN': 'must-not-adopt'}

    def native(self, event='SessionStart'):
        return {'hook_event_name': event, 'session_id': 'native-session', 'cwd': str(self.root),
                'transcript_path': None, 'source': 'startup', 'reason': 'other',
                'prompt': 'PRIVATE_NATIVE_TEXT', 'tool_input': {'secret': 'PRIVATE_NATIVE_TEXT'}}

    def argv(self, cfg):
        return [BINARY, '--plugin-config', json.dumps(cfg, separators=(',', ':'))]

    def fixture(self, *, cfg=None, native=None, mode='ok', env=None):
        cfg = config() if cfg is None else cfg
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(self.endpoint))
        server.listen()
        server.settimeout(.15)
        def serve():
            try:
                connection, _ = server.accept()
                with connection, connection.makefile('rb') as reader:
                    connection.settimeout(.4)
                    publications = 0
                    while True:
                        raw = reader.readline(65537)
                        if not raw:
                            break
                        request = json.loads(raw)
                        self.requests.append(request)
                        if request['method'] == 'hello':
                            binding = {'verified': True, 'resource': 'r1', 'provider': 'backend',
                                       'terminal_incarnation': 'inc', 'context_id': 'ctx', 'epoch': 'ep'}
                            if mode == 'partial':
                                binding.pop('context_id')
                            if mode == 'unverified':
                                binding['verified'] = False
                            result = {'provides': [] if mode == 'old-core' else ['ability/vqro.terminal-observation@1'],
                                      'observation': binding}
                        else:
                            publications += 1
                            if mode == 'slow-second' and publications == 2:
                                time.sleep(.25)
                            if mode == 'drop-first':
                                break
                            result = {'outcome': 'observed', 'seq': publications}
                            if mode == 'refuse-first' and publications == 1:
                                result = {'outcome': 'unknown'}
                            if mode == 'missing-seq':
                                result.pop('seq')
                        connection.sendall((json.dumps({'jsonrpc': '2.0', 'id': request['id'],
                                                       'result': result}) + '\n').encode())
            except (TimeoutError, BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:
                self.errors.append(type(error).__name__)
            finally:
                server.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        before = time.monotonic()
        result = subprocess.run(self.argv(cfg), input=json.dumps(native or self.native()), text=True,
                                capture_output=True, env=self.env if env is None else env, timeout=1)
        elapsed = time.monotonic() - before
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.errors, [])
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        return elapsed

    def inert(self, cfg=None, env=None):
        # No stdin EOF: an inert call must finish before any worker's150ms deadline.
        process = subprocess.Popen(self.argv(config() if cfg is None else cfg), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self.env if env is None else env)
        try:
            process.wait(timeout=.12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            self.fail('inactive CLI waited for stdin/worker deadline')
        stdout, stderr = process.communicate()
        self.assertEqual((process.returncode, stdout, stderr), (0, b'', b''))
        self.assertFalse(self.endpoint.exists())
        self.assertFalse(Path(self.env['HOME']).exists())

    def publications(self):
        return [row['params'] for row in self.requests if row['method'] == 'terminal.observe']

    def test_hand_start_two_lanes_identity_first_no_authority_or_native_text(self):
        self.fixture()
        self.assertEqual([row['method'] for row in self.requests], ['hello', 'terminal.observe', 'terminal.observe'])
        self.assertEqual(self.requests[0]['params'], {'client': 'vqro-session-report',
                                                     'observation_context': 'private-fixture-proof'})
        packets = self.publications()
        self.assertEqual([packet['stream'] for packet in packets], ['agent-session', 'agent-state'])
        self.assertEqual([packet['payload']['writer']['seq'] for packet in packets], [1, 1])
        self.assertNotEqual(packets[0]['packet_id'], packets[1]['packet_id'])
        self.assertNotEqual(packets[0]['payload']['writer']['id'], packets[1]['payload']['writer']['id'])
        for packet in packets:
            self.assertIsNone(packet['payload']['native_version'])
            self.assertEqual(packet['payload']['writer']['ordering'], 'unreported')
            self.assertNotIn('PRIVATE_NATIVE_TEXT', json.dumps(packet))
            self.assertNotIn('must-not-adopt', json.dumps(packet))
        self.assertFalse(Path(self.env['HOME']).exists())

    def test_installed_selection_with_agent_and_launch_is_metadata_only(self):
        cfg = config()
        env = dict(self.env, VQRO_AGENT='r99', VQRO_TIER1_LAUNCH='launch',
                   VQRO_PLUGIN_SELECTION=json.dumps(marker(cfg)))
        self.fixture(cfg=cfg, env=env)
        self.assertEqual(len(self.publications()), 2)

    def test_metadata_only_restore_selection_without_agent(self):
        cfg = config()
        env = dict(self.env, VQRO_TIER1_LAUNCH='restore', VQRO_PLUGIN_SELECTION=json.dumps(marker(cfg)))
        self.fixture(cfg=cfg, env=env)
        self.assertEqual(len(self.publications()), 2)

    def test_state_only_does_not_publish_identity_unknown(self):
        self.fixture(native=self.native('Stop'))
        self.assertEqual([packet['stream'] for packet in self.publications()], ['agent-state'])
        self.assertEqual(self.publications()[0]['payload']['event'], 'Stop')

    def test_state_requested_without_identity(self):
        cfg = config()
        cfg['requested']['identity_restore'] = False
        self.fixture(cfg=cfg)
        self.assertEqual([packet['stream'] for packet in self.publications()], ['agent-state'])

    def test_identity_requested_without_state(self):
        cfg = config()
        cfg['requested']['state'] = False
        self.fixture(cfg=cfg)
        self.assertEqual([packet['stream'] for packet in self.publications()], ['agent-session'])

    def test_missing_context_or_no_selected_metadata_is_inert(self):
        for key in ('VQRO_SOCKET', 'VQRO_OBSERVATION_CONTEXT'):
            env = dict(self.env)
            env.pop(key)
            self.inert(env=env)
        cfg = config()
        cfg['requested']['identity_restore'] = cfg['requested']['state'] = False
        self.inert(cfg)

    def test_absent_marker_on_launch_or_injected_selection_stands_down(self):
        for extra in ({'VQRO_AGENT': 'r1'}, {'VQRO_TIER1_LAUNCH': 'x'},
                      {'VQRO_PLUGIN_SELECTION': json.dumps({'v': 1, 'source': 'injected'})}):
            self.inert(env=dict(self.env, **extra))

    def test_malformed_unknown_mismatch_selection_stands_down(self):
        cfg = config()
        for value in ('{secret', '{}', json.dumps(dict(marker(cfg), revision=2)),
                      json.dumps(dict(marker(cfg), unknown=True)),
                      json.dumps(dict(marker(cfg), source='future'))):
            self.inert(env=dict(self.env, VQRO_PLUGIN_SELECTION=value))

    def test_config_exact_fields_and_six_boolean_requests(self):
        cases = []
        for key in ('v', 'runtime', 'binding', 'requested'):
            cfg = config()
            cfg.pop(key)
            cases.append(cfg)
        for mutate in (lambda cfg: cfg.update(extra='private'),
                       lambda cfg: cfg.update(runtime='pi'),
                       lambda cfg: cfg['binding'].update(profile_revision=2**53),
                       lambda cfg: cfg['binding'].update(profile='bad.profile'),
                       lambda cfg: cfg['binding'].update(package_id='vqro.pi'),
                       lambda cfg: cfg['binding'].update(asset_revision=''),
                       lambda cfg: cfg['binding'].update(selection='injected'),
                       lambda cfg: cfg['requested'].update(state=1),
                       lambda cfg: cfg['requested'].pop('inbox'),
                       lambda cfg: cfg['requested'].update(future=False)):
            cfg = config()
            mutate(cfg)
            cases.append(cfg)
        for cfg in cases:
            self.inert(cfg)

    def test_old_core_incomplete_or_unverified_hello_refuses(self):
        for mode in ('old-core', 'partial', 'unverified'):
            with self.subTest(mode=mode):
                self.fixture(mode=mode)
                self.assertEqual([row['method'] for row in self.requests], ['hello'])
                self.endpoint.unlink()
                self.requests.clear()

    def test_first_ack_unknown_drop_or_missing_seq_never_retries_or_sends_state(self):
        for mode in ('refuse-first', 'drop-first', 'missing-seq'):
            with self.subTest(mode=mode):
                self.fixture(mode=mode)
                self.assertEqual(len(self.publications()), 1)
                self.endpoint.unlink()
                self.requests.clear()

    def test_slow_second_ack_keeps_whole_process_under_200ms(self):
        elapsed = self.fixture(mode='slow-second')
        self.assertEqual(len(self.publications()), 2)
        self.assertLess(elapsed, .200)

    def test_identity_artifact_whitelist_not_state_or_authority(self):
        env = dict(self.env, VQRO_TIER1_ARTIFACTS=json.dumps({
            'v': 1, 'launch': 'native-launch', 'bundle_sha256': 'a' * 64, 'secret': 'PRIVATE'}))
        self.fixture(env=env)
        packets = self.publications()
        self.assertEqual(packets[0]['payload']['artifacts'], {
            'v': 1, 'launch': 'native-launch', 'bundle_sha256': 'a' * 64})
        self.assertNotIn('artifacts', packets[1]['payload'])

    def test_private_denied_home_is_not_an_activation_file_dependency(self):
        home = Path(self.env['HOME'])
        home.mkdir(mode=0o700)
        home.chmod(0)
        try:
            self.fixture()
            self.assertEqual(len(self.publications()), 2)
        finally:
            home.chmod(0o700)

    def test_active_stalled_stdin_is_bounded_by_the_same_process_deadline(self):
        process = subprocess.Popen(self.argv(config()), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=self.env)
        before = time.monotonic()
        try:
            process.wait(timeout=.200)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            self.fail('active reporter exceeded process budget on stalled stdin')
        self.assertLess(time.monotonic() - before, .200)
        stdout, stderr = process.communicate()
        self.assertEqual((process.returncode, stdout, stderr), (0, b'', b''))
        self.assertFalse(self.endpoint.exists())

    def test_invalid_utf8_cli_argument_refuses_without_panicking_or_echo(self):
        result = subprocess.run([os.fsencode(BINARY), b'--plugin-config', b'\xff'],
                                input=b'', capture_output=True, env=self.env, timeout=1)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b'', b''))

    def test_claude_uses_its_native_adapter(self):
        cfg = config()
        cfg['runtime'] = 'claude'
        cfg['binding']['package_id'] = 'vqro.claude-code'
        self.fixture(cfg=cfg)
        self.assertEqual(self.publications()[0]['payload']['family'], 'claude-code')


if __name__ == '__main__':
    unittest.main()
