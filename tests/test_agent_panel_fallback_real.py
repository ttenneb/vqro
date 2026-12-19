"""Run the real private-core paused-pane fallback check inside the ordinary Python suite.

agent_panel_fallback.py existed only as a standalone script, so no gate ran it, and the live
crash at 92e72e15 (a fallback row the real core refused) slipped through. This wires it in."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_panel_fallback  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipIf(sys.platform == 'win32', 'the private core fixture uses Unix-domain endpoints')
class RealCorePausedFallbackTests(unittest.TestCase):
    def test_restart_reconstructs_paused_fallback_that_the_real_core_accepts(self):
        binary = Path(os.environ.get('CARGO_TARGET_DIR', ROOT / 'target')) / 'debug' / 'vqro'
        if not binary.is_file():
            self.skipTest('build vqro before running the real private-core fallback check')
        with tempfile.TemporaryDirectory(prefix='vapf-') as directory:
            agent_panel_fallback.run(binary.resolve(), Path(directory).resolve())


if __name__ == '__main__':
    unittest.main()
