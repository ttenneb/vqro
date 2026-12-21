"""Actual gate lock entry and standalone guard: private processes, no gate."""
import sys
import unittest
if sys.platform == 'win32':
    raise unittest.SkipTest('POSIX target locking')
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import test_check_target as source

ROOT = source.ROOT
TEXT = (ROOT/'scripts/check.sh').read_text()
ENTRY = TEXT[TEXT.index('TARGET=${CARGO_TARGET_DIR:'):TEXT.index('# A private alias')]
spec = importlib.util.spec_from_file_location('guard_proof_fixture', ROOT/'scripts/check_target.py')
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class TargetLock(unittest.TestCase):
    def setUp(self):
        self.fixture = source.TargetCheckout()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.target = self.fixture.root, self.fixture.target
        self.env = dict(self.fixture.env, CARGO_TARGET_DIR=str(self.target), VQRO_PYTHON=sys.executable,
                        PYTHON=sys.executable, REPO=str(ROOT))
        self.worker = self.root/'worker.py'
        self.worker.write_text('import os,sys\nfrom pathlib import Path\n'
            'trace=Path(os.environ["TRACE_WORK"]); role=sys.argv[1]\n'
            'with trace.open("a") as f: f.write("enter "+role+"\\n")\n'
            'print("entered "+role,flush=True)\n'
            'sys.stdin.buffer.read(1)\n'
            'with trace.open("a") as f: f.write("exit "+role+"\\n")\n')
        self.harness = self.root/'gate-style.sh'
        # Exact entry block, with only its reexec destination changed to this
        # private harness. No check.sh body, build or gate workload is run.
        self.harness.write_text('#!/bin/bash\nset -u\n' + ENTRY.replace('"$REPO/scripts/check.sh"', '"$HARNESS"') +
                                '\nexec "$PYTHON" "$WORKER" "$@"\n')
        self.env.update(HARNESS=str(self.harness), WORKER=str(self.worker), TRACE_WORK=str(self.root/'work.log'))

    def start(self, role, prefix=()):
        process = subprocess.Popen([*prefix, 'bash', str(self.harness), role], env=self.env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)

    def line(self, process):
        self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'gate lock startup did not report progress')
        return process.stdout.readline().decode()

    def test_two_gate_style_holders_serialize_and_wait_clearly(self):
        first = self.start('first')
        self.assertEqual(self.line(first), 'entered first\n')
        second = self.start('second')
        self.assertIn('waiting for target lock', self.line(second))
        self.assertEqual((self.root/'work.log').read_text(), 'enter first\n')
        first.communicate(b'x', timeout=5)
        output, error = second.communicate(b'x', timeout=5)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(second.returncode, 0, error)
        self.assertIn(b'entered second', output)
        self.assertEqual((self.root/'work.log').read_text(), 'enter first\nexit first\nenter second\nexit second\n')

    @unittest.skipUnless(shutil.which('flock'), 'external flock unavailable')
    def test_legacy_external_then_internal_does_not_deadlock(self):
        process = self.start('wrapped', ['flock', str(self.target)+'.lock'])
        self.assertEqual(self.line(process), 'entered wrapped\n')
        _, error = process.communicate(b'x', timeout=5)
        self.assertEqual(process.returncode, 0, error)

    def test_standalone_guard_waits_for_a_distinct_holder_before_cleaning(self):
        path = self.target/'.vqro-check.lock'
        with path.open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = subprocess.Popen([sys.executable, str(ROOT/'scripts/check_target.py'), str(ROOT), str(self.target)],
                                       env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(self.stop, process)
            self.assertIn('waiting for target lock', self.line(process))
            self.assertFalse(self.fixture.trace.exists(), 'cleaning began outside the target lock')
        _, error = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, error)
        self.assertTrue(self.fixture.trace.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'native collection proof uses Linux procfs')
    def test_collection_proof_requires_native_unit_birth_inode_and_exclusive_lock(self):
        from unittest.mock import patch
        path = self.target/'.vqro-check.lock'
        unit = 'vqro-check-proof-fixture.service'
        marker = self.target/'.vqro-check-owner.json'
        with path.open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            started = Path(f'/proc/{os.getpid()}/stat').read_bytes().rsplit(b')', 1)[1].split()[19].decode('ascii')
            proof = {'pid': os.getpid(), 'birth': started, 'fd': lock.fileno(), 'unit': unit}
            marker.write_text(json.dumps(proof))
            self.assertFalse(guard.job_lock_held(self.target), 'another native job must not borrow this owner')
            with patch.object(guard, 'native_job_unit', return_value=unit):
                self.assertTrue(guard.job_lock_held(self.target))
                for key, value in [('birth', 'stale'), ('fd', -1), ('unit', 'foreign')]:
                    marker.write_text(json.dumps(dict(proof, **{key: value})))
                    self.assertFalse(guard.job_lock_held(self.target), key)
                marker.write_text(json.dumps(proof))
                fcntl.flock(lock, fcntl.LOCK_SH)
                self.assertFalse(guard.job_lock_held(self.target), 'a shared lock is not exclusive ownership')

    def test_standalone_guard_reuses_inherited_fd_without_unlocking_parent(self):
        path = self.target/'.vqro-check.lock'
        with path.open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = subprocess.run([sys.executable, str(ROOT/'scripts/check_target.py'), str(ROOT), str(self.target)],
                                    env=self.env, pass_fds=(lock.fileno(),), capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            # A distinct open-file description must remain excluded after the
            # child exits: a borrowed descriptor must never issue LOCK_UN.
            with path.open('a+b') as contender:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)


if __name__ == '__main__': unittest.main()
