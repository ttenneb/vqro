"""Testing e2e endpoints do not inherit a long checkout path."""
import ast
import os
from pathlib import Path
import shutil
import socket
import unittest
from unittest.mock import patch

from testing_scratch import scratch_root

REPO = Path(__file__).resolve().parents[1]
LONG_REPO = Path.home() / "Projects/.worktrees/vqro/accounts-e2e-packages-final"
PREFIXES = {"unit": "tu-", "integration": "ti-", "perf": "tp-",
            "finish_gate": "fg-", "rpc": "rpc-", "policy": "tsw-"}
# Source cores, unit controls and nested integration/perf sandboxes.
ENDPOINTS = ("settle/p.sock", "s/p.sock", "r12/candidate/p.sock", "r12/baseline/hc.sock",
             "r12/baseline/state/tmux.sock", "g/i/baseline/p.sock", "p.sock", "h.sock")


class TestingScratch(unittest.TestCase):
    def test_old_checkout_relative_paths_exceed_socket_limit(self):
        old = LONG_REPO / ".run" / "ti-12345678" / "r12/baseline/p.sock"
        self.assertGreater(len(os.fsencode(old)), 103)

    @unittest.skipUnless(os.name == "posix", "Unix socket path regression")
    def test_short_roots_bind_even_with_long_checkout_and_tmpdir(self):
        with patch.dict(os.environ, {"TMPDIR": str(LONG_REPO / ".run")}):
            for prefix in PREFIXES.values():
                root = scratch_root(prefix)
                try:
                    self.assertFalse(root.is_relative_to(LONG_REPO))
                    self.assertEqual(root.stat().st_mode & 0o777, 0o700)
                    for suffix in ENDPOINTS:
                        endpoint = root / suffix
                        self.assertLess(len(os.fsencode(endpoint)), 100, str(endpoint))
                        endpoint.parent.mkdir(parents=True, exist_ok=True)
                        with socket.socket(socket.AF_UNIX) as listener:
                            listener.bind(str(endpoint))
                finally:
                    shutil.rmtree(root)

    def test_all_testing_harnesses_use_short_root(self):
        for name, prefix in PREFIXES.items():
            tree = ast.parse((REPO / f"tests/e2e_testing_{name}.py").read_text())
            calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == "scratch_root"]
            self.assertEqual(len(calls), 1, name)
            self.assertEqual(ast.literal_eval(calls[0].args[0]), prefix)


if __name__ == "__main__":
    unittest.main()
