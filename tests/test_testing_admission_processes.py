"""Interprocess automatic-Unit admission and generation fencing; private recorder only.

Negative control: ADMISSION_DISABLE_FLOCK=1 python3 -m unittest discover -s tests
-p test_testing_admission_processes.py must fail the kernel-contention assertion.
"""
import copy
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import unittest

import test_testing_setup as fixtures

WORKER = Path(__file__).parent / "fixtures/testing_admission_process.py"


@unittest.skipUnless(os.name == "posix", "recorder currently requires POSIX flock; no Windows claim")
class AdmissionProcesses(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.SetupTests("runTest")
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.children = []
        self.addCleanup(self.close_children)
        self.ledger = self.f.root / "suite-dispatch.jsonl"
        state = self.f.store.observe(self.f.value(), self.f.snapshot)
        self.expected = {key: state[key] for key in ("setup_id", "generation", "instance")}
        self.sample = self.save_sample("g1", self.expected)

    def save_sample(self, name, expected):
        path = self.f.root / (name + ".json")
        path.write_text(json.dumps({"value": self.f.value(), "snapshot": copy.deepcopy(self.f.snapshot), "expected": expected}))
        return path

    def close_children(self):
        for child in self.children:
            if child.stdin and not child.stdin.closed:
                child.stdin.close()  # Releases either fixture barrier, never an external process.
        for child in self.children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()
            child.stderr.close()

    def event(self, child):
        readable, _, _ = select.select([child.stdout], [], [], 5)
        self.assertTrue(readable, "private worker did not reach its explicit event barrier")
        line = child.stdout.readline()
        self.assertTrue(line, "private worker exited before its event")
        return json.loads(line)

    def launch(self, sample=None, hold=False):
        env = {"HOME": str(self.f.root / "home"), "PATH": os.environ.get("PATH", os.defpath)}
        if os.environ.get("ADMISSION_DISABLE_FLOCK") == "1":
            env["ADMISSION_DISABLE_FLOCK"] = "1"
        argv = [sys.executable, "-B", str(WORKER), str(self.f.state), str(sample or self.sample), str(self.ledger)]
        if hold:
            argv.append("--hold-reservation")
        child = subprocess.Popen(argv, env=env, cwd=self.f.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, bufsize=0)
        self.children.append(child)
        self.assertEqual(self.event(child)["stage"], "ready")
        child.stdin.write(b"start\n")
        return child

    def result(self, child):
        while True:
            event = self.event(child)
            if event["stage"] == "result":
                return event["result"]
            self.assertEqual(event["stage"], "acquired")

    def test_two_independent_recorder_processes_reserve_once_and_adopt_one_receipt(self):
        first = self.launch(hold=True)
        self.assertEqual(self.event(first)["stage"], "acquired")
        self.assertEqual(self.event(first)["stage"], "reservation")
        second = self.launch()
        # A real nonblocking flock probe must report contention while process 1 holds its reservation cut.
        # The negative control reports acquired here, deterministically, without relying on a race or sleep.
        self.assertEqual(self.event(second)["stage"], "blocked")
        first.stdin.write(b"reserve\n")
        one, two = self.result(first), self.result(second)
        self.assertEqual((one["outcome"], two["outcome"]), ("started", "adopted"))
        self.assertEqual(one["context"]["receipt"], two["context"]["receipt"])
        rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pid"], first.pid)
        self.assertNotEqual(first.pid, second.pid)
        self.assertEqual(self.f.status()["unit"]["run_id"], one["context"]["receipt"])

    def test_alive_g1_process_neither_satisfies_nor_blocks_g2_and_stale_process_cannot_overwrite_it(self):
        first = self.launch()
        one = self.result(first)
        self.assertEqual(one["outcome"], "started")
        self.f.snapshot["entries"]["doc/settings/g2"] = {"version": 1, "value": True}
        status = self.f.status()
        self.assertNotEqual(status["unit"]["state"], "pending")
        self.assertFalse(status["finish_ok"])
        expected = {key: status[key] for key in ("setup_id", "generation", "instance")}
        second = self.launch(self.save_sample("g2", expected))
        two = self.result(second)
        self.assertEqual(two["outcome"], "started")
        stale = self.launch()  # Carries the original G1 sample, after G2 is already reserved.
        refused = self.result(stale)
        self.assertEqual(refused["outcome"], "superseded")
        self.assertEqual(self.f.status()["unit"]["run_id"], two["context"]["receipt"])
        self.assertNotEqual(one["context"]["receipt"], two["context"]["receipt"])
        rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        self.assertEqual([row["generation"] for row in rows], [self.expected["generation"], expected["generation"]])
