"""Canonical model-free fixture mirrors the explicitly requested managed native status."""
import hashlib
import json
from pathlib import Path
import select
import subprocess
import types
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

    def saved_account_fixture(self, root):
        from pi_account_cutover_e2e import AccountAuto
        session = root/'saved.jsonl'
        session.write_text(json.dumps({'type':'session','version':3,
            'id':'00000000-0000-4000-8000-000000000193','cwd':str(root)})+'\n')
        program = AccountAuto.native_fixture(types.SimpleNamespace(root=root), session)
        return session, [python(), str(program), '--session', str(session),
            '--vqro-account', json.dumps({'native_provider':'fixture-alias'}),
            '-e', str(ROOT/'extensions/pi_accounts/index.mjs')]

    def test_account_specialization_reports_its_actual_saved_binding_and_sample(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); session, argv = self.saved_account_fixture(root)
            run = subprocess.run(argv, input=json.dumps({'id':'state','type':'get_state'})+'\n',
                text=True, capture_output=True, timeout=4, cwd=root,
                env={'HOME':directory,'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
            self.assertEqual(run.returncode, 0, run.stderr)
            rows = [json.loads(line) for line in run.stdout.splitlines()]
            native = next(row['data'] for row in rows if row.get('id')=='state')
            status = next(json.loads(row['statusText']) for row in rows if row.get('statusKey')=='vqro.saved-session.v1')
            self.assertEqual(status['session'], native['sessionId'], 'status must not retain fixture-1 after specialization')
            self.assertEqual(status['file'], native['sessionFile'])
            data = session.read_bytes(); expected = hashlib.sha256(str(len(data)).encode()+b'\n'+data[:4096]+data[-512*1024:]).hexdigest()
            self.assertEqual(status['state'], 'current')
            self.assertEqual(status['saved_sample'], {'bytes':len(data),'digest':expected})

    def test_changed_or_invalid_saved_header_never_invents_positive_readiness(self):
        for header in ('[]\n', json.dumps({'type':'session','version':3,'id':'different-session'})+'\n'):
            with self.subTest(header=header), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); session, argv = self.saved_account_fixture(root)
                process = subprocess.Popen(argv+['--ready-event'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,cwd=root,bufsize=0,
                    env={'HOME':directory,'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
                def read():
                    self.assertTrue(select.select([process.stdout],[],[],2)[0], 'fixture record deadline')
                    return json.loads(process.stdout.readline())
                try:
                    self.assertEqual(read()['type'],'test_ready')
                    session.write_text(header)
                    process.stdin.write((json.dumps({'id':'state','type':'get_state'})+'\n').encode());process.stdin.flush()
                    value = json.loads(read()['statusText'])
                    self.assertEqual(value['state'],'unconfirmed')
                    self.assertIsNone(value['saved_sample'])
                    self.assertEqual(read()['id'],'state','metadata remains available without inventing readiness')
                finally:
                    process.stdin.close()
                    try:process.wait(timeout=2)
                    except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)
                    process.stdout.close();process.stderr.close()

    def test_fixture_gate_withholds_positive_but_not_metadata_then_releases_exact_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); session, argv = self.saved_account_fixture(root); gate = root/'positive-ready'
            process = subprocess.Popen(argv+['--saved-status-gate',str(gate)], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=root, bufsize=0,
                env={'HOME':directory,'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
            def read():
                self.assertTrue(select.select([process.stdout],[],[],2)[0], 'fixture record deadline')
                return json.loads(process.stdout.readline())
            try:
                process.stdin.write((json.dumps({'id':'state','type':'get_state'})+'\n').encode()); process.stdin.flush()
                rows = []
                while not any(row.get('id')=='state' for row in rows): rows.append(read())
                statuses = [json.loads(row['statusText']) for row in rows if row.get('statusKey')=='vqro.saved-session.v1']
                self.assertFalse(any(row.get('state')=='current' for row in statuses), 'metadata must not release held positive readiness')
                self.assertTrue(any(row.get('state')=='pending' for row in statuses))
                gate.write_text('ready\n')
                status = read()
                value = json.loads(status['statusText'])
                self.assertEqual((value['state'],value['session'],value['file']),
                    ('current','00000000-0000-4000-8000-000000000193',str(session)))
            finally:
                process.stdin.close()
                try: process.wait(timeout=2)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=2)
                process.stdout.close(); process.stderr.close()

if __name__ == '__main__': unittest.main()
