"""Identity-only Pi observer public API fakes, private wire peer, no real runtime/model/login."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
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

    def qualify_sdk(self, variable, profile, version, cli=False):
        package = os.environ.get(variable)
        if not package:
            self.skipTest('explicit selected native package required: ' + variable)
        with tempfile.TemporaryDirectory(prefix='vqro-observer-native-home-') as home:
            env = {'HOME': home, 'PATH': os.environ.get('PATH', ''), 'NODE_NO_WARNINGS': '1', 'PI_OFFLINE': '1'}
            result = subprocess.run([shutil.which('node'), '--experimental-strip-types',
                                     str(Path(__file__).with_name('pi_session_cli.mjs' if cli else 'pi_session_native.mjs')), package, profile],
                                    env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual((receipt['profile'], receipt['version']), (profile, version))
        self.assertEqual(receipt['platform'], 'macos' if sys.platform == 'darwin' else sys.platform)
        if cli:
            self.assertTrue(receipt['qualified'], receipt)
            self.assertTrue(receipt['lifecycle_qualified'], receipt)
            self.assertEqual(receipt['native_execution'], 'private-native')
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


if __name__ == '__main__':
    unittest.main()
