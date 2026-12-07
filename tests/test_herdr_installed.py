"""Installed herdr extension: native CLI/command-selection guards only.

No inventory, stream, terminal, real herdr-core or Herdr application qualification.
The Unit runner supplies the resolved declared executable, never a guessed live core.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class HerdrCommandGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        program = os.environ.get('VQRO_TEST_PROGRAM')
        if not program and not os.environ.get('VQRO_TEST_EXTENSIONS_DIR'):
            raise unittest.SkipTest('installed native suite requires the Unit runner executable selector')
        if not program or not Path(program).is_absolute() or not Path(program).is_file():
            raise AssertionError('installed herdr extension executable was not supplied by the Unit runner')
        cls.program = program

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='vq-hu-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root/'runtime').mkdir(mode=0o700)
        # Never inherit a real endpoint/session, extension lifetime, hc selection or HOME.
        self.env = {'HOME': str(self.root), 'PATH': os.defpath,
                    'XDG_RUNTIME_DIR': str(self.root/'runtime'),
                    'HC_SOCKET': str(self.root/'no-hc.sock'), 'HC_SESSION': 'installed-unit-private',
                    'VQRO_SOCKET': str(self.root/'no-vqro.sock'), 'VQRO_STATE_DIR': str(self.root/'state'),
                    'VQRO_HERDR': json.dumps([str(self.root/'never-start-backend')])}

    def run_program(self, *args, command=None):
        env = dict(self.env)
        if command is not None:
            env['VQRO_HERDR'] = command
        return subprocess.run([self.program, *args], env=env, cwd=self.root,
                              capture_output=True, text=True, timeout=5)

    def refused(self, diagnostic, *args, command=None):
        result = self.run_program(*args, command=command)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertIn(diagnostic, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertFalse((self.root/'no-hc.sock').exists())
        self.assertFalse((self.root/'no-vqro.sock').exists())

    def test_help_is_offline_and_describes_literal_arguments(self):
        result = self.run_program('--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('vqro-herdr', result.stdout)
        self.assertIn('--hc-arg', result.stdout)
        self.assertIn('no shell parsing', result.stdout)
        self.assertEqual(result.stderr, '')

    def test_unknown_option_and_missing_values_refuse_before_connect(self):
        self.refused('unknown argument --unit-invalid-option', '--unit-invalid-option')
        for flag in ('--hc', '--hc-arg', '--name', '--session'):
            with self.subTest(flag=flag):
                self.refused(flag+' needs a value', flag)

    def test_hc_arg_requires_explicit_hc_program(self):
        self.refused('--hc-arg requires --hc', '--hc-arg', 'literal argument with spaces')

    def test_invalid_backend_command_never_falls_back_to_hc(self):
        for command in ('[]', '[""]', '["ok", ""]', '["bad\\u0000arg"]'):
            with self.subTest(command=command):
                self.refused('VQRO_HERDR', command=command)
        self.refused('VQRO_HERDR must be JSON argv', command='[invalid-json')


if __name__ == '__main__':
    unittest.main()
