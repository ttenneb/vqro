"""Pure Pi plugin DTO/state tests; no agent, config, credential, core or model process."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class PiPluginFoundations(unittest.TestCase):
    def run_driver(self, name, expected):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node is required for the Pi plugin foundations')
        with tempfile.TemporaryDirectory(prefix='vqro-pi-plugin-pure-') as home:
            env = {'HOME': home, 'PATH': os.environ.get('PATH', '')}
            if os.name == 'nt' and 'SystemRoot' in os.environ:
                env['SystemRoot'] = os.environ['SystemRoot']
            result = subprocess.run([node, '--experimental-strip-types', '--no-warnings',
                                     str(Path(__file__).with_name(name))],
                                    env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(expected, result.stdout)

    def test_pure_activation_and_native_state(self):
        self.run_driver('pi_plugin_foundations.mjs', 'PASS pure Pi plugin activation and native-state foundations')

    def test_stream_scoped_metadata_planning(self):
        self.run_driver('pi_plugin_metadata.mjs', 'PASS pure Pi stream-scoped metadata planning')

    def test_package_pull_metadata_writers(self):
        self.run_driver('pi_plugin_pull_writers.mjs', 'PASS Pi package pull metadata-writer isolation')

    def test_explicit_testing_context_registration(self):
        self.run_driver('pi_plugin_testing_context.mjs', 'PASS explicit Pi testing context registration')

    def test_inert_native_entry_template(self):
        self.run_driver('pi_plugin_entry.mjs', 'PASS inert Pi entry template controls')

    @unittest.skipUnless(os.name == 'posix', 'private Unix peer fixture, not Windows native qualification')
    def test_private_metadata_wire(self):
        self.run_driver('pi_plugin_wire.mjs', 'PASS private Pi metadata wire controls')


if __name__ == '__main__':
    unittest.main()
