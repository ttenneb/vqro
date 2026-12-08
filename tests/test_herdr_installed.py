"""Installed herdr extension: native guards and private simulated protocol contracts.

No real herdr-core, shell/terminal, model or Herdr application qualification.
The Unit runner supplies the resolved declared executable, never a guessed live core.
"""
import base64
import json
import os
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class HerdrInstalledCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        program = os.environ.get('VQRO_TEST_PROGRAM')
        if not program and not os.environ.get('VQRO_TEST_EXTENSIONS_DIR'):
            raise unittest.SkipTest('installed native suite requires the Unit runner executable selector')
        if not program or not Path(program).is_absolute() or not Path(program).is_file():
            raise AssertionError('installed herdr extension executable was not supplied by the Unit runner')
        cls.program = program

    def setUp(self):
        from herdr_core_peer import suite_arena, checked_socket_path
        self.temporary = suite_arena()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root/'runtime').mkdir(mode=0o700)
        # Never inherit a real endpoint/session, extension lifetime, hc selection or HOME.
        hc = checked_socket_path(self.root, 'h') if os.name == 'posix' else self.root/'h'
        core = checked_socket_path(self.root, 'v') if os.name == 'posix' else self.root/'v'
        self.env = {'HOME': str(self.root), 'PATH': os.defpath,
                    'XDG_RUNTIME_DIR': str(self.root/'runtime'),
                    'HC_SOCKET': str(hc), 'HC_SESSION': 'installed-unit-private',
                    'VQRO_SOCKET': str(core), 'VQRO_STATE_DIR': str(self.root/'state'),
                    'VQRO_HERDR': json.dumps([str(self.root/'never-start-backend')])}

    def run_program(self, *args, command=None):
        env = dict(self.env)
        if command is not None:
            env['VQRO_HERDR'] = command
        return subprocess.run([self.program, *args], env=env, cwd=self.root,
                              capture_output=True, text=True, timeout=5)

    def refused(self, diagnostic, *args, command=None):
        result = self.run_program(*args, command=command)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertIn(diagnostic, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertFalse(Path(self.env['HC_SOCKET']).exists())
        self.assertFalse(Path(self.env['VQRO_SOCKET']).exists())


class HerdrCommandGuards(HerdrInstalledCase):
    def test_help_is_offline_and_describes_literal_arguments(self):
        result = self.run_program('--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('vqro-herdr', result.stdout)
        self.assertIn('--hc-arg', result.stdout)
        self.assertIn('no shell parsing', result.stdout)
        self.assertEqual(result.stderr, '')

    def test_unknown_option_and_missing_values_refuse_before_connect(self):
        self.refused('unknown argument --unit-invalid-option', '--unit-invalid-option')
        for flag in ('--hc', '--hc-arg', '--name', '--session'):
            with self.subTest(flag=flag):
                self.refused(flag+' needs a value', flag)

    def test_hc_arg_requires_explicit_hc_program(self):
        self.refused('--hc-arg requires --hc', '--hc-arg', 'literal argument with spaces')

    def test_invalid_backend_command_never_falls_back_to_hc(self):
        for command in ('[]', '[""]', '["ok", ""]', '["bad\\u0000arg"]'):
            with self.subTest(command=command):
                self.refused('VQRO_HERDR', command=command)
        self.refused('VQRO_HERDR must be JSON argv', command='[invalid-json')


@unittest.skipUnless(os.name == 'posix' and hasattr(socket, 'AF_UNIX'), 'private Unix peer requires POSIX; no native Windows protocol claim')
class HerdrProtocolContracts(HerdrInstalledCase):
    def test_registration_inventory_literal_stream_and_kill_reply_without_event(self):
        from herdr_core_peer import CorePeer, stop_owned_group
        # Keep the private endpoint short on macOS as well as Linux.
        self.env['VQRO_SOCKET'] = str(self.root/'v')
        peer = CorePeer(self.root/'v')
        self.addCleanup(peer.close)
        stderr = tempfile.TemporaryFile(dir=self.root)
        self.addCleanup(stderr.close)
        (self.root/'state').mkdir(mode=0o700)
        backend = Path(__file__).with_name('herdr_backend_fixture.py')
        process = subprocess.Popen([self.program, '--hc', sys.executable, '--hc-arg', str(backend),
                                    '--name', 'herdr-unit'],
                                   env=dict(self.env, VQRO_EXTENSION_LIFETIME='stdin'), cwd=self.root,
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=stderr, start_new_session=True)
        # Also closes the native stdin lifetime; group teardown is independent
        # of whether its leader has already exited or exits promptly after TERM.
        self.addCleanup(stop_owned_group, process)
        peer.accept()
        probe = peer.read()
        self.assertEqual(probe['method'], 'hello')
        self.assertEqual(probe['params']['client'], 'vqro-herdr-probe')
        peer.reply(probe, {'epoch': 'private-unit-core', 'state_dir': str(self.root/'state')})
        peer.disconnect()
        peer.accept()
        hello = peer.read()
        self.assertEqual(hello['method'], 'hello')
        peer.reply(hello, {})
        register = peer.read()
        self.assertEqual(register['method'], 'provider.register')
        self.assertEqual(register['params']['name'], 'herdr-unit')
        self.assertEqual(register['params']['instance'], 'kill-fixture')
        capabilities = register['params']['capabilities']
        self.assertIn('terminal.kill', capabilities)
        self.assertTrue(capabilities['terminal.input']['stream'])
        peer.reply(register, {'provider': 'herdr-unit', 'generation': 5,
                             'limits': {'stream_window_bytes': 65536, 'max_record_bytes': 1048576}})
        sync = peer.read()
        self.assertEqual(sync['method'], 'provider.sync')
        self.assertTrue(sync['params']['final'])
        resources = sync['params']['resources']
        self.assertEqual(len(resources), 1)
        facts = resources[0]
        self.assertEqual((facts['ref'], facts['kind'], facts['state'], facts['argv']), ('t1', 'terminal', 'live', ['sh']))
        self.assertTrue(facts['incarnation'])
        self.assertNotEqual(facts['files_shared']['state'], 'yes', 'fixture does not attest real filesystem sharing')
        peer.reply(sync, {})
        selected = {'generation': 5, 'ref': facts['ref'], 'incarnation': facts['incarnation']}
        peer.send({'jsonrpc': '2.0', 'id': 101, 'method': 'stream.open', 'params': dict(selected,
                   stream=1, cols=80, rows=24, history_lines=0, window_bytes=65536)})
        opened = peer.until(lambda item: item.get('id') == 101)
        self.assertEqual(opened['result']['initial'], 'none')
        payload = b'installed-unit\x00\xff\r\n'
        peer.send({'jsonrpc': '2.0', 'method': 'stream.input', 'params': {'generation': 5, 'stream': 1,
                   'data': base64.b64encode(payload).decode()}})
        echoed = peer.until(lambda item: item.get('method') == 'stream.data')
        self.assertEqual(echoed['params']['stream'], 1)
        self.assertEqual(echoed['params']['offset'], 0)
        self.assertEqual(base64.b64decode(echoed['params']['data'], validate=True), payload)
        peer.send({'jsonrpc': '2.0', 'id': 102, 'method': 'effect.invoke', 'params': dict(selected,
                   effect='unit-kill-once', op='terminal.kill', args={}, deadline_ms=10000)})
        killed = peer.until(lambda item: item.get('id') == 102)
        self.assertEqual(killed['result']['outcome'], 'observed')
        finished = killed['result']['data']['facts']
        self.assertEqual((finished['ref'], finished['incarnation'], finished['state']),
                         ('t1', facts['incarnation'], 'finished'))
        self.assertEqual(finished['exit'], {'reason': 'killed', 'exit_code': None, 'signal': 'SIGKILL'})
        # An adapter update can race the explicit kill-reply publication. Match the
        # publication of THESE returned facts, not the first update for this terminal.
        upsert = peer.until(lambda item: item.get('method') == 'resource.upsert'
                            and item.get('params', {}).get('facts') == finished)
        self.assertEqual(upsert['params']['facts'], finished)


if __name__ == '__main__':
    unittest.main()
