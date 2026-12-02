"""Functional fake-team harness guard checks; no runtime/model/measurement launch."""
import ast
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TeamHarnessTests(unittest.TestCase):
    def test_explicit_probe_help_never_requires_or_contacts_a_default_core(self):
        env = {"HOME": os.environ["HOME"], "PATH": os.environ["PATH"]}
        path = ROOT / "scripts/probes/tasking_team.py"
        for args, code in ((["--help"], 0), ([], 2)):
            result = subprocess.run([sys.executable, str(path), *args], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        self.assertIn("--core", result.stderr)

    def test_fake_runtime_declares_only_its_explicit_effect_and_no_task_writer(self):
        path = ROOT / "tests/fixtures/tasking_runtime.py"
        tree = ast.parse(path.read_text())
        effect_names = [call.args[0].value for call in ast.walk(tree) if isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute) and call.func.attr == "effect" and call.args]
        self.assertEqual(effect_names, ["agent.send"])
        literals = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        self.assertFalse(any(value.startswith("tasking.") for value in literals))
        self.assertNotIn("resource.spawn", literals)
        self.assertNotIn("terminal.input", literals)


if __name__ == "__main__":
    unittest.main()
