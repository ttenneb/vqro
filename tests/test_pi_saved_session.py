"""Synthetic read-only native observation tests; no Pi/core/network/model processes."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest


class SavedSessionTests(unittest.TestCase):
    def test_native_bounded_membership_and_latched_fence(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        env = {key: value for key, value in os.environ.items() if not key.startswith(('HERDR_', 'VQRO_'))}
        result = subprocess.run([node, str(Path(__file__).with_name('pi_saved_session.mjs'))],
                                capture_output=True, text=True, timeout=15, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
