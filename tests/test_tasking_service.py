"""Default extension glue over fake public RPC; no real-core conformance claim."""
import copy
import threading
import types
import unittest
from unittest.mock import patch

import test_coordination_service as fixtures
from coordination_store import MemoryStore, StoreError
from tasking import TaskingService, COMMANDS
from tasking_authority import DOMAIN_BYTES, DOMAIN_RECORDS, task_key
from vqro_ext import Extension, VqroError


class RPC:
    def __init__(self):
        self.store = MemoryStore(domain="tasking", byte_limit=DOMAIN_BYTES, record_limit=DOMAIN_RECORDS)
        self.calls = []
        self.registration_error = False
        self._command_context = threading.local()
        self.patient = True

    def call(self, method, params=None):
        params = dict(params or {})
        # Same existing SDK seam; actual SDK forwarding is covered separately.
        proof = getattr(self._command_context, "invocation", None)
        if proof and method in ("operational.register", "operational.apply"):
            params.setdefault("invocation", proof)
        self.calls.append((method, copy.deepcopy(params)))
        prefix = "operational/tasking/"
        if method == "operational.register":
            if self.registration_error:
                raise StoreError("quota", "aggregate declaration unavailable")
            return {"limits": {"bytes": DOMAIN_BYTES, "records": DOMAIN_RECORDS}}
        if method == "operational.snapshot":
            return {"entries": {prefix + key: row for key, row in self.store.snapshot().items()},
                    "limits": {"bytes": DOMAIN_BYTES, "records": DOMAIN_RECORDS}}
        if method == "operational.apply":
            result = self.store.apply([dict(op, key=op["key"].removeprefix(prefix)) for op in params["ops"]],
                                      control=params.get("control", False))
            for change in result["changes"]:
                change["key"] = prefix + change["key"]
            return result
        return {}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.ext = fixtures.FakeExtension()
        self.ext.vqro = RPC()
        self.caller = {"principal": "p:owner", "actor": "p:owner", "author": "client:fixture"}
        self.ext.caller = lambda: self.caller
        self.service = TaskingService(self.ext)

    def callback(self, command, args):
        return self.ext.handlers["tasking." + command](args)

    def test_registers_only_storage_commands_before_bootstrap_and_uses_one_domain(self):
        self.assertEqual(set(self.ext.handlers), {"tasking." + name for name in COMMANDS})
        self.assertFalse(self.ext.vqro.calls)
        self.assertFalse(self.callback("status", {})["available"])
        self.service.bootstrap()
        self.assertTrue(self.callback("status", {})["available"])
        registrations = [params for method, params in self.ext.vqro.calls if method == "operational.register"]
        self.assertEqual(registrations, [{"name": "tasking", "bytes": DOMAIN_BYTES}])
        self.assertFalse(any(method in ("workspace.apply", "resource.invoke", "command.invoke") for method, _ in self.ext.vqro.calls))
        self.assertEqual(self.callback("get", {"id": "missing"}), {"entry": None})
        self.assertEqual(self.callback("export", {"action": "inspect", "plan": "missing"}), {"plan": None})

    def test_missing_capacity_keeps_status_and_raw_get_available_without_reset(self):
        key = task_key("saved")
        self.ext.vqro.store.apply([{"op": "set", "key": key, "expect": 0,
                                   "value": {"kind": "task", "id": "saved", "project": "p"}}], control=True)
        before = self.ext.vqro.store.snapshot()
        self.ext.vqro.registration_error = True
        self.service.bootstrap()
        status = self.callback("status", {})
        self.assertFalse(status["available"])
        self.assertIsNone(status["occupancy"])
        self.assertEqual(status["error"]["kind"], "quota")
        self.assertEqual(self.callback("get", {"id": "saved"})["entry"], before[key])
        self.assertEqual(self.ext.vqro.store.snapshot(), before)
        self.assertFalse(any(method == "workspace.apply" for method, _ in self.ext.vqro.calls))

    def test_body_identity_and_missing_proof_cannot_mutate_authority(self):
        self.service.bootstrap()
        self.ext.vqro._command_context.invocation = "live-proof"
        self.caller = {"principal": "p:worker", "actor": "p:worker", "author": "client:fixture"}
        operation = self.callback("status", {})["epoch"] + ":forged"
        with self.assertRaises(VqroError) as caught:
            self.callback("export", {"op": operation, "action": "freeze", "project": "p", "tasks": [], "principal": "p:owner"})
        self.assertEqual(caught.exception.kind, "no_grant")
        self.assertEqual(self.callback("op", {"op": operation})["outcome"], {"error": "no_grant"})
        self.caller = {"principal": "p:owner", "actor": "p:owner", "author": "client:fixture"}
        self.ext.vqro._command_context.invocation = None
        with self.assertRaises(VqroError) as caught:
            self.callback("export", {"op": operation + "-missing-proof", "action": "freeze", "project": "p", "tasks": []})
        self.assertEqual(caught.exception.kind, "no_grant")
        self.assertEqual(self.callback("status", {})["occupancy"], {"retained_tasks": 0, "archive_markers": 0})
        self.caller = {"principal": "p:owner"}  # Old/incomplete core attribution is not owner authority.
        self.ext.vqro._command_context.invocation = "live-proof"
        with self.assertRaises(VqroError) as caught:
            self.callback("export", {"op": operation + "-old-core", "action": "freeze", "project": "p", "tasks": []})
        self.assertEqual(caught.exception.kind, "no_grant")

    def test_autonomous_boot_has_no_proof_and_callback_refusal_preserves_live_proof(self):
        self.service.bootstrap()
        boot = [params for method, params in self.ext.vqro.calls if method == "operational.apply"]
        self.assertTrue(boot)
        self.assertTrue(all("invocation" not in params for params in boot))
        self.ext.vqro._command_context.invocation = "live-proof"
        operation = self.callback("status", {})["epoch"] + ":invalid"
        with self.assertRaises(VqroError):
            self.callback("export", {"op": operation, "action": "freeze", "project": "p", "tasks": []})
        writes = [params for method, params in self.ext.vqro.calls if method == "operational.apply"]
        self.assertEqual(writes[-1]["invocation"], "live-proof")
        self.assertEqual(self.ext.vqro._command_context.invocation, "live-proof")

    def test_status_remains_callable_while_boot_registration_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        original = self.service.store.register
        def blocked():
            entered.set()
            self.assertTrue(release.wait(2))
            return original()
        with patch.object(self.service.store, "register", side_effect=blocked):
            self.service.start()
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.callback("status", {})["stage"], "registering")
            self.service.start()  # No second bootstrap.
            release.set()
            self.assertTrue(self.service.done.wait(2))
        self.assertTrue(self.callback("status", {})["available"])
        self.assertEqual(sum(method == "operational.register" for method, _ in self.ext.vqro.calls), 1)

    def test_sdk_ready_hook_runs_only_after_all_command_and_subscription_acks(self):
        ext = Extension.__new__(Extension)
        ext.titles = {"tasking.status": "Status", "tasking.get": "Read"}
        ext.inputs = {}
        ext.seq, ext.epoch, ext.event_types, ext.view_content = 1, "core", ["entries"], None
        calls = []
        ext.vqro = types.SimpleNamespace(patient=True, call=lambda method, params: calls.append(method))
        def ready():
            self.assertEqual(calls, ["command.register", "command.register", "events.subscribe"])
            self.assertFalse(ext.vqro.patient)
            calls.append("ready")
        with patch("vqro_ext.threading.Event") as event:
            ext.run(on_ready=ready)
            event.return_value.wait.assert_called_once()
        self.assertEqual(calls[-1], "ready")


if __name__ == "__main__":
    unittest.main()
