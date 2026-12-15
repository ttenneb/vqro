"""Development-only real private version-query process control; never shipped.

The installed suite mocks process/selector effects. This keeps the original
private executable control without granting installed Unit a process effect.
"""
import os
from pathlib import Path
import sys
import unittest

import test_agent_integrations as fixtures


@unittest.skipUnless(os.name == 'posix', 'native version query is POSIX-only')
class PrivateVersionQuery(unittest.TestCase):
    setUp = fixtures.SettingsProfiles.setUp

    def test_selected_private_version_runner_is_bounded_and_clears_session_environment(self):
        from agent_integrations_assets import Assets, Unsupported
        runner = self.home / 'version.py'
        runner.write_text('import os,sys\nassert not any(k.startswith("HERDR_") or k.startswith("VQRO_") for k in os.environ)\nprint("fixture-version")\n')
        value = dict(self.app.values()[0], executable_argv=[sys.executable, str(runner)],
                     _version_query_argv=[sys.executable, str(runner), '--version'])
        self.assertEqual(Assets._version(value, self.home), 'fixture-version')
        runner.write_text('print("x"*5000)\n')
        with self.assertRaises(Unsupported): Assets._version(value, self.home)
        runner.write_text('import sys\nprint("private error",file=sys.stderr)\n')
        with self.assertRaises(Unsupported): Assets._version(value, self.home)


if __name__ == '__main__':
    unittest.main()
