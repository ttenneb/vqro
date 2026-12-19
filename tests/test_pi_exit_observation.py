"""Structural guard for bridge ownership/budget; runtime behavior is in pi_bridge_exit.rs."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'src/bin/vqro-bridge-pi'

class ExitObservation(unittest.TestCase):
    def test_no_independent_bridge_eof_grace_or_drain_deadline(self):
        main = (ROOT / 'main.rs').read_text()
        shutdown = (ROOT / 'termination.rs').read_text()
        self.assertNotIn('Duration::from_millis(100)', main + shutdown)
        self.assertNotIn('Duration::from_secs(1)', shutdown)
        self.assertNotIn('child.wait(', shutdown)  # the separate --version child legitimately has its own waiter
    def test_one_joint_observation_within_the_existing_overall_shutdown_bound(self):
        shutdown = ''.join((ROOT / 'termination.rs').read_text().split())
        self.assertIn('tokio::join!(native.exited(),native.drained())', shutdown)
        self.assertEqual(shutdown.count('tokio::time::timeout('), 1)
        self.assertIn('Duration::from_secs(2)', shutdown)

if __name__ == '__main__': unittest.main()
