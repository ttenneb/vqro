"""Metadata-only diagnostic SDK: bounded handoff, no command transport lock or replay."""
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
import vqro_logs as logs


class RecorderSDKTests(unittest.TestCase):
    def test_minimal_sdk_import_does_not_require_unused_diagnostics(self):
        extensions = Path(__file__).resolve().parents[1] / "extensions"
        with tempfile.TemporaryDirectory(prefix="vqro-minimal-sdk-") as root:
            for name in ("vqro_ext.py", "vqro_extension_names.py", "vqro_transport.py"):
                shutil.copyfile(extensions / name, Path(root) / name)
            script = """import sys
sys.path.insert(0, sys.argv[1])
import vqro_ext
assert vqro_ext.Vqro
try:
    vqro_ext.LogEmitter
except ImportError as error:
    assert 'vqro_logs.py' in str(error)
else:
    raise AssertionError('missing optional helper must have a clear import error on use')
"""
            result = subprocess.run([sys.executable, "-I", "-B", "-c", script, root], capture_output=True, timeout=5,
                                    env={"HOME": root, "PATH": os.environ.get("PATH", "")})
            self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_installed_sdk_ships_the_diagnostic_helper_dependencies(self):
        from extension_layout import install_extensions
        extensions = Path(__file__).resolve().parents[1] / "extensions"
        with tempfile.TemporaryDirectory(prefix="vqro-logs-sdk-") as root:
            install_extensions(extensions, root, include=["vqro_ext.py", "vqro_extension_names.py", "vqro_transport.py", "vqro_logs.py", "vqro_logs_worker.py"])
            script = """import json, queue, sys, time
sys.path.insert(0, sys.argv[1])
from vqro_ext import LogEmitter
records = queue.Queue()
emitter = LogEmitter._test(lambda record: records.put(record) or True)
deadline = time.monotonic() + 2
while not emitter.try_emit({'kind': 'message.send'}):
    assert time.monotonic() < deadline
    time.sleep(.001)
assert json.loads(records.get(timeout=2))['level'] == 'info'
emitter.close()
"""
            result = subprocess.run([sys.executable, "-I", "-B", "-c", script, root], capture_output=True, timeout=5,
                                    env={"HOME": root, "PATH": os.environ.get("PATH", "")})
            self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_private_fields_rejected_and_identifiers_bounded(self):
        records = queue.Queue()
        emitter = logs.Emitter._test(lambda record: records.put(record) or True)
        self.addCleanup(emitter.close)
        self.assertFalse(emitter.try_emit({"kind": "message.send", "text": "SECRET"}))
        self.assertFalse(emitter.try_emit({"kind": "message.send", "delivery": "x" * 257}))
        self.assertTrue(emitter.try_emit({"kind": "message.send", "delivery": "private"}))
        value = json.loads(records.get(timeout=1))
        self.assertEqual(value["delivery"], "private")
        self.assertEqual(value["level"], "info")
        self.assertNotIn("writer", value)
        self.assertEqual(value["source_seq"], 3)

    def test_qualified_parent_shape_and_categories_are_sanitized_before_handoff(self):
        records = queue.Queue()
        emitter = logs.Emitter._test(lambda record: records.put(record) or True)
        self.addCleanup(emitter.close)
        self.assertFalse(emitter.try_emit({"kind": "slow.step", "parent": {}}))
        self.assertTrue(emitter.try_emit({"kind": "slow.step", "parent": {"kind": "SECRET-KIND", "id": "opaque", "provenance": "SECRET-PROVENANCE"}}))
        raw = records.get(timeout=1)
        self.assertNotIn(b"SECRET", raw)
        self.assertEqual(json.loads(raw)["parent"]["kind"], "unknown")

    def test_mutation_after_offer_cannot_change_the_bounded_wire(self):
        entered, release, delivered = threading.Event(), threading.Event(), threading.Event()
        records = []
        def write(record):
            event = json.loads(record)
            if event["source_seq"] == 1:
                entered.set()
                release.wait(2)
            else:
                records.append(record)
                delivered.set()
            return True
        emitter = logs.Emitter._test(write)
        self.addCleanup(emitter.close)
        self.assertTrue(emitter.try_emit({"kind": "message.send"}))
        self.assertTrue(entered.wait(1))
        event = {"kind": "slow.step", "parent": {"kind": "request", "id": "id", "epoch": "epoch", "endpoint": "endpoint", "provenance": "asserted"}, "durations": {"write": 2}}
        self.assertTrue(emitter.try_emit(event))
        event["parent"]["text"] = "SECRET" * 4000
        event["durations"]["argv"] = ["SECRET"] * 4000
        release.set()
        self.assertTrue(delivered.wait(1))
        self.assertLessEqual(len(records[0]), logs.CAP)
        self.assertNotIn(b"SECRET", records[0])

    def test_queue_condition_contention_drops_and_advances_sequence(self):
        records = queue.Queue()
        emitter = logs.Emitter._test(lambda record: records.put(record) or True)
        self.addCleanup(emitter.close)
        results = []
        with emitter._wake:
            thread = threading.Thread(target=lambda: results.append(emitter.try_emit({"kind": "message.send"})))
            thread.start()
            thread.join(.2)
            immediate = not thread.is_alive()
        thread.join(1)
        self.assertTrue(immediate, "wake lock contention must not delay the caller")
        self.assertEqual(results, [False])
        self.assertEqual(emitter.dropped, 1)
        self.assertTrue(emitter.try_emit({"kind": "message.send"}))
        self.assertEqual(json.loads(records.get(timeout=1))["source_seq"], 2)

    def test_simultaneous_admission_contention_counts_each_attempt_once(self):
        records = queue.Queue()
        emitter = logs.Emitter._test(lambda record: records.put(record) or True)
        self.addCleanup(emitter.close)
        def offer():
            for _ in range(20):
                self.assertFalse(emitter.try_emit({"kind": "message.send"}))
        with emitter._wake:
            threads = [threading.Thread(target=offer) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(1)
                self.assertFalse(thread.is_alive())
        self.assertEqual(emitter.dropped, 80)
        self.assertTrue(emitter.try_emit({"kind": "message.send"}))
        self.assertEqual(json.loads(records.get(timeout=1))["source_seq"], 81)

    def test_stalled_worker_does_not_block_offer(self):
        entered, release = threading.Event(), threading.Event()
        def write(record):
            entered.set()
            release.wait(2)
            return True
        emitter = logs.Emitter._test(write)
        self.assertTrue(emitter.try_emit({"kind": "message.send"}))
        self.assertTrue(entered.wait(1))
        start = time.monotonic()
        for _ in range(1000):
            emitter.try_emit({"kind": "message.send"})
        self.assertLess(time.monotonic() - start, 1)
        self.assertLessEqual(len(emitter._queue), 4)
        self.assertGreater(emitter.dropped, 0)
        release.set()

    def test_failed_send_is_not_replayed_on_new_event(self):
        seen = []
        emitter = logs.Emitter._test(lambda record: seen.append(json.loads(record)["source_seq"]) or len(seen) > 1)
        self.assertTrue(emitter.try_emit({"kind": "message.send", "delivery": "lost"}))
        deadline = time.monotonic() + 1
        while emitter.dropped == 0 and time.monotonic() < deadline:
            time.sleep(.001)
        self.assertGreater(emitter.dropped, 0)
        self.assertTrue(emitter.try_emit({"kind": "message.send", "delivery": "new"}))
        deadline = time.monotonic() + 1
        while len(seen) < 2 and time.monotonic() < deadline:
            time.sleep(.001)
        self.assertEqual(seen, [1, 2])


if __name__ == "__main__":
    unittest.main()
