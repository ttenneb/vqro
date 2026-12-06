"""Identity-only Pi observer public API fakes, private wire peer, no real runtime/model/login."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


@unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'Pi identity observation is qualified only on selected Linux/macOS runners')
class PiSessionObserver(unittest.TestCase):
    def test_private_identity_only_observer(self):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node is required for the Pi observer fixture')
        with tempfile.TemporaryDirectory(prefix='vqro-observer-home-') as home:
            env = {'HOME': home, 'PATH': os.environ.get('PATH', ''), 'NODE_NO_WARNINGS': '1'}
            result = subprocess.run([node, '--experimental-strip-types',
                                     str(Path(__file__).with_name('pi_session_observer.mjs'))],
                                    env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertIn('PASS Pi identity observer', result.stdout)

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('cc'), 'slow-filesystem control needs Linux cc')
    def test_no_filesystem_lifetime(self):
        with tempfile.TemporaryDirectory(prefix='vql-') as home:
            root = Path(home)
            marker = root / 'activation.json'
            marker.write_text(json.dumps(dict(v=1, id='p', revision=1, family='pi', integration='identity-only',
                                             enabled=True, installed_asset_revision='fixture')))
            marker.chmod(0o600)
            library = root / 'slow.so'
            env = {'HOME': home, 'PATH': os.environ.get('PATH', ''), 'NODE_NO_WARNINGS': '1'}
            compiled = subprocess.run([shutil.which('cc'), '-shared', '-fPIC', '-Wall', '-Wextra', '-Werror',
                                       str(Path(__file__).with_name('pi_session_slowfs.c')), '-ldl', '-o', str(library)],
                                      env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            env.update(LD_PRELOAD=str(library), OBSERVER_MARKER=str(marker), OBSERVER_SLOW_OPEN='1')
            began = time.monotonic()
            control = subprocess.run([shutil.which('node'), '-e',
                                      'require("node:fs").closeSync(require("node:fs").openSync(process.env.OBSERVER_MARKER,"r"))'],
                                     env=env, capture_output=True, text=True, timeout=3)
            self.assertEqual(control.returncode, 0, control.stderr)
            self.assertGreaterEqual(time.monotonic() - began, 0.5, 'prove the private 600 ms interposer is active')
            self.assertEqual(control.stderr, 'OBSERVER_OWNED_PATH_OPEN\n')
            for kind in ('startup', 'shutdown'):
                result = subprocess.run([shutil.which('node'), '--experimental-strip-types',
                                         str(Path(__file__).with_name('pi_session_lifetime.mjs')), kind],
                                        env=env, capture_output=True, text=True, timeout=3)
                self.assertEqual(result.returncode, 0, result.stderr)
                # Node startup/exit scheduling is not the observer's product budget.
                # The interposer reports any owned-path open while the callback is armed.
                self.assertEqual(result.stderr, '', (kind, result.stderr))
                receipt = json.loads(result.stdout)
                self.assertLess(receipt['callback_ms'], 200)
                self.assertEqual(receipt['events'], ['start'] if kind == 'startup' else ['start', 'end'])
                self.assertEqual(receipt['native_execution'], 'fixture-only')

    def test_publication_failure_diagnostics(self):
        from pi_session_tui import publication_diagnostics
        installed = Path('/owned/config/extensions/vqro-session.ts')
        native = {'factory_entered_unix_ms': 1000, 'session_start_unix_ms': 1100, 'mode': 'tui'}
        trace = [{'stage': 'connection_accepted', 'elapsed_ms': 120},
                 {'stage': 'hello_received', 'elapsed_ms': 130},
                 {'stage': 'hello_reply_sent', 'elapsed_ms': 131}]
        diagnostic = publication_diagnostics(trace, native, True, b'', installed)
        self.assertEqual(diagnostic['stage'], 'hello_received_without_publication')
        self.assertEqual(diagnostic['audit_extension'], native)
        self.assertTrue(diagnostic['ordinary_extension_loaded'])
        self.assertEqual(diagnostic['cause'], 'not-established')
        self.assertFalse(diagnostic['native_observer_factory_seen'])
        timing = (str(installed) + ' module import: 11ms\n  ' + str(installed) + ' factory: 3ms\n').encode()
        diagnostic = publication_diagnostics([], native, True, timing, installed)
        self.assertEqual(diagnostic['stage'], 'native_observer_factory_seen_without_transport')
        self.assertEqual(diagnostic['native_observer_factory_ms'], 3)
        self.assertEqual(diagnostic['native_observer_module_import_ms'], 11)
        self.assertEqual(publication_diagnostics([], None, False, b'', installed)['stage'],
                         'no_native_start_audit_or_transport')
        trace.append({'stage': 'publication_received', 'elapsed_ms': 140})
        self.assertEqual(publication_diagnostics(trace, native, True, b'', installed)['stage'], 'publication_received')

    def qualify_sdk(self, variable, profile, version, cli=False, tui=False, exact_session=False):
        package = os.environ.get(variable)
        if not package:
            self.skipTest('explicit selected native package required: ' + variable)
        with tempfile.TemporaryDirectory(prefix='vqro-observer-native-home-') as home:
            env = {'HOME': home, 'PATH': os.environ.get('PATH', ''), 'NODE_NO_WARNINGS': '1', 'PI_OFFLINE': '1'}
            if tui:
                argv = [sys.executable, str(Path(__file__).with_name('pi_session_tui.py')), package, profile]
                if exact_session:
                    argv.append('--exact-session')
            else:
                argv = [shutil.which('node'), '--experimental-strip-types',
                        str(Path(__file__).with_name('pi_session_cli.mjs' if cli else 'pi_session_native.mjs')), package, profile]
            result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=90 if tui else 20)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual((receipt['profile'], receipt['version']), (profile, version))
        self.assertEqual(receipt['platform'], 'macos' if sys.platform == 'darwin' else sys.platform)
        if cli or tui:
            self.assertTrue(receipt['qualified'], receipt)
            self.assertEqual(receipt['lifecycle_qualified'], not exact_session, receipt)
            self.assertEqual(receipt['native_mode'], 'tui' if tui else 'rpc')
            self.assertEqual(receipt['native_execution'], 'private-native')
            if tui:
                self.assertEqual(receipt['qualification_status'], 'qualified')
                self.assertTrue(receipt['autoload_start_qualified'])
                self.assertTrue(receipt['start_end_qualified'])
                self.assertEqual(receipt['transitions_qualified'], not exact_session)
                self.assertEqual(receipt['model_turns'], 0)
                self.assertFalse(receipt['model_configuration_supplied'])
                self.assertEqual(receipt['exit_code'], 0)
                self.assertEqual(receipt['native_context']['mode'], 'tui')
                if exact_session:
                    self.assertTrue(receipt['saved_session_idle_resume_qualified'])
                    self.assertTrue(receipt['ordinary_extension_loaded'])
                    self.assertEqual(receipt['actual_start_native'], receipt['expected_native'])
                    self.assertEqual(receipt['actual_end_native'], receipt['expected_native'])
                    self.assertEqual(receipt['qualification_scope'], 'saved-session-idle-resume')
                    self.assertEqual(receipt['tested_events'], ['saved-session-start', 'normal-quit'])
                    self.assertIn('--session', receipt['native_argv'])
                    for option in ('-e', '--extension', '--no-extensions', '--session-dir'):
                        self.assertNotIn(option, receipt['native_argv'])
                else:
                    self.assertEqual(receipt['tested_events'], ['start', 'new', 'resume', 'fork', 'reload', 'normal-quit'])
            else:
                self.assertTrue(receipt['idle_without_model_turn'])
                self.assertTrue(receipt['quit_end_delivered'])
                self.assertTrue(receipt['all_transitions_delivered'])
        else:
            self.assertFalse(receipt['lifecycle_qualified'])
            self.assertEqual(receipt['native_execution'], 'fixture-only')
            self.assertTrue(receipt['passed'])
            self.assertEqual(receipt['packets'], 10)

    def test_explicit_pi_sdk_qualification(self):
        self.qualify_sdk('VQRO_OBSERVER_PI_PACKAGE', 'pi', '0.87.0')

    def test_explicit_pi1_sdk_qualification(self):
        self.qualify_sdk('VQRO_OBSERVER_PI1_PACKAGE', 'pi1', '1.5.2')

    def test_explicit_pi_cli_qualification(self):
        self.qualify_sdk('VQRO_OBSERVER_PI_PACKAGE', 'pi', '0.87.0', cli=True)

    def test_explicit_pi1_cli_qualification(self):
        self.qualify_sdk('VQRO_OBSERVER_PI1_PACKAGE', 'pi1', '1.5.2', cli=True)

    def test_explicit_pi_tui_qualification(self):
        self.qualify_sdk('VQRO_OBSERVER_PI_PACKAGE', 'pi', '0.87.0', tui=True)

    def test_explicit_pi1_tui_qualification(self):
        self.qualify_sdk('VQRO_OBSERVER_PI1_PACKAGE', 'pi1', '1.5.2', tui=True)

    def test_explicit_pi_exact_session_tui(self):
        self.qualify_sdk('VQRO_OBSERVER_PI_PACKAGE', 'pi', '0.87.0', tui=True, exact_session=True)

    def test_explicit_pi1_exact_session_tui(self):
        self.qualify_sdk('VQRO_OBSERVER_PI1_PACKAGE', 'pi1', '1.5.2', tui=True, exact_session=True)


if __name__ == '__main__':
    unittest.main()
