"""The lightweight audit never executes source and must fail the gate on findings."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/check_undefined_names.py'
SPEC = importlib.util.spec_from_file_location('undefined_name_audit', SCRIPT)
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


class UndefinedNameScanTests(unittest.TestCase):
    def test_missing_imports_are_found_inside_callbacks(self):
        source = 'def load():\n    return Assets(Path(__file__).parent), CoordinationError("x")\n'
        self.assertEqual(AUDIT.undefined_names(source, 'fixture.py'),
                         [(2, 'Assets'), (2, 'CoordinationError'), (2, 'Path')])

    def test_import_aliases_parameters_targets_and_exception_names_are_bindings(self):
        source = ('import os.path\nfrom pathlib import Path as P\n'
                  'def f(value):\n    try:\n        a, b = value\n'
                  '    except ValueError as error:\n        return str(error)\n'
                  '    return os.path.join(str(P(a)), b)\n')
        self.assertEqual(AUDIT.undefined_names(source, 'fixture.py'), [])

    def test_pattern_bindings_and_standard_module_attributes(self):
        source = ('match {}:\n    case {"x": item, **rest}:\n        print(item, rest, __package__)\n'
                  '    case [first, *others]:\n        print(first, others, __spec__)\n')
        self.assertEqual(AUDIT.undefined_names(source, 'fixture.py'), [])

    def test_star_import_limit_is_explicit(self):
        self.assertEqual(AUDIT.undefined_names('from example import *\nprint(dynamic)\n', 'fixture.py'), [])
        self.assertIn('does not', AUDIT.__doc__.lower())

    def run_fixture(self, source):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.py'
            path.write_text(source, encoding='utf-8')
            return subprocess.run([sys.executable, '-I', str(SCRIPT), str(path)],
                                  capture_output=True, text=True, check=False)

    def test_cli_fails_without_executing_extension_code(self):
        result = self.run_fixture('raise RuntimeError("must not execute")\nprint(missing_import)\n')
        self.assertEqual(result.returncode, 1)
        self.assertIn('undefined name missing_import', result.stdout)
        self.assertNotIn('RuntimeError', result.stderr)

    def test_cli_passes_clean_source_and_fails_unparseable_source(self):
        self.assertEqual(self.run_fixture('import pathlib\nprint(pathlib.Path(__file__))\n').returncode, 0)
        broken = self.run_fixture('def invalid(:\n')
        self.assertEqual(broken.returncode, 1)
        self.assertIn('cannot scan', broken.stderr)

    def test_quick_gate_runs_before_expensive_build(self):
        check = (ROOT / 'scripts/check.sh').read_text(encoding='utf-8')
        step = 'step undefined-names "${CLEAN[@]}" python3 scripts/check_undefined_names.py'
        self.assertTrue(step in check, 'quick must register the undefined-name check')
        self.assertLess(check.index(step), check.index('step build-zero-warnings'))


if __name__ == '__main__':
    unittest.main()
