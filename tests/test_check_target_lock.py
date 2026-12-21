"""Prepare-only mutex controls; no whole-gate exclusion or recovery claim."""
import sys
import unittest
if sys.platform == 'win32':
    raise unittest.SkipTest('POSIX preparation lock')
import fcntl
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import test_check_target as source

ROOT = source.ROOT


class PrepareLock(unittest.TestCase):
    def setUp(self):
        self.fixture = source.TargetCheckout()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.target = self.fixture.root, self.fixture.target
        self.env = self.fixture.env

    def start(self):
        process = subprocess.Popen([sys.executable, str(ROOT/'scripts/check_target.py'), str(ROOT), str(self.target)],
                                   env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)  # Only this fixture's private process group.
        process.communicate(timeout=5)

    def line(self, stream):
        self.assertTrue(select.select([stream], [], [], 5)[0], 'prepare fixture did not report progress')
        return stream.readline()

    def test_guard_waits_before_reading_marker_or_cleaning(self):
        with (self.target/'.vqro-check-prepare.lock').open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = self.start()
            self.assertIn(b'waiting for preparation lock', self.line(process.stdout))
            self.assertFalse(self.fixture.trace.exists())
            self.assertFalse((self.target/'.vqro-check-source.json').exists())
        _, error = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, error)
        self.assertTrue((self.target/'.vqro-check-source.json').exists())

    def test_concurrent_prepares_serialize_clean_and_marker_publication(self):
        barrier = self.root/'clean.fifo'; os.mkfifo(barrier)
        self.env = dict(self.env, BARRIER=str(barrier))
        cargo = self.fixture.bin/'cargo'
        text = cargo.read_text()
        text = text.replace("if sys.argv[1]=='metadata':", """if sys.argv[1]=='clean' and '--release' not in sys.argv:
 sys.stderr.write('cleaning\\n'); sys.stderr.flush()
 with open(os.environ['BARRIER'],'rb',buffering=0) as gate: gate.read(1)
if sys.argv[1]=='metadata':""")
        cargo.write_text(text)
        first = self.start()
        self.assertEqual(self.line(first.stderr), b'cleaning\n')
        second = self.start()
        self.assertIn(b'waiting for preparation lock', self.line(second.stdout))
        self.assertEqual(sum(row[0] == 'metadata' for row in self.fixture.commands()), 1)
        with barrier.open('wb', buffering=0) as release:
            release.write(b'x')
        _, first_error = first.communicate(timeout=5)
        _, second_error = second.communicate(timeout=5)
        self.assertEqual(first.returncode, 0, first_error)
        self.assertEqual(second.returncode, 0, second_error)
        commands = self.fixture.commands()
        self.assertEqual(sum(row[0] == 'metadata' for row in commands), 1)
        self.assertEqual(sum(row[0] == 'clean' for row in commands), 2, 'one debug+release clean; second prepare is warm')

    @unittest.skipUnless(shutil.which('flock'), 'external flock unavailable')
    def test_external_whole_gate_lock_nests_without_deadlock(self):
        result = subprocess.run(['flock', str(self.target)+'.lock', sys.executable,
                                 str(ROOT/'scripts/check_target.py'), str(ROOT), str(self.target)],
                                env=self.env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__': unittest.main()
