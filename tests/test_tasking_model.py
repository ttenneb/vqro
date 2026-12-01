"""Task semantics over the real queue/CAS seam and private memory storage."""
from pathlib import Path
import tempfile
import threading
import unittest

import test_tasking_authority as foundation
from coordination_policy import PolicyError
from tasking_authority import TaskAuthority, cut_view, digest, task_key
from tasking_exports import TaskExports
from tasking_model import Tasks, definition

OWNER = foundation.OWNER


class TaskFixture(unittest.TestCase):
    def setUp(self):
        self.f = foundation.AuthorityTests()
        self.f.setUp()
        self.engine = self.f.engine
        self.tasks = Tasks(self.engine)
        self.counter = 0

    def op(self):
        self.counter += 1
        return self.engine.status()["epoch"] + ":model-" + str(self.counter)

    def rejects(self, kind, fn, *args, **kwargs):
        self.f.rejects(kind, fn, *args, **kwargs)

    def row(self, identifier):
        return self.engine.get(identifier)

    def create_args(self, identifier, **extra):
        return {"op": self.op(), "submission": self.engine.status()["epoch"] + ":submission-" + identifier,
                "id": identifier, "project": "p", "title": "Deliver " + identifier[:16],
                "owner": "p:worker", "reviewer": "p:reviewer", "graph": self.engine.status()["graph"], **extra}

    def create(self, identifier, **extra):
        return self.tasks.run("create", self.create_args(identifier, **extra), OWNER)

    def edit_args(self, identifier, changes, **extra):
        return {"op": self.op(), "id": identifier, "project": "p", "expect": self.row(identifier)["version"],
                "graph": self.engine.status()["graph"], "changes": changes, "reason": "Explicit definition decision", **extra}

    def edit(self, identifier, changes, **extra):
        return self.tasks.run("edit", self.edit_args(identifier, changes, **extra), OWNER)


class DefinitionTests(TaskFixture):
    def test_create_is_open_attributed_and_explicit_reviewer_without_invocation(self):
        result = self.create("one", owner=None)
        self.assertEqual(result, {"task_sha256": digest("one"), "state": "open"})
        task = self.row("one")["value"]
        self.assertEqual(task["created_by"], "p:owner")
        self.assertIsNone(task["owner"])
        self.assertEqual(task["reviewer"], "p:reviewer")
        self.assertIsNone(task["claim"])
        self.assertIsNone(task["candidate"])
        self.assertEqual(task["definition_digest"], digest(definition(task)))
        self.assertEqual(self.engine.status()["graph"], 1)
        self.rejects("invalid", self.create, "no-reviewer", reviewer=None)

    def test_submission_repeat_conflict_and_restart_never_recreate_work(self):
        args = self.create_args("one")
        self.tasks.run("create", args, OWNER)
        repeat = dict(args, op=self.op(), graph=self.engine.status()["graph"])
        self.assertTrue(self.tasks.run("create", repeat, OWNER)["duplicate"])
        self.rejects("conflict", self.tasks.run, "create", dict(repeat, op=self.op(), id="different"), OWNER)
        self.assertIsNone(self.row("different"))
        self.engine = TaskAuthority(self.engine.store, snapshot=self.f.snapshot)
        self.f.engine = self.engine
        self.tasks = Tasks(self.engine)
        self.rejects("expired_submission", self.tasks.run, "create", dict(args, op=self.op(), graph=self.engine.status()["graph"]), OWNER)
        self.assertEqual(self.engine.status()["occupancy"]["retained_tasks"], 1)

    def test_latest_definition_cut_is_funded_and_survives_restart(self):
        self.create("one")
        created = self.row("one")["value"]["decision"]
        self.assertEqual(cut_view(created[3])["configuration"]["seq"], 1)
        self.f.stamp["seq"] = 20
        self.edit("one", {"criteria": "A recorded definition update"})
        edited = self.row("one")["value"]["decision"]
        self.assertEqual(cut_view(edited[3])["configuration"]["seq"], 20)
        self.assertEqual(edited[1], digest("p:owner"))
        self.engine = TaskAuthority(self.engine.store, snapshot=self.f.snapshot)
        self.assertEqual(self.engine.get("one")["value"]["decision"], edited)
        self.assertNotEqual(self.engine.status()["incarnation"], cut_view(edited[3])["incarnation"])

    def test_thirty_two_exact_max_length_prerequisites_fit_the_funded_definition(self):
        ids = []
        for n in range(32):
            identifier = f"d{n:02}" + "x" * 61
            ids.append(identifier)
            self.create(identifier)
        self.create("hub", title="Hub", blocked_by=ids)
        self.assertEqual(len(self.row("hub")["value"]["blocked_by"]), 32)
        self.rejects("invalid", self.edit, "hub", {"blocked_by": ids + ["hub"]})

    def test_body_identity_and_native_completion_are_not_task_authority(self):
        self.create("one", created_by="p:forged", principal="p:forged", state="accepted",
                    native_refs=[{"provenance": "asserted", "kind": "plan", "id": "native", "state": "done"}])
        task = self.row("one")["value"]
        self.assertEqual(task["created_by"], "p:owner")
        self.assertEqual(task["state"], "open")
        self.assertIsNone(task["acceptance"])

    def test_dependency_and_hierarchy_validation_reject_absent_cross_project_and_cycles(self):
        self.create("one")
        self.create("two", parent="one", blocked_by=["one"])
        self.rejects("not_found", self.create, "missing", blocked_by=["absent"])
        self.rejects("cycle", self.create, "self", blocked_by=["self"])
        self.rejects("cycle", self.create, "duplicate", blocked_by=["one", "one"])
        self.create("foreign", project="q")
        self.rejects("project_mismatch", self.edit, "one", {"blocked_by": ["foreign"]})
        self.rejects("cycle", self.edit, "one", {"blocked_by": ["two"]})
        self.rejects("cycle", self.edit, "one", {"parent": "two"})
        self.assertEqual(self.row("one")["value"]["blocked_by"], [])

    def test_opposite_edge_race_has_one_commit_and_stale_graph_never_partially_applies(self):
        self.create("one")
        self.create("two")
        requests = [self.edit_args("one", {"blocked_by": ["two"]}), self.edit_args("two", {"blocked_by": ["one"]})]
        barrier, results = threading.Barrier(3), []
        def run(args):
            barrier.wait()
            try:
                self.tasks.run("edit", args, OWNER)
                results.append("committed")
            except PolicyError as error:
                results.append(error.kind)
        threads = [threading.Thread(target=run, args=(args,)) for args in requests]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(results), ["committed", "conflict"])
        edges = [self.row(name)["value"]["blocked_by"] for name in ("one", "two")]
        self.assertEqual(sum(bool(row) for row in edges), 1)

    def test_definition_edit_fences_active_work_but_reviewer_transfer_preserves_submitted_result(self):
        self.create("one")
        row = self.row("one")
        task = row["value"]
        # Inject lifecycle fixtures privately; no raw-state public command exists.
        task.update(state="active", claim={"generation": 3}, attempt_generation=3)
        self.engine.store.apply([{"op": "set", "key": task_key("one"), "value": task, "expect": row["version"]}], control=True)
        self.edit("one", {"criteria": "New explicit criterion"})
        task = self.row("one")["value"]
        self.assertEqual(task["state"], "open")
        self.assertIsNone(task["claim"])
        self.assertEqual(task["attempt_generation"], 4)
        self.assertEqual(task["definition_rev"], 2)
        row = self.row("one")
        task = row["value"]
        task.update(state="submitted", candidate="a" * 64, reports=[{"id": "candidate-fixture"}])
        self.engine.store.apply([{"op": "set", "key": task_key("one"), "value": task, "expect": row["version"]}], control=True)
        self.edit("one", {"reviewer": "p:replacement"})
        after = self.row("one")["value"]
        self.assertEqual(after["candidate"], task["candidate"])
        self.assertEqual(after["reports"], task["reports"])
        self.assertEqual(after["state"], "submitted")
        self.assertEqual(after["definition_rev"], 2)
        self.assertEqual(after["changes"][-1][1], "reviewer")
        self.rejects("invalid", self.edit, "one", {"state": "accepted"})

    def test_partition_bounds_refuse_without_truncating_or_changing_authority(self):
        self.create("one")
        before = self.row("one")
        self.rejects("too_large", self.edit, "one", {"description": "x" * 4096})
        self.assertEqual(self.row("one"), before)
        self.rejects("invalid", self.create, "many", native_refs=[{"provenance": "asserted"}] * 5)
        self.rejects("invalid", self.create, "unknown-hold", hold={"reason": "waiting", "next_action": "review", "timer": True})

    def test_archived_parent_edges_are_verified_not_treated_as_an_empty_graph(self):
        self.create("one")
        self.create("two", parent="one", owner="p:owner", reviewer="p:owner")
        claimed = self.tasks.run("claim", {"op": self.op(), "id": "two", "project": "p", "expect": self.row("two")["version"]}, OWNER)
        self.tasks.run("submit", {"op": self.op(), "id": "two", "project": "p", "expect": self.row("two")["version"],
                                  "generation": claimed["generation"], "incarnation": claimed["incarnation"], "definition_rev": 1,
                                  "report": {"id": "exact-report", "summary": "Private fixture result", "outcome": "candidate",
                                             "manifest": {"sha256": "f" * 64, "host": "fixture", "locator": "assertion:result"}}}, OWNER)
        self.tasks.run("decide", {"op": self.op(), "id": "two", "project": "p", "expect": self.row("two")["version"],
                                  "definition_rev": 1, "candidate": self.row("two")["value"]["candidate"], "action": "accept",
                                  "reason": "Explicit private owner review", "override": True}, OWNER)
        exports = TaskExports(self.engine)
        with tempfile.TemporaryDirectory() as directory:
            plan = exports.run({"op": self.op(), "project": "p", "action": "freeze", "tasks": [{"id": "two", "expect": self.row("two")["version"]}],
                                "destination": directory, "host": "explicit-fixture"}, OWNER)["plan"]
            for action in ("export", "free"):
                plan_row = exports.run({"action": "inspect", "plan": plan}, OWNER)
                exports.run({"op": self.op(), "action": action, "plan": plan, "expect": plan_row["version"], "project": "p"}, OWNER)
            self.rejects("cycle", self.edit, "one", {"parent": "two"})
            self.assertEqual(self.row("one")["value"]["parent"], None)
            Path(directory, plan + ".json").unlink()
            self.rejects("dependency_unavailable", self.edit, "one", {"parent": "two"})


if __name__ == "__main__":
    unittest.main()
