"""Public lifecycle readiness and fail-closed pre-epoch semantic validation."""
import copy
import unittest
import test_tasking_lifecycle as lifecycle
import test_tasking_service as glue
from coordination_policy import PolicyError
from tasking import TaskingService
from tasking_authority import canonical, digest, task_key
from tasking_model import Tasks, definition
from vqro_ext import VqroError


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.w = lifecycle.LifecycleTests()
        self.w.setUp()

    def validate(self):
        Tasks.validate_records(self.w.engine.store.view())

    def test_every_generated_phase_and_historical_acceptance_remains_schema_valid(self):
        self.w.create("one")
        self.validate()
        self.w.action("claim", binding={"agent": "asserted-instance"})
        self.validate()
        self.w.action("report", report=self.w.report("failed", "failed"))
        self.validate()
        self.w.submit()
        self.validate()
        self.w.action("decide", who=lifecycle.REVIEWER, action="accept", reason="Exact report reviewed")
        self.validate()
        self.w.action("close", who=lifecycle.OWNER, action="reopen", reason="Preserve historical acceptance")
        self.validate()
        self.w.edit("one", {"criteria": "Explicit new scope"})
        self.validate()
        self.w.action("claim")
        self.validate()
        self.w.action("close", who=lifecycle.OWNER, action="seal", reason_digest="f" * 64)
        self.validate()

    def test_superseded_reopen_preserves_exact_historical_candidate_and_link(self):
        self.w.complete("one")
        self.w.action("close", who=lifecycle.OWNER, action="supersede", reason_digest="f" * 64,
                      graph=self.w.engine.status()["graph"], successor=self.w.create_args("next"))
        self.validate()
        self.w.action("close", who=lifecycle.OWNER, action="reopen", reason="Keep explicit supersession history")
        self.validate()
        task = self.w.row("one")["value"]
        self.assertEqual(task["history"][0]["candidate"], task["history"][0]["acceptance"][2])
        self.assertEqual(task["superseded_by"], "next")
        self.assertTrue(self.w.tasks.inspect("one")["derived"]["superseded"])

    def test_corrupt_full_state_is_rejected_without_mutation(self):
        self.w.complete("one")
        self.w.create("two")
        self.w.action("claim", "two")
        source = self.w.engine.store.view()
        def cycle(task):
            task["parent"] = task["id"]
            task["definition_digest"] = digest(definition(task))
        cases = [("one", lambda task: task.update(state="done")),
                 ("one", lambda task: task.update(definition_rev=True)),
                 ("one", lambda task: task.pop("decision")),
                 ("one", lambda task: task["acceptance"].__setitem__(3, "0" * 64)),
                 ("one", lambda task: task["reports"][0]["manifest"].update(sha256="A" * 64)),
                 ("two", lambda task: task["claim"].update(generation=0)),
                 ("two", lambda task: task["claim"].update(incarnation="invalid")),
                 ("two", lambda task: task["claim"].update(binding={"provenance": "observed", "value": {}})),
                 ("two", lambda task: task.update(owner=None)), ("two", cycle)]
        for identifier, corrupt in cases:
            with self.subTest(identifier=identifier, corrupt=corrupt):
                rows = copy.deepcopy(source)
                corrupt(rows[task_key(identifier)]["value"])
                before = copy.deepcopy(rows)
                with self.assertRaises(PolicyError) as caught:
                    Tasks.validate_records(rows)
                self.assertEqual(caught.exception.kind, "authority_invalid")
                self.assertEqual(rows, before)
        self.assertEqual(self.w.engine.store.view(), source)

    def test_projection_warns_without_changing_historical_downstream_acceptance(self):
        self.w.complete("one")
        self.w.complete("consumer", blocked_by=["one"])
        self.w.action("close", who=lifecycle.OWNER, action="reopen", reason="New explicit review needed")
        before = self.w.engine.store.view()
        value = self.w.tasks.inspect("consumer")
        self.assertEqual(value["entry"]["value"]["state"], "accepted")
        self.assertTrue(value["derived"]["historical_dependency_warning"])
        self.assertTrue(value["derived"]["dependency_changed"])
        self.assertFalse(value["derived"]["ready"])
        self.assertEqual(self.w.engine.store.view(), before)

    def test_filtered_empty_page_keeps_cursor_and_reads_never_mutate(self):
        self.w.create("one")
        self.w.create("two", owner=None)
        self.w.create("held", hold={"reason": "Wait", "next_action": "Inspect", "check_after_ms": 1})
        before = self.w.engine.store.view()
        page = self.w.tasks.list({"limit": 1, "owner": "p:absent"})
        self.assertEqual(page["items"], [])
        self.assertIsNotNone(page["next"])
        ready = self.w.tasks.list({"ready": True, "project": "p"})
        self.assertEqual({row["entry"]["value"]["id"] for row in ready["items"]}, {"one", "two"})
        unassigned = self.w.tasks.list({"owner": None})
        self.assertEqual([row["entry"]["value"]["id"] for row in unassigned["items"]], ["two"])
        self.assertLess(len(canonical(ready)), 256 * 1024)
        self.w.rejects("conflict", self.w.tasks.list, {"revision": ready["revision"] - 1})
        self.assertEqual(self.w.engine.store.view(), before)


class CandidateCouplingTests(unittest.TestCase):
    @staticmethod
    def corrupt(historical):
        w = lifecycle.LifecycleTests()
        w.setUp()
        w.complete("one")
        if historical:
            w.action("close", who=lifecycle.OWNER, action="reopen", reason="Preserve historical result")
        rows = w.engine.store.view()
        task = rows[task_key("one")]["value"]
        if historical:
            task["history"][0]["candidate"] = digest("not-a-retained-report")
        else:
            other = copy.deepcopy(task["reports"][0])
            other["id"] = "different-valid-candidate"
            task["reports"].append(other)
            task["acceptance"][2], task["acceptance"][3] = digest(other["id"]), digest(other)
        return rows

    def test_current_acceptance_must_identify_exact_selected_candidate(self):
        with self.assertRaises(PolicyError) as caught:
            Tasks.validate_records(self.corrupt(False))
        self.assertEqual(caught.exception.kind, "authority_invalid")

    def test_historical_candidate_must_identify_exact_retained_accepted_report(self):
        with self.assertRaises(PolicyError) as caught:
            Tasks.validate_records(self.corrupt(True))
        self.assertEqual(caught.exception.kind, "authority_invalid")

    def test_either_mismatch_refuses_boot_before_epoch_without_erasing_source(self):
        for historical in (False, True):
            with self.subTest(historical=historical):
                f = glue.ServiceTests()
                f.setUp()
                rows = self.corrupt(historical)
                f.ext.vqro.store.apply([{"op": "set", "key": key, "value": row["value"], "expect": 0}
                                       for key, row in rows.items()], control=True)
                before = f.ext.vqro.store.snapshot()
                f.service.bootstrap()
                status = f.callback("status", {})
                self.assertFalse(status["available"])
                self.assertEqual(status["error"]["kind"], "authority_invalid")
                self.assertIsNone(status["occupancy"])
                self.assertEqual(f.ext.vqro.store.snapshot(), before)
                self.assertEqual(f.callback("get", {"id": "one"})["entry"], before[task_key("one")])


class PublicSchemaTests(unittest.TestCase):
    def setUp(self):
        self.f = glue.ServiceTests()
        self.f.setUp()
        self.f.service.bootstrap()
        self.f.ext.vqro._command_context.invocation = "private-proof"
        self.counter = 0

    def op(self):
        self.counter += 1
        return self.f.callback("status", {})["epoch"] + ":public-" + str(self.counter)

    def create(self):
        status = self.f.callback("status", {})
        return self.f.callback("create", {"op": self.op(), "graph": status["graph"], "id": "one", "project": "p",
                                          "submission": status["epoch"] + ":work", "title": "Private work",
                                          "owner": "p:owner", "reviewer": "p:owner"})

    def test_public_callback_complete_restart_keeps_exact_acceptance(self):
        self.create()
        created = self.f.callback("get", {"id": "one"})["entry"]
        claimed = self.f.callback("claim", {"op": self.op(), "id": "one", "project": "p", "expect": created["version"]})
        row = self.f.callback("get", {"id": "one"})["entry"]
        self.f.callback("submit", {"op": self.op(), "id": "one", "project": "p", "expect": row["version"],
                                   "generation": claimed["generation"], "incarnation": claimed["incarnation"], "definition_rev": 1,
                                   "report": {"id": "candidate", "outcome": "candidate", "summary": "Private assertion only",
                                              "manifest": {"sha256": "f" * 64, "host": "private", "locator": "assertion:result"}}})
        row = self.f.callback("get", {"id": "one"})["entry"]
        args = {"op": self.op(), "id": "one", "project": "p", "expect": row["version"], "definition_rev": 1,
                "candidate": row["value"]["candidate"], "action": "accept", "reason": "Explicit owner review"}
        with self.assertRaises(VqroError) as caught:
            self.f.callback("decide", args)
        self.assertEqual(caught.exception.kind, "self_accept")
        self.f.callback("decide", dict(args, op=self.op(), override=True))
        before = self.f.callback("get", {"id": "one"})["entry"]
        self.f.service = TaskingService(self.f.ext)
        self.f.service.bootstrap()
        self.assertTrue(self.f.callback("status", {})["available"])
        self.assertEqual(self.f.callback("get", {"id": "one"})["entry"], before)
        self.assertEqual(self.f.callback("status", {})["lifecycle"], "v0")

    def test_invalid_semantic_state_fails_before_new_epoch_and_retains_raw_read(self):
        self.create()
        key = task_key("one")
        row = self.f.ext.vqro.store.get(key)
        row["value"]["state"] = "invented-completion"
        self.f.ext.vqro.store.apply([{"op": "set", "key": key, "value": row["value"], "expect": row["version"]}], control=True)
        before = self.f.ext.vqro.store.snapshot()
        self.f.service = TaskingService(self.f.ext)
        self.f.service.bootstrap()
        status = self.f.callback("status", {})
        self.assertFalse(status["available"])
        self.assertEqual(status["error"]["kind"], "authority_invalid")
        self.assertIsNone(status["occupancy"])
        self.assertEqual(self.f.ext.vqro.store.snapshot(), before)
        self.assertEqual(self.f.callback("get", {"id": "one"})["entry"], before[key])

    def test_public_create_cannot_trust_body_identity_or_missing_live_proof(self):
        self.f.caller = {"principal": "p:worker", "actor": "p:worker", "author": "client:fixture"}
        with self.assertRaises(VqroError) as caught:
            self.create()
        self.assertEqual(caught.exception.kind, "no_grant")
        self.f.caller = {"principal": "p:owner", "actor": "p:owner", "author": "client:fixture"}
        self.f.ext.vqro._command_context.invocation = None
        with self.assertRaises(VqroError) as caught:
            self.create()
        self.assertEqual(caught.exception.kind, "no_grant")
        self.assertEqual(self.f.callback("status", {})["occupancy"]["retained_tasks"], 0)


if __name__ == "__main__":
    unittest.main()
