"""Namespace command construction only: no native Pi, core, backend or subprocess."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest import mock

import pi_new_real_e2e as base


class EntrypointTests(unittest.TestCase):
    def check_entrypoint(self, script):
        with tempfile.TemporaryDirectory(prefix='pi-entrypoint-') as directory:
            root = Path(directory)
            cli = root/'package/dist/bundle/cli.js'
            cli.parent.mkdir(parents=True)
            cli.write_text('// fake unit fixture, never executed\n')
            (root/'package/package.json').write_text(json.dumps({'version':'1.5.2'}))
            settings = root/'empty.json'; settings.write_text('{}')
            argv = [str(script),'--run','--bin',str(root/'bin'),'--hc','/bin/false',
                    '--pi-cli',str(cli),'--settings',str(settings),'--scratch-parent',str(root/'runs')]
            # Restore the producer's existing class hook after runpy, so discovery
            # of this test cannot affect another producer's later tests.
            with mock.patch.object(sys,'argv',argv), mock.patch.object(base,'Probe',base.Probe), \
                    mock.patch.object(base.subprocess,'run',return_value=mock.Mock(returncode=0)) as run, \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as ended:
                    runpy.run_path(str(script),run_name='__main__')
                self.assertEqual(ended.exception.code,0)
            run.assert_called_once()
            command = run.call_args.args[0]
            self.assertEqual(command[:2],['/usr/bin/unshare','-Urn'])
            self.assertEqual(command[3],str(script.resolve()))
            self.assertIn('--isolated-root',command)
            self.assertIn('--parent-net',command)
            self.assertEqual(set(run.call_args.kwargs['env']),{'HOME','PATH','LANG'})

    def test_notice_producer_reenters_itself_not_the_saved_runtime_producer(self):
        self.check_entrypoint(Path(__file__).with_name('pi_tool_launch_notices_e2e.py'))

    def test_original_saved_runtime_producer_keeps_its_original_entrypoint(self):
        self.check_entrypoint(Path(base.__file__))


if __name__ == '__main__': unittest.main()
