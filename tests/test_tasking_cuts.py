"""Public registered callback/store witness controls, including restart and I/O cuts."""
from pathlib import Path
import tempfile
import copy
import unittest
from unittest.mock import patch

import test_tasking_service as service_fixtures
from tasking import TaskingService
from coordination_policy import PolicyError
from tasking_authority import admission_cut, cut_view, digest, record_bytes, task_key
from vqro_ext import VqroError
import tasking_exports


class CutTests(unittest.TestCase):
    def setUp(self):
        self.f = service_fixtures.ServiceTests()
        self.f.setUp()
        self.f.service.bootstrap()
        self.ext = self.f.ext
        self.ext.vqro._command_context.invocation = "private-live-proof"
        self.counter = 0
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        # Storage slice has no public lifecycle. Seed only terminal preconditions;
        # every operation whose cut is asserted below uses REGISTERED callbacks.
        for identifier in ("one", "two"):
            args = {"op": self.op()}
            self.f.service.engine.mutate("fixture.terminal", args, self.f.caller, right="task.create", project="p",
                plan=lambda tx, policy, decision, identifier=identifier: self.seed(tx, identifier))

    @staticmethod
    def seed(tx, identifier):
        tx.put(task_key(identifier), {"kind": "task", "id": identifier, "project": "p", "state": "cancelled",
                                     "created_by": "p:worker", "submission": "fixture"}, expect=0)
        return {"state": "fixture"}

    def op(self):
        self.counter += 1
        return self.f.callback("status", {})["epoch"] + ":cut-" + str(self.counter)

    def stamp(self, sequence):
        self.ext.snapshot_header.update(epoch="e" * 32, seq=sequence)

    def inspect(self, plan):
        return self.f.callback("export", {"action": "inspect", "plan": plan})["plan"]

    def cut(self, operation):
        return self.f.callback("op", {"op": operation})["cut"]

    def freeze(self, identifier="one", sequence=10, **extra):
        self.stamp(sequence)
        args = {"op": self.op(), "action": "freeze", "project": "p",
                "tasks": [{"id": identifier, "expect": self.f.service.engine.get(identifier)["version"]}],
                "destination": self.root.name, "host": "explicit-test-authority", **extra}
        result = self.f.callback("export", args)
        return result["plan"], args

    def action(self, action, plan, sequence):
        self.stamp(sequence)
        args = {"op": self.op(), "action": action, "plan": plan, "project": "p", "expect": self.inspect(plan)["version"]}
        return self.f.callback("export", args), args

    def assert_cut(self, operation, sequence):
        cut = self.cut(operation)
        self.assertEqual(cut["configuration"], {"epoch": "e" * 32, "seq": sequence})
        self.assertEqual(cut["principal_sha256"], digest(self.f.caller["principal"]))
        return cut

    def test_public_multistamp_free_abort_refusal_and_restart_keep_original_witnesses(self):
        plan, freeze = self.freeze()
        self.assert_cut(freeze["op"], 10)
        _, exported = self.action("export", plan, 20)
        self.assert_cut(exported["op"], 20)
        _, confirmed = self.action("confirm", plan, 30)
        self.assert_cut(confirmed["op"], 30)
        before_repeat = self.inspect(plan)
        self.f.callback("export", confirmed)
        self.assertEqual(self.inspect(plan), before_repeat)
        _, freed = self.action("free", plan, 40)
        free_cut = self.assert_cut(freed["op"], 40)
        marker = self.f.service.engine.get("one")["value"]
        catalogue = self.ext.vqro.store.get("archive/" + plan)["value"]
        self.assertEqual([cut_view(row[3])["configuration"]["seq"] for row in catalogue["cuts"]], [10, 20, 30, 40])
        self.assertEqual(catalogue["cuts"][marker[11]][0], "free")
        self.assertEqual(cut_view(catalogue["cuts"][marker[11]][3])["configuration"]["seq"], 40)
        aborted_plan, _ = self.freeze("two", 50)
        _, aborted = self.action("abort", aborted_plan, 60)
        self.assert_cut(aborted["op"], 60)
        self.assertIsNone(self.inspect(aborted_plan))
        self.stamp(70)
        refused = {"op": self.op(), "action": "freeze", "project": "p", "tasks": []}
        with self.assertRaises(VqroError) as error:
            self.f.callback("export", refused)
        self.assertEqual(error.exception.kind, "invalid")
        self.assert_cut(refused["op"], 70)
        self.ext.vqro._command_context.invocation = None
        self.f.service = TaskingService(self.ext)
        self.f.service.bootstrap()
        self.ext.vqro._command_context.invocation = "new-live-proof"
        self.assertNotEqual(self.f.callback("status", {})["incarnation"], free_cut["incarnation"])
        for args, seq in ((freeze, 10), (exported, 20), (confirmed, 30), (freed, 40), (aborted, 60), (refused, 70)):
            self.assert_cut(args["op"], seq)
        self.assertEqual(self.f.service.engine.get("one")["value"], marker)
        self.assertEqual(self.ext.vqro.store.get("archive/" + plan)["value"], catalogue)

    def test_io_revocation_and_finish_uncertainty_never_substitute_a_later_cut(self):
        plan, _ = self.freeze()
        self.ext.entries["doc/agents/grants/recoverer"] = {"version": 1, "value": {
            "who": "p:recoverer", "can": ["task.recover"], "on": "project:p"}}
        self.f.caller = {"principal": "p:recoverer", "actor": "p:recoverer", "author": "client:recoverer"}
        original = tasking_exports.export
        def changed_during_io(*args, **kwargs):
            result = original(*args, **kwargs)
            self.ext.entries.pop("doc/agents/grants/recoverer")
            self.stamp(999)
            return result
        with patch("tasking_exports.export", side_effect=changed_during_io):
            result, args = self.action("export", plan, 20)
        self.assertEqual(result["state"], "exported")
        self.assert_cut(args["op"], 20)
        self.assertEqual(cut_view(self.inspect(plan)["value"]["cuts"][-1][3])["configuration"]["seq"], 20)
        # A NEW operation sees revocation, and its refusal has its own fresh cut.
        refused = {"op": self.op(), "action": "free", "project": "p", "plan": plan, "expect": self.inspect(plan)["version"]}
        with self.assertRaises(VqroError) as error:
            self.f.callback("export", refused)
        self.assertEqual(error.exception.kind, "no_grant")
        self.assert_cut(refused["op"], 999)
        self.f.caller = {"principal": "p:owner", "actor": "p:owner", "author": "client:owner"}
        # Adopted external-finish uncertainty still persists its ADMISSION cut.
        original_confirm = tasking_exports.confirm
        def uncertain_finish(*args):
            result = original_confirm(*args)
            self.stamp(1001)
            self.ext.vqro.store.fault = "after"
            return result
        self.stamp(30)
        confirm_args = {"op": self.op(), "action": "confirm", "project": "p", "plan": plan, "expect": self.inspect(plan)["version"]}
        with patch("tasking_exports.confirm", side_effect=uncertain_finish):
            with self.assertRaises(VqroError) as error:
                self.f.callback("export", confirm_args)
        self.assertEqual(error.exception.kind, "durability_unconfirmed")
        # Read invalidation reloads actual adopted metadata, not a guessed result.
        self.assert_cut(confirm_args["op"], 30)
        self.assertEqual(cut_view(self.inspect(plan)["value"]["cuts"][-1][3])["configuration"]["seq"], 30)

    def test_history_saturation_refuses_file_io_but_keeps_free_and_abort_funded(self):
        plan, _ = self.freeze()
        self.action("export", plan, 20)
        for n in range(5):
            self.action("confirm", plan, 30 + n)
        self.assertEqual(len(self.inspect(plan)["value"]["cuts"]), 7)
        with patch("tasking_exports.confirm", side_effect=AssertionError("saturated history must not perform I/O")):
            with self.assertRaises(VqroError) as error:
                self.action("confirm", plan, 50)
        self.assertEqual(error.exception.kind, "cut_history_full")
        self.action("free", plan, 60)
        marker = self.f.service.engine.get("one")["value"]
        catalogue = self.ext.vqro.store.get("archive/" + plan)["value"]
        self.assertEqual((len(catalogue["cuts"]), marker[11]), (8, 7))
        plan, _ = self.freeze("two", 70)
        with patch("tasking_exports.export", side_effect=OSError("uncertain fixture")), patch("tasking_exports.confirm", side_effect=OSError("missing")):
            self.action("export", plan, 80)
            for n in range(5):
                self.action("confirm", plan, 90 + n)
        self.action("abort", plan, 100)
        self.assertIsNone(self.inspect(plan))
        self.assertIsInstance(self.f.service.engine.get("two")["value"], dict)

    def test_marker_catalogue_link_corruption_refuses_restart_before_epoch_write(self):
        plan, _ = self.freeze()
        self.action("export", plan, 20)
        self.action("free", plan, 30)
        original = self.ext.vqro.store.snapshot()
        marker_key, catalogue_key = task_key("one"), "archive/" + plan
        def corrupt(rows, case):
            if case == "freeze_index":
                rows[marker_key]["value"][11] = 0
            elif case == "out_of_catalogue":
                rows[marker_key]["value"][11] = 7
            elif case == "missing_catalogue":
                rows.pop(catalogue_key)
            elif case == "manifest_mismatch":
                rows[marker_key]["value"][9] = "0" * 64
            elif case == "catalogue_identity":
                rows[catalogue_key]["value"]["archive"] = "0" * 64
            elif case == "not_terminal_free":
                rows[catalogue_key]["value"]["cuts"][-1][0] = "confirm"
        for case in ("freeze_index", "out_of_catalogue", "missing_catalogue", "manifest_mismatch", "catalogue_identity", "not_terminal_free"):
            with self.subTest(case=case):
                rows = copy.deepcopy(original)
                corrupt(rows, case)
                self.ext.vqro.store.entries = rows
                writes = len(self.ext.vqro.store.writes)
                self.ext.vqro._command_context.invocation = None
                self.f.service = TaskingService(self.ext)
                self.f.service.bootstrap()
                status = self.f.callback("status", {})
                self.assertFalse(status["available"])
                self.assertEqual(status["error"]["kind"], "authority_invalid")
                self.assertEqual(self.ext.vqro.store.snapshot(), rows)
                self.assertEqual(self.ext.vqro.store.get("meta"), original["meta"])
                self.assertEqual(len(self.ext.vqro.store.writes), writes)

    def test_marker_catalogue_link_is_rechecked_on_full_prospective_state(self):
        plan, _ = self.freeze()
        self.action("export", plan, 20)
        self.action("free", plan, 30)
        rows = self.ext.vqro.store.snapshot()
        changed = copy.deepcopy(rows)
        changed[task_key("one")]["value"][11] = 0
        with self.assertRaises(PolicyError) as error:
            self.f.service.engine._preflight(changed, rows, self.ext.entries, funded=True)
        self.assertEqual(error.exception.kind, "authority_invalid")
        self.assertEqual(self.ext.vqro.store.snapshot(), rows)

    def test_unstamped_legacy_receipts_fail_closed_without_inventing_a_cut(self):
        row = self.ext.vqro.store.get("op/0")
        value = row["value"][:-1]
        self.ext.vqro.store.apply([{"op": "set", "key": "op/0", "value": value, "expect": row["version"]}], control=True)
        before = self.ext.vqro.store.snapshot()
        self.ext.vqro._command_context.invocation = None
        self.f.service = TaskingService(self.ext)
        self.f.service.bootstrap()
        status = self.f.callback("status", {})
        self.assertFalse(status["available"])
        self.assertEqual(status["error"]["kind"], "authority_invalid")
        self.assertEqual(self.ext.vqro.store.snapshot(), before)

    def test_unencodable_configuration_cut_never_silently_defaults_or_reuses_id(self):
        self.stamp(2**64)
        before = self.ext.vqro.store.snapshot()
        args = {"op": self.op(), "action": "freeze", "project": "p", "tasks": []}
        with self.assertRaises(VqroError) as error:
            self.f.callback("export", args)
        self.assertEqual(error.exception.kind, "configuration_unavailable")
        self.assertFalse(self.f.callback("status", {})["available"])
        self.assertEqual(self.ext.vqro.store.snapshot(), before)
        self.stamp(10)
        with self.assertRaises(VqroError) as error:
            self.f.callback("export", args)
        self.assertEqual(error.exception.kind, "unavailable")

    def test_maximum_cut_width_receipt_and_future_catalogue_are_prefunded(self):
        cut = admission_cut({"configuration": {"epoch": "e" * 32, "seq": 2**64 - 1},
                             "incarnation": "f" * 32, "at_ms": 2**53 - 1})
        receipt = [0, "f" * 64, "e" * 64, "d" * 64,
                   {"result": {"plan": "f" * 64, "state": "unknown", "error": "export_io"}}, cut]
        self.assertEqual(record_bytes("op/1023", receipt), 505)
        self.assertLessEqual(record_bytes("op/1023", receipt), 512)
        self.assertEqual(cut_view(cut)["configuration"]["seq"], 2**64 - 1)
        # Current one-cut data would fit, but the complete eight-cut catalogue
        # would not: refuse before any file is written or source is frozen.
        directory = Path(self.root.name)
        for n in range(4):
            directory = directory / (str(n) + "x" * 199)
            directory.mkdir()
        with self.assertRaises(VqroError) as error:
            self.freeze(destination=str(directory), host="\x00" * 256)
        self.assertEqual(error.exception.kind, "too_large")
        self.assertEqual(list(directory.iterdir()), [])
        self.assertEqual(self.f.service.engine.status()["occupancy"], {"retained_tasks": 2, "archive_markers": 0})


if __name__ == "__main__":
    unittest.main()
