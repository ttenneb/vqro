"""Explicit terminal escape and successor semantics at history/admission bounds."""
import copy
from pathlib import Path
import tempfile
import unittest

import test_tasking_lifecycle as lifecycle
from coordination_policy import PolicyError
from tasking_authority import SETTINGS, TaskAuthority, Transaction, canonical, digest, record_bytes, successor_id, task_key
from tasking_exports import TaskExports
from tasking_model import MAX, Tasks

OWNER = lifecycle.OWNER
WORKER = lifecycle.WORKER
REVIEWER = lifecycle.REVIEWER


class ClosureTests(unittest.TestCase):
    def setUp(self):
        self.w = lifecycle.LifecycleTests()
        self.w.setUp()
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)

    def close(self, action, identifier="one", **extra):
        row = self.w.row(identifier)
        args = {"op": self.w.op(), "id": identifier, "project": "p", "expect": row["version"],
                "graph": self.w.engine.status()["graph"], "action": action,
                "reason": "Explicit manager decision", "reason_digest": digest("preserved explanation"), **extra}
        return self.w.tasks.run("close", args, OWNER)

    def export(self, identifier="one"):
        exports = TaskExports(self.w.engine)
        row = self.w.row(identifier)
        plan = exports.run({"op": self.w.op(), "action": "freeze", "project": "p",
                            "tasks": [{"id": identifier, "expect": row["version"]}],
                            "destination": self.root.name, "host": "explicit-fixture"}, OWNER)["plan"]
        for action in ("export", "free"):
            current = exports.run({"action": "inspect", "plan": plan}, OWNER)
            exports.run({"op": self.w.op(), "action": action, "plan": plan, "expect": current["version"], "project": "p"}, OWNER)
        return plan

    def successor(self, identifier="next"):
        return self.w.create_args(identifier)

    def test_history_ceiling_seal_preserves_all_reports_and_admin_decisions(self):
        self.w.create("one")
        for n in range(8):
            self.w.edit("one", {"criteria": str(n)}, reason="r")
        self.w.action("claim")
        for n in range(8):
            report = self.w.report(str(n), "blocked", summary="x", manifest={"sha256": "f" * 64, "host": "f", "locator": "x"})
            self.w.action("report", report=report)
        before = self.w.row("one")["value"]
        self.w.rejects("successor_required", self.w.action, "submit", report=self.w.report("overflow"))
        self.w.rejects("successor_required", self.w.edit, "one", {"title": "overflow"})
        self.close("seal")
        after = self.w.row("one")["value"]
        self.assertEqual(after["reports"], before["reports"])
        self.assertEqual(after["changes"], before["changes"])
        self.assertEqual(after["state"], "cancelled")
        self.assertIsNone(after["claim"])
        self.assertIsNone(after["candidate"])
        self.assertLessEqual(len(canonical({"closure": after["closure"]})), 768)

    def test_full_board_combined_successor_refuses_whole_but_seal_export_late_link_work(self):
        self.w.create("one")
        self.w.action("claim")
        self.w.f.entries[SETTINGS] = {"version": 1, "value": {"retained_tasks": 1, "archive_markers": 256}}
        before = self.w.row("one")
        self.w.rejects("quota", self.close, "supersede", successor=self.successor())
        self.assertEqual(self.w.row("one"), before)
        self.assertIsNone(self.w.row("next"))
        self.close("seal")
        archive = self.export()
        marker_before = self.w.row("one")["value"]
        self.close("supersede", successor=self.successor())
        marker = self.w.row("one")["value"]
        new = self.w.row("next")["value"]
        self.assertEqual(marker[5], "cancelled")
        self.assertTrue(marker[6])
        self.assertEqual(marker[7], digest("next"))
        self.assertEqual(marker[8:], marker_before[8:])  # Pinned manifest/project/free-cut unchanged.
        self.assertEqual(new["supersedes"], "one")
        self.assertEqual(new["supersedes_reason"], digest("preserved explanation"))
        self.assertEqual(new["state"], "open")
        self.assertIsNone(new["claim"])
        self.assertIsNotNone(self.w.engine.store.get("archive/" + archive))
        self.w.rejects("conflict", self.close, "supersede", successor=self.successor("another"))

    def test_accepted_source_supersession_preserves_acceptance_and_blocks_dependents_without_archive(self):
        self.w.complete("one")
        self.w.create("consumer", blocked_by=["one"])
        self.w.action("claim", "consumer")
        accepted = copy.deepcopy(self.w.row("one")["value"]["acceptance"])
        self.close("supersede", successor=self.successor())
        source = self.w.row("one")["value"]
        self.assertEqual(source["state"], "accepted")
        self.assertEqual(source["acceptance"], accepted)
        self.assertEqual(successor_id(source), "next")
        self.w.rejects("dependency_changed", self.w.submit, "consumer")
        archive = self.export()
        Path(self.root.name, archive + ".json").unlink()
        self.w.engine = TaskAuthority(self.w.engine.store, snapshot=self.w.f.snapshot)
        self.w.f.engine = self.w.engine
        self.w.tasks = Tasks(self.w.engine)
        marker = self.w.row("one")["value"]
        self.assertTrue(marker[6])
        self.assertEqual(marker[7], digest("next"))
        # Old active claims reconcile first; then the changed dependency still blocks.
        self.w.rejects("dependency_changed", self.w.action, "reconcile", "consumer", action="confirm")
        tx = Transaction(self.w.engine.store.view())
        self.w.rejects("blocked", self.w.tasks._basis, tx, self.w.row("consumer")["value"])

    def test_reopen_preserves_historical_acceptance_and_requires_explicit_basis_revalidation(self):
        self.w.complete("one")
        self.w.create("consumer", blocked_by=["one"])
        self.w.action("claim", "consumer")
        original = copy.deepcopy(self.w.row("one")["value"]["acceptance"])
        self.close("reopen")
        reopened = self.w.row("one")["value"]
        self.assertEqual(reopened["state"], "open")
        self.assertIsNone(reopened["acceptance"])
        self.assertEqual(reopened["history"][-1]["acceptance"], original)
        self.w.rejects("dependency_changed", self.w.submit, "consumer")
        self.w.action("claim")
        self.w.submit(report_id="replacement")
        self.w.action("decide", who=REVIEWER, action="accept", reason="New exact result")
        self.w.rejects("dependency_changed", self.w.submit, "consumer")
        self.close("revalidate", "consumer")
        self.w.submit("consumer")
        self.w.action("decide", "consumer", REVIEWER, action="accept", reason="Explicit revalidated basis")
        self.assertEqual(self.w.row("consumer")["value"]["state"], "accepted")

    def test_historical_downstream_acceptance_is_never_automatically_undone(self):
        self.w.complete("one")
        self.w.complete("consumer", blocked_by=["one"])
        before = copy.deepcopy(self.w.row("consumer"))
        self.close("reopen")
        self.assertEqual(self.w.row("consumer"), before)
        tx = Transaction(self.w.engine.store.view())
        self.w.rejects("blocked", self.w.tasks._basis, tx, before["value"])

    def test_atomic_supersession_requires_create_as_well_as_manage_and_exact_absence(self):
        self.w.create("one")
        self.w.grant("manager", "p:manager", ["task.manage"])
        manager = lifecycle.caller("p:manager")
        args = self.w.args("one", action="supersede", graph=self.w.engine.status()["graph"],
                           reason_digest=digest("why"), successor=self.successor())
        before = self.w.row("one")
        self.w.rejects("no_grant", self.w.tasks.run, "close", args, manager)
        self.assertEqual(self.w.row("one"), before)
        self.assertIsNone(self.w.row("next"))
        self.w.rejects("conflict", self.close, "supersede", successor=dict(self.successor(), expect=3))
        self.assertEqual(self.w.row("one"), before)
        self.w.create("exists")
        self.w.rejects("conflict", self.close, "supersede", successor=self.successor("exists"))

    def test_max_generation_full_encoding_and_report_candidate_survive_terminal_escape(self):
        self.w.create("one")
        self.w.action("claim")
        self.w.submit()
        before = self.w.row("one")
        task = before["value"]
        task["attempt_generation"] = MAX
        self.w.engine.store.apply([{"op": "set", "key": task_key("one"), "value": task, "expect": before["version"]}], control=True)
        reports = copy.deepcopy(task["reports"])
        self.close("seal")
        sealed = self.w.row("one")["value"]
        self.assertEqual(sealed["reports"], reports)
        self.assertEqual(sealed["attempt_generation"], MAX)
        self.assertEqual(sealed["closure"][2:4], [MAX, MAX])
        self.assertIsNone(sealed["candidate"])
        self.w.rejects("successor_required", self.close, "reopen")
        self.assertLessEqual(record_bytes(task_key("one"), sealed), 12288)


if __name__ == "__main__":
    unittest.main()
