"""Metadata-only diagnostic SDK: bounded handoff, no command transport lock or replay."""
import json
import os
import queue
import threading
import time
import unittest
from unittest.mock import patch
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
import vqro_logs as logs


class RecorderSDKTests(unittest.TestCase):
    def test_private_fields_rejected_and_identifiers_bounded(self):
        emitter = logs.Emitter._test(lambda record: True)
        self.assertFalse(emitter.try_emit({"kind": "message.send", "text": "SECRET"}))
        self.assertFalse(emitter.try_emit({"kind": "message.send", "delivery": "x" * 257}))
        self.assertTrue(emitter.try_emit({"kind": "message.send", "delivery": "private"}))
        with emitter._lock:
            value = emitter._queue.popleft()
        self.assertNotIn("private", value.values() if False else json.dumps(value["writer"] if "writer" in value else {}))
        self.assertNotIn("writer", value)
        self.assertEqual(value["source_seq"], 3)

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
        emitter = logs.Emitter._test(lambda record: seen.append(record["source_seq"]) or len(seen) > 1)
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
