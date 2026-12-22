"""Canonical model-free fixture mirrors the explicitly requested managed native status."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from python_interpreter import python

ROOT = Path(__file__).resolve().parents[1]

class FakeManagedSavedSession(unittest.TestCase):
    def run_native(self, managed, commands=None):
        with tempfile.TemporaryDirectory() as root:
            argv = [python(), str(ROOT/'tests/fixtures/fake_pi.py'), '--bridge-e2e']
            if managed:
                argv += ['-e', str(ROOT/'extensions/pi_accounts/index.mjs')]
            records = commands or [{'id':'state','type':'get_state'}]
            result = subprocess.run(argv, input=''.join(json.dumps(row)+'\n' for row in records), text=True,
                capture_output=True, timeout=4, cwd=root,
                env={'HOME':root,'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
            self.assertEqual(result.returncode, 0, result.stderr)
            return [json.loads(line) for line in result.stdout.splitlines()]

    def test_managed_no_saved_file_is_positive_native_observation_before_rpc_readiness(self):
        rows = self.run_native(True)
        statuses = [row for row in rows if row.get('statusKey') == 'vqro.saved-session.v1']
        self.assertEqual(len(statuses), 1)
        self.assertEqual(json.loads(statuses[0]['statusText']), {'v':1,'session':'fixture-1','file':None,
            'state':'current','reason':'not_saved','saved_sample':None})
        reply = next(row for row in rows if row.get('id') == 'state')
        self.assertLess(rows.index(statuses[0]), rows.index(reply))
        self.assertNotIn('sessionFile', reply['data'], 'fixture never claims a native persisted file')

    def test_unmanaged_fixture_does_not_invent_the_managed_extension(self):
        self.assertFalse(any(row.get('statusKey') == 'vqro.saved-session.v1' for row in self.run_native(False)))

    def test_new_session_status_follows_the_actual_fixture_session_binding(self):
        rows = self.run_native(True, [{'id':'one','type':'get_state'}, {'id':'new','type':'new_session'},
                                      {'id':'two','type':'get_state'}])
        values = [json.loads(row['statusText']) for row in rows if row.get('statusKey') == 'vqro.saved-session.v1']
        self.assertEqual([value['session'] for value in values], ['fixture-1','fixture-2'])

if __name__ == '__main__': unittest.main()
