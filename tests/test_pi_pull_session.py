"""Native session observation through synthetic Pi hooks, with no runtime/model/login."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class PiPullSession(unittest.TestCase):
    def test_native_observations(self):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node is required for Pi plugin API fakes')
        with tempfile.TemporaryDirectory(prefix='vqro-pull-home-') as home:
            env = {'HOME': home, 'PATH': os.environ.get('PATH', '')}
            if os.name == 'nt' and 'SystemRoot' in os.environ:
                env['SystemRoot'] = os.environ['SystemRoot']
            result = subprocess.run(
                [node, '--experimental-strip-types', str(Path(__file__).with_name('pi_pull_session.mjs'))],
                env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PASS Pi native session observations', result.stdout)


if __name__ == '__main__':
    unittest.main()
