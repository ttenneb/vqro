"""Pure Pi plugin DTO/state tests; no agent, config, credential, core or model process."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class PiPluginFoundations(unittest.TestCase):
    def test_pure_activation_and_native_state(self):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node is required for the Pi plugin foundations')
        with tempfile.TemporaryDirectory(prefix='vqro-pi-plugin-pure-') as home:
            env = {'HOME': home, 'PATH': os.environ.get('PATH', '')}
            if os.name == 'nt' and 'SystemRoot' in os.environ:
                env['SystemRoot'] = os.environ['SystemRoot']
            result = subprocess.run([node, '--experimental-strip-types', '--no-warnings',
                                     str(Path(__file__).with_name('pi_plugin_foundations.mjs'))],
                                    env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PASS pure Pi plugin activation and native-state foundations', result.stdout)
        self.assertIn('no native qualification', result.stdout)


if __name__ == '__main__':
    unittest.main()
