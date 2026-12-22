"""The full close-confirm probe cannot skip a HOME-installed or missing required Bun."""
import argparse
import contextlib
import io
import os
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import e2e_close_confirm as close


@unittest.skipUnless(sys.platform == 'linux', 'close-confirm harness requires Linux')
class CloseConfirmRuntime(unittest.TestCase):
    def run_preflight(self, *, installed, required):
        with tempfile.TemporaryDirectory(prefix='close-runtime-') as directory:
            root = Path(directory)
            home = root / 'home'
            source = root / 'repo/extensions/clients/opentui'
            modules = root / 'deps/node_modules'
            (modules / '@opentui').mkdir(parents=True)
            source.mkdir(parents=True)
            for name in ('package.json', 'bun.lock'):
                (source / name).write_text('synthetic matched dependency metadata')
                (modules.parent / name).write_bytes((source / name).read_bytes())
            bun = home / '.local/bin/bun'
            if installed:
                bun.parent.mkdir(parents=True)
                bun.write_text('#!/bin/sh\nexit 0\n')
                bun.chmod(0o755)
            args = argparse.Namespace(target=root / 'target', client='opentui', modules=modules,
                                      require_opentui=required)
            made = []
            def fixture(args):
                test = SimpleNamespace(root=args.isolated_root, log=[], run=mock.Mock(), cleanup=mock.Mock())
                made.append(test)
                return test
            output = io.StringIO()
            exists = Path.exists
            with mock.patch.dict(os.environ, {'HOME': str(home), 'PATH': '/usr/bin:/bin'}, clear=True), \
                    mock.patch.object(Path, 'exists', autospec=True,
                                      side_effect=lambda path: path == Path('/usr/bin/tmux') or exists(path)), \
                    mock.patch('shutil.which', return_value=None), \
                    mock.patch.object(close.base, 'REPO', root / 'repo'), \
                    mock.patch.object(close.sys, 'platform', 'linux'), \
                    mock.patch.object(argparse.ArgumentParser, 'parse_args', return_value=args), \
                    mock.patch.object(close, 'CloseE2E', side_effect=fixture), contextlib.redirect_stdout(output):
                code = close.main()
            return code, args, made, output.getvalue(), bun

    def test_clean_path_finds_home_bun_and_runs_required_probe(self):
        code, args, made, output, bun = self.run_preflight(installed=True, required=True)
        self.assertEqual(code, 0, output)
        self.assertEqual(Path(args.bun), bun.resolve())
        self.assertEqual(len(made), 1)
        made[0].run.assert_called_once()
        made[0].cleanup.assert_called_once()

    def test_required_probe_fails_when_bun_is_absent_everywhere(self):
        code, _, made, output, _ = self.run_preflight(installed=False, required=True)
        self.assertEqual(code, 1, output)
        self.assertIn('FAIL', output)
        self.assertEqual(made, [])

    def test_optional_probe_still_reports_a_skip_without_bun(self):
        code, _, made, output, _ = self.run_preflight(installed=False, required=False)
        self.assertEqual(code, 77, output)
        self.assertIn('SKIP', output)
        self.assertEqual(made, [])

    def test_full_gate_requires_opentui_close_probe(self):
        source = (Path(__file__).resolve().parents[1] / 'scripts/check.sh').read_text()
        step = source.split('step e2e-close-confirm-opentui', 1)[1].split('step ', 1)[0]
        self.assertIn('--require-opentui', step)
