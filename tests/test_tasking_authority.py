"""Storage/authority component fixtures; no task lifecycle conformance claim."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
from coordination_policy import PolicyError
from coordination_store import MemoryStore, OperationalStore, StoreError
from tasking_authority import (TaskAuthority, Transaction, DOMAIN_BYTES, DOMAIN_RECORDS,
                               SETTINGS, WINDOW, digest, task_key, record_bytes)


OWNER = {"principal": "p:owner", "actor": "p:owner", "author": "client:fixture"}


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        self.entries = {"doc/principals/owner": {"version": 1, "value": "p:owner"}}
        self.stamp = {"epoch": "configuration", "seq": 1}
        self.store = MemoryStore(byte_limit=DOMAIN_BYTES, record_limit=DOMAIN_RECORDS, domain="tasking")
        self.engine = TaskAuthority(self.store, snapshot=self.snapshot, clock=lambda: 1000)
        self.counter = 0

    def snapshot(self):
        return copy.deepcopy(self.entries), {}, dict(self.stamp)

    def op(self):
        self.counter += 1
        return self.engine.status()["epoch"] + ":" + str(self.counter)

    def rejects(self, kind, function, *args, **kwargs):
        with self.assertRaises(PolicyError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.kind, kind)

    def put(self, identifier, *, operation=None, context=OWNER, project="p", extra=None):
        args = {"op": operation or self.op(), "id": identifier}
        value = {"kind": "task", "id": identifier, "project": project, "state": "open", **(extra or {})}
        def plan(tx, policy, decision):
            value["decision"] = decision
            tx.put(task_key(identifier), value, expect=0)
            return {"task_sha256": digest(identifier)}
        return self.engine.mutate("fixture.admit", args, context, right="task.create", project=project, plan=plan)

    def test_reuses_store_registration_without_changing_coordination_default(self):
        calls = []
        def call(method, params):
            calls.append((method, params))
            if method == "operational.snapshot":
                return {"entries": {}, "limits": {"bytes": DOMAIN_BYTES, "records": DOMAIN_RECORDS}}
            return {}
        task_store = OperationalStore(call, domain="tasking", requested_bytes=DOMAIN_BYTES)
        task_store.register()
        self.assertEqual(calls[0], ("operational.register", {"name": "tasking", "bytes": DOMAIN_BYTES}))
        calls.clear()
        OperationalStore(call).register()
        self.assertEqual(calls[0], ("operational.register", {"name": "coord", "bytes": 4 * 1024 * 1024}))
        self.assertFalse(any(method == "workspace.apply" for method, _ in calls))

    def test_old_physical_capacity_and_missing_meta_fail_without_reset(self):
        old = MemoryStore()
        self.rejects("capacity_unavailable", TaskAuthority, old, snapshot=self.snapshot)
        corrupt = MemoryStore(entries={"task/x": {"version": 1, "value": {"kind": "task"}}},
                              byte_limit=DOMAIN_BYTES, record_limit=DOMAIN_RECORDS)
        before = corrupt.snapshot()
        self.rejects("invalid", TaskAuthority, corrupt, snapshot=self.snapshot)
        self.assertEqual(corrupt.snapshot(), before)

    def test_receipt_repeat_conflict_and_atomic_task_commit(self):
        operation = self.op()
        result = self.put("one", operation=operation)
        writes = len(self.store.writes)
        self.assertEqual(self.put("one", operation=operation), result)
        self.assertEqual(len(self.store.writes), writes)
        self.rejects("conflict", self.put, "different", operation=operation)
        self.assertIsNone(self.engine.get("different"))
        self.assertEqual(set(change["key"] for change in self.store.writes[-1]["changes"]),
                         {"meta", "op/0", task_key("one")})
        self.assertLessEqual(record_bytes("op/0", self.store.get("op/0")["value"]), 512)

    def test_restart_fences_old_ids_without_replaying_or_changing_claim_evidence(self):
        operation = self.op()
        self.put("one", operation=operation, extra={"claim": {"generation": 7, "incarnation": self.engine.status()["incarnation"]}})
        before = self.engine.get("one")
        incarnation = self.engine.status()["incarnation"]
        self.engine = TaskAuthority(self.store, snapshot=self.snapshot)
        self.assertNotEqual(self.engine.status()["incarnation"], incarnation)
        self.assertEqual(self.engine.get("one"), before)
        self.rejects("expired_operation", self.put, "different", operation=operation + "-lost")
        self.assertIsNone(self.engine.get("different"))
        self.assertIsInstance(self.engine.operation("p:owner", operation), list)

    def test_window_rollover_does_not_change_authority_incarnation_or_recreate_evicted_ids(self):
        operation = self.op()
        self.put("one", operation=operation)
        meta_row = self.store.get("meta")
        meta = meta_row["value"]
        meta["count"] = WINDOW - 1
        self.store.apply([{"op": "set", "key": "meta", "value": meta, "expect": meta_row["version"]}], control=True)
        incarnation = self.engine.status()["incarnation"]
        old_epoch = self.engine.status()["epoch"]
        self.put("last")
        self.assertNotEqual(self.engine.status()["epoch"], old_epoch)
        self.assertEqual(self.engine.status()["incarnation"], incarnation)
        self.put("overwrites-slot-zero")
        self.assertEqual(self.engine.operation("p:owner", operation), {"state": "expired"})
        self.rejects("expired_operation", self.put, "one", operation=operation)

    def test_config_lower_raise_up_invalid_and_undo_preserve_authority(self):
        self.put("one")
        saved = self.engine.get("one")
        self.entries[SETTINGS] = {"version": 1, "value": {"retained_tasks": 1, "archive_markers": 1}}
        operation = self.op()
        self.rejects("quota", self.put, "two", operation=operation)
        self.entries[SETTINGS]["value"]["retained_tasks"] = 1100
        self.rejects("quota", self.put, "two", operation=operation)  # Cached refusal, not implicit retry.
        self.put("two")
        for value in ({}, None, {"retained_tasks": True, "archive_markers": 256},
                      {"retained_tasks": 1101, "archive_markers": 512}):
            self.entries[SETTINGS]["value"] = value
            self.rejects("invalid_settings", self.put, "refused")
            self.assertEqual(self.engine.get("one"), saved)
            self.assertIsNone(self.engine.get("refused"))
        del self.entries[SETTINGS]  # Ordinary settings undo, no protected evidence undo.
        self.put("three")
        self.assertEqual(self.engine.get("one"), saved)
        self.assertEqual(self.engine.status()["occupancy"]["retained_tasks"], 3)

    def test_before_and_after_faults_stop_admission_until_confirmed_restart(self):
        for fault, adopted in (("before", False), ("after", True)):
            with self.subTest(fault=fault):
                self.setUp()
                self.store.fault = fault
                with self.assertRaises(StoreError):
                    self.put("uncertain")
                self.assertEqual(self.engine.get("uncertain") is not None, adopted)
                self.rejects("unavailable", self.put, "new")
                self.engine = TaskAuthority(self.store, snapshot=self.snapshot)
                self.put("recovered")
                self.assertEqual(self.engine.get("uncertain") is not None, adopted)

    def test_fresh_queue_head_authority_cut_records_stamp_and_later_revocation_cannot_recall_it(self):
        grant = "doc/agents/grants/worker"
        self.entries[grant] = {"version": 1, "value": {"who": "p:worker", "can": ["task.create"], "on": "project:p"}}
        worker = {"principal": "p:worker"}
        self.put("permitted", context=worker)
        def plan(tx, policy, decision):
            del self.entries[grant]
            self.stamp["seq"] = 2
            tx.put(task_key("authorized-before-revoke"), {"kind": "task", "id": "authorized-before-revoke",
                   "project": "p", "decision": decision}, expect=0)
            return {"state": "recorded"}
        self.engine.mutate("fixture.cut", {"op": self.op()}, worker, right="task.create", project="p", plan=plan)
        self.assertEqual(self.engine.get("authorized-before-revoke")["value"]["decision"]["configuration"]["seq"], 1)
        self.rejects("no_grant", self.put, "after-revoke", context=worker)
        self.rejects("no_grant", self.put, "undeclared", context={"principal": "undeclared"})

    def test_pages_bind_revision_and_never_consume(self):
        for n in range(3):
            self.put("id" + str(n))
        page = self.engine.list(limit=1)
        self.assertEqual(len(page["items"]), 1)
        self.assertIsNotNone(page["next"])
        self.assertEqual(self.engine.list(limit=1), page)
        next_page = self.engine.list(after=page["next"], revision=page["revision"], limit=1)
        self.assertNotEqual(page["items"], next_page["items"])
        self.put("later")
        self.rejects("conflict", self.engine.list, after=page["next"], revision=page["revision"])


if __name__ == "__main__":
    unittest.main()
