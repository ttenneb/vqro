"""Private explicit archive/funding fixtures; no native effects or live state."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import test_tasking_authority as fixtures
from coordination_policy import PolicyError
from coordination_store import StoreError
from tasking_authority import TaskAuthority, SETTINGS, digest, task_key, record_bytes
from tasking_exports import TaskExports, make_marker
import tasking_exports


def catalogue_stub(archive, manifest):
    return {"archive": archive, "manifest_hash": manifest, "host": "fixture", "locator": "/unavailable",
            "cuts": [["free", "f" * 64, "e" * 64, [0, "epoch", "1", "f" * 32, "1"]]]}


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.AuthorityTests()
        self.fixture.setUp()
        self.engine = self.fixture.engine
        self.exports = TaskExports(self.engine)
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.counter = 0

    def op(self):
        self.counter += 1
        return self.engine.status()["epoch"] + ":export-" + str(self.counter)

    def rejects(self, kind, fn, *args, **kwargs):
        self.fixture.rejects(kind, fn, *args, **kwargs)

    def task(self, identifier="one", project="p"):
        acceptance = [0, "p:reviewer", "1" * 64, "2" * 64, "3" * 64, "4" * 64, 1000, "reviewed"]
        self.fixture.put(identifier, project=project, extra={"state": "accepted", "acceptance": acceptance,
                         "created_by": "p:worker", "submission": "recorded-submission", "superseded_by": None})
        return self.engine.get(identifier)

    def freeze(self, identifiers=("one",), project="p"):
        return self.exports.run({"op": self.op(), "action": "freeze", "project": project,
                                 "tasks": [{"id": identifier, "expect": self.engine.get(identifier)["version"]}
                                           for identifier in identifiers],
                                 "destination": self.root.name, "host": "explicit-test-authority"}, fixtures.OWNER)

    def inspect(self, plan):
        return self.exports.run({"action": "inspect", "plan": plan}, {"principal": "undeclared"})

    def action(self, action, plan, *, operation=None):
        row = self.inspect(plan)
        args = {"op": operation or self.op(), "action": action, "plan": plan,
                "expect": row["version"], "project": "p"}
        return self.exports.run(args, fixtures.OWNER)

    def test_verified_export_free_is_atomic_and_marker_keeps_project_and_acceptance(self):
        source = self.task()
        frozen = self.freeze()["plan"]
        self.assertEqual(self.action("export", frozen)["state"], "exported")
        plan = self.inspect(frozen)["value"]
        self.assertTrue(Path(plan["locator"]).is_file())
        self.assertEqual(self.action("free", frozen)["state"], "freed")
        marker = self.engine.get("one")["value"]
        self.assertEqual(marker[1], "one")
        self.assertEqual(marker[3], source["value"]["acceptance"][3])
        self.assertEqual(marker[4], digest(source["value"]["acceptance"]))
        self.assertEqual(marker[10], digest("p"))
        self.engine.require_project("one", "p")
        self.rejects("project_mismatch", self.engine.require_project, "one", "different")
        self.assertIsNone(self.inspect(frozen))
        self.assertIsNotNone(self.engine.store.get("archive/" + frozen))
        changes = {row["key"] for row in self.engine.store.writes[-1]["changes"]}
        self.assertTrue({task_key("one"), "archive/" + frozen, "export/" + frozen, "meta"} <= changes)

    def test_worst_escaped_id_and_project_digest_fit_complete_one_kib_record(self):
        identifier = "\x00" * 64
        task = {"id": identifier, "project": "\x00" * 128, "state": "cancelled", "created_by": "\x00" * 256,
                "submission": "submission", "superseded_by": "\x00" * 64}
        value = make_marker(task, "f" * 64, "f" * 64)
        # Cancelled records normally have null report/acceptance; fill them too
        # to exercise the most conservative complete-record envelope.
        value[3] = value[4] = "f" * 64
        self.assertEqual(record_bytes(task_key(identifier), value), 1012)
        self.assertLessEqual(record_bytes(task_key(identifier), value), 1024)
        rows = {task_key(identifier): {"version": 1, "value": value},
                "archive/" + "f" * 64: {"version": 1, "value": catalogue_stub("f" * 64, "f" * 64)}}
        self.engine._validate(rows)
        value[10] = None
        self.rejects("authority_invalid", self.engine._validate, rows)

    def test_frozen_records_cannot_change_and_abort_only_releases_the_freeze(self):
        source = self.task()
        plan = self.freeze()["plan"]
        def change(tx, policy, decision):
            task = tx.get(task_key("one"))
            task["state"] = "open"
            tx.put(task_key("one"), task, expect=source["version"])
            return {"state": "open"}
        self.rejects("frozen", self.engine.mutate, "fixture.reopen", {"op": self.op()}, fixtures.OWNER,
                     right="task.manage", project="p", plan=change)
        self.assertEqual(self.engine.get("one"), source)
        self.assertEqual(self.action("abort", plan)["state"], "aborted")
        self.assertEqual(self.engine.get("one"), source)

    def test_unknown_export_never_retries_and_explicit_confirm_checks_existing_bytes(self):
        self.task()
        plan = self.freeze()["plan"]
        row = self.inspect(plan)
        args = {"op": self.op(), "action": "export", "plan": plan, "expect": row["version"], "project": "p"}
        original = tasking_exports.export
        def uncertain(*args, **kwargs):
            original(*args, **kwargs)
            raise OSError("acknowledgement lost after durable file")
        with patch("tasking_exports.export", side_effect=uncertain) as effect:
            result = self.exports.run(args, fixtures.OWNER)
            self.assertEqual(result["state"], "unknown")
            self.assertEqual(self.exports.run(args, fixtures.OWNER), result)
            self.assertEqual(effect.call_count, 1)
        self.assertIsInstance(self.engine.get("one")["value"], dict)
        self.rejects("conflict", self.action, "free", plan)
        self.assertEqual(self.action("confirm", plan)["state"], "exported")
        self.assertEqual(self.action("free", plan)["state"], "freed")

    def test_missing_changed_or_uncertain_archive_never_frees_source(self):
        source = self.task()
        plan = self.freeze()["plan"]
        with patch("tasking_exports.export", side_effect=OSError("no write")):
            self.assertEqual(self.action("export", plan)["state"], "unknown")
        self.assertEqual(self.action("confirm", plan)["state"], "unknown")
        self.assertEqual(self.engine.get("one"), source)
        self.action("abort", plan)
        plan = self.freeze()["plan"]
        self.action("export", plan)
        path = Path(self.inspect(plan)["value"]["locator"])
        path.write_text("changed archive")
        self.rejects("archive_unavailable", self.action, "free", plan)
        self.assertEqual(self.engine.get("one"), source)

    def test_funded_free_survives_invalid_or_lowered_admission_settings(self):
        self.task()
        plan = self.freeze()["plan"]
        self.fixture.entries[SETTINGS] = {"version": 1, "value": None}
        self.assertEqual(self.action("export", plan)["state"], "exported")
        self.assertEqual(self.action("free", plan)["state"], "freed")
        self.assertEqual(self.engine.status()["occupancy"], {"retained_tasks": 0, "archive_markers": 1})
        self.assertIsNone(self.engine.status()["limits"]["effective"])

    def test_uncertain_free_adopts_markers_and_restart_never_repeats_file_effects(self):
        self.task()
        plan = self.freeze()["plan"]
        self.action("export", plan)
        self.engine.store.fault = "after"
        with self.assertRaises(StoreError):
            self.action("free", plan)
        self.assertIsInstance(self.engine.get("one")["value"], list)
        self.engine = TaskAuthority(self.engine.store, snapshot=self.fixture.snapshot)
        self.exports = TaskExports(self.engine)
        self.assertIsInstance(self.engine.get("one")["value"], list)
        self.assertIsNone(self.inspect(plan))
        self.assertIsNotNone(self.engine.store.get("archive/" + plan))

    def test_plan_marker_and_catalogue_caps_refuse_before_filesystem_effects(self):
        for identifier in ("one", "two", "three"):
            self.task(identifier)
        self.freeze(("one",))
        self.freeze(("two",))
        self.rejects("quota", self.freeze, ("three",))
        self.assertEqual(list(Path(self.root.name).iterdir()), [])
        self.setUp()
        self.task()
        self.fixture.entries[SETTINGS] = {"version": 1, "value": {"retained_tasks": 1024, "archive_markers": 1}}
        self.task("two")
        self.freeze(("one",))
        self.rejects("quota", self.freeze, ("two",))
        self.assertEqual(list(Path(self.root.name).iterdir()), [])

    def test_catalogue_capacity_and_sixteen_task_plan_bound_refuse_before_effects(self):
        self.task()
        ops = []
        for n in range(32):
            identifier = digest(n)
            ops.append({"op": "set", "key": "archive/" + identifier, "expect": 0,
                        "value": {"archive": identifier, "manifest_hash": "f" * 64,
                                  "host": "fixture", "locator": "/explicit-unavailable",
                                  "cuts": [["free", "f" * 64, "e" * 64, [0, "epoch", "1", "f" * 32, "1"]]]}})
        self.engine.store.apply(ops, control=True)
        self.rejects("quota", self.freeze)
        self.assertEqual(list(Path(self.root.name).iterdir()), [])
        self.rejects("invalid", self.exports.run, {"op": self.op(), "action": "freeze", "project": "p",
                     "tasks": [{"id": "one", "expect": 1}] * 17,
                     "destination": self.root.name, "host": "fixture"}, fixtures.OWNER)

    def test_ordinary_edits_fit_at_both_selected_maxima_and_growth_refuses_whole(self):
        rows = self.engine.store.view()
        for n in range(1100):
            identifier = "full-" + str(n)
            rows[task_key(identifier)] = {"version": 1, "value": {"kind": "task", "id": identifier, "project": "p"}}
        for n in range(512):
            identifier = "marker-" + str(n)
            task = {"id": identifier, "project": "p", "state": "cancelled"}
            rows[task_key(identifier)] = {"version": 1, "value": make_marker(task, "f" * 64, "e" * 64)}
        rows["archive/" + "f" * 64] = {"version": 1, "value": catalogue_stub("f" * 64, "e" * 64)}
        settings = {SETTINGS: {"version": 1, "value": {"retained_tasks": 1100, "archive_markers": 512}}}
        self.engine._preflight(rows, rows, settings)
        overflow = copy.deepcopy(rows)
        overflow[task_key("extra")] = {"version": 1, "value": {"kind": "task", "id": "extra", "project": "p"}}
        self.rejects("quota", self.engine._preflight, overflow, rows, settings)


if __name__ == "__main__":
    unittest.main()
