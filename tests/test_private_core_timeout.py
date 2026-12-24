"""PrivateCore effect timeouts stay failures and never replay the mutation."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock

from e2e_testing_unit import PrivateCore

ROOT = Path(__file__).resolve().parents[1]
KEY = "doc/control-timeout"
SECRET = "entry-value-must-not-appear-in-the-diagnostic"


@unittest.skipUnless(os.name == "posix", "private Unix endpoint and executable fake CLI fixture")
class TimeoutEvidence(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".run"
        scratch.mkdir(exist_ok=True)
        # Preserve the small fixture artifacts; this task does not delete scratch evidence.
        self.root = Path(tempfile.mkdtemp(prefix="ct-", dir=scratch))
        self.core = object.__new__(PrivateCore)
        self.core.root = self.root
        self.core.sock = self.root / "p.sock"
        self.core.state = self.root / "state"
        self.core.binary = self.root / "fake-cli"
        self.core.proc = None
        self.core.env = {"HOME": str(self.root), "PATH": os.environ.get("PATH", os.defpath)}
        (self.root / "core.log").write_text("vqro: slow_commit total_ms=15000 slow=persist active=persist\n")
        self.params = {"ops": [{"op": "set", "key": KEY, "value": SECRET}]}

    def server(self, *, hang_hello=False, value=SECRET):
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(self.core.sock))
        listener.listen(1)
        listener.settimeout(0.1)
        stopping = threading.Event()
        self.methods = []
        self.server_errors = []

        def serve():
            try:
                while not stopping.is_set():
                    try:
                        connection, _ = listener.accept()
                        break
                    except socket.timeout:
                        continue
                else:
                    return
                with connection, connection.makefile("rwb", buffering=0) as stream:
                    connection.settimeout(2)
                    for line in stream:
                        request = json.loads(line)
                        self.methods.append(request["method"])
                        if hang_hello:
                            stopping.wait(2)
                            return
                        if request["method"] == "hello":
                            result = {"server": "fixture"}
                        elif request["method"] == "workspace.snapshot":
                            result = {"seq": 73, "entries": {KEY: {"version": 8, "value": value}}}
                        else:
                            raise AssertionError("diagnostic resent a mutation")
                        connection.sendall((json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}) + "\n").encode())
            except (OSError, ValueError, AssertionError) as error:
                if not stopping.is_set():
                    self.server_errors.append(repr(error))

        thread = threading.Thread(target=serve)
        thread.start()

        def stop():
            stopping.set()
            listener.close()
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.addCleanup(stop)

    def assert_evidence(self, error):
        message = str(error)
        self.assertIn("indeterminate: no reply within 10 s", message)
        self.assertNotIn(SECRET, message)
        evidence = json.loads(message.split("; ", 1)[1])
        self.assertEqual(evidence["operation"], {"method": "workspace.apply", "keys": [KEY]})
        self.assertIn("sent_at", evidence)
        self.assertEqual(evidence["facts"]["seq"], 73)
        self.assertEqual(evidence["facts"]["versions"], {KEY: 8})
        self.assertEqual(evidence["facts"]["requested_postconditions_visible"], {KEY: True})
        self.assertIn("slow=persist", "\n".join(evidence["core_log_tail"]))
        self.assertEqual(self.methods, ["hello", "workspace.snapshot"])
        self.assertEqual(self.server_errors, [])

    def test_real_cli_never_replies_is_indeterminate_not_replayed(self):
        self.server()
        self.core.binary.write_text("#!" + sys.executable + "\n" +
                                    "import json, pathlib, sys, time\n" +
                                    "with pathlib.Path('calls.jsonl').open('a') as log: log.write(json.dumps(sys.argv[2]) + '\\n')\n" +
                                    "time.sleep(60)\n")
        self.core.binary.chmod(0o700)
        with self.assertRaises(RuntimeError) as caught:
            self.core.call("workspace.apply", self.params)
        self.assert_evidence(caught.exception)
        self.assertEqual((self.root / "calls.jsonl").read_text().splitlines(), ['"workspace.apply"'])

    def test_timeout_has_one_cli_attempt_and_one_readonly_observation(self):
        self.server()
        self.core.command = Mock(side_effect=subprocess.TimeoutExpired(["fake-cli"], 10))
        with self.assertRaises(RuntimeError) as caught:
            self.core.call("workspace.apply", self.params)
        self.assert_evidence(caught.exception)
        self.core.command.assert_called_once()
        self.assertEqual(self.core.command.call_args.kwargs["timeout"], 10)

    def test_unavailable_readonly_facts_remain_explicitly_unknown(self):
        self.core.command = Mock(side_effect=subprocess.TimeoutExpired(["fake-cli"], 10))
        with self.assertRaises(RuntimeError) as caught:
            self.core.call("workspace.apply", self.params)
        message = str(caught.exception)
        self.assertIn("indeterminate: no reply within 10 s", message)
        self.assertNotIn(SECRET, message)
        evidence = json.loads(message.split("; ", 1)[1])
        self.assertEqual(evidence["facts"]["error_kind"], "FileNotFoundError")
        self.core.command.assert_called_once()

    def test_unanswered_diagnostic_hello_has_one_separate_bounded_attempt(self):
        self.server(hang_hello=True)
        self.core.command = Mock(side_effect=subprocess.TimeoutExpired(["fake-cli"], 10))
        import time
        started = time.monotonic()
        with self.assertRaises(RuntimeError) as caught:
            self.core.call("workspace.apply", self.params)
        self.assertLess(time.monotonic() - started, 2)
        evidence = json.loads(str(caught.exception).split("; ", 1)[1])
        self.assertEqual(evidence["facts"]["error_kind"], "TimeoutError")
        self.assertEqual(self.methods, ["hello"])
        self.core.command.assert_called_once()

    def test_nonmatching_visible_state_does_not_become_a_success_or_leak_values(self):
        other = "unrelated-entry-value-not-for-the-log"
        self.server(value=other)
        self.core.command = Mock(side_effect=subprocess.TimeoutExpired(["fake-cli"], 10))
        with self.assertRaises(RuntimeError) as caught:
            self.core.call("workspace.apply", self.params)
        message = str(caught.exception)
        self.assertNotIn(SECRET, message)
        self.assertNotIn(other, message)
        evidence = json.loads(message.split("; ", 1)[1])
        self.assertEqual(evidence["facts"]["requested_postconditions_visible"], {KEY: False})
        self.core.command.assert_called_once()

    def test_success_returns_original_reply_without_extra_observation(self):
        self.core.command = Mock(return_value=subprocess.CompletedProcess(["fake-cli"], 0, json.dumps({"value": SECRET}), ""))
        self.assertEqual(self.core.call("workspace.snapshot"), {"value": SECRET})
        self.core.command.assert_called_once()
