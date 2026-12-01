"""Explicit worker/reviewer transitions, not runtime execution or native completion."""
import copy
import threading
import unittest
from test_tasking_model import TaskFixture, OWNER
from coordination_policy import PolicyError
from tasking_authority import TaskAuthority, admission_cut, digest, record_bytes, task_key
from tasking_model import MAX, Tasks


def caller(name):
    return {"principal": name, "actor": name, "author": "client:fixture"}


WORKER = caller("p:worker")
REVIEWER = caller("p:reviewer")
NEW = caller("p:new")


class LifecycleTests(TaskFixture):
    def setUp(self):
        super().setUp()
        self.grant("worker", "p:worker", ["task.work"])
        self.grant("reviewer", "p:reviewer", ["task.accept"])
        self.grant("new", "p:new", ["task.work"])

    def grant(self, identifier, principal, rights):
        self.f.entries["doc/agents/grants/" + identifier] = {"version": 1, "value": {
            "who": principal, "can": rights, "on": "project:p"}}
        self.f.stamp["seq"] += 1

    def args(self, identifier, **extra):
        row = self.row(identifier)
        task = row["value"]
        claim = task["claim"] or {}
        args = {"op": self.op(), "id": identifier, "project": "p", "expect": row["version"],
                "definition_rev": task["definition_rev"], "generation": claim.get("generation"),
                "incarnation": claim.get("incarnation"), "candidate": task["candidate"]}
        if claim.get("binding") is not None:
            args["binding"] = claim["binding"]["value"]
        return dict(args, **extra)

    def action(self, command, identifier="one", who=WORKER, **extra):
        return self.tasks.run(command, self.args(identifier, **extra), who)

    @staticmethod
    def report(identifier="r1", outcome="candidate", **extra):
        return {"id": identifier, "outcome": outcome, "summary": "Exact private fixture evidence",
                "manifest": {"sha256": "f" * 64, "host": "fixture", "locator": "artifact:private-result"}, **extra}

    def submit(self, identifier="one", report_id="r1", who=WORKER):
        return self.action("submit", identifier, who, report=self.report(report_id))

    def complete(self, identifier="one", **extra):
        self.create(identifier, **extra)
        self.action("claim", identifier)
        self.submit(identifier)
        return self.action("decide", identifier, REVIEWER, action="accept", reason="Reviewed exact report")

    def test_claim_release_preserves_owner_and_wrong_or_old_tokens_cannot_report(self):
        self.create("one")
        claimed = self.action("claim", binding={"agent": "r1", "incarnation": "native-i", "session": "s1"})
        old = self.row("one")["value"]["claim"]
        self.assertEqual(claimed["generation"], 1)
        self.rejects("stale_binding", self.action, "report", report=self.report(), binding={"agent": "r2"})
        self.action("release")
        task = self.row("one")["value"]
        self.assertEqual(task["owner"], "p:worker")
        self.assertEqual(task["state"], "open")
        self.assertIsNone(task["claim"])
        self.action("claim")
        self.rejects("stale_claim", self.action, "report", report=self.report(), generation=old["generation"], incarnation=old["incarnation"])
        self.rejects("not_owner", self.action, "release", who=NEW)

    def test_two_explicit_self_claims_have_one_winner_without_automatic_invocation(self):
        self.create("one", owner=None)
        requests = [(self.args("one"), who) for who in (WORKER, NEW)]
        barrier, results = threading.Barrier(3), []
        def run(args, who):
            barrier.wait()
            try:
                self.tasks.run("claim", args, who)
                results.append("claimed")
            except PolicyError as error:
                results.append(error.kind)
        threads = [threading.Thread(target=run, args=values) for values in requests]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(results), ["claimed", "conflict"])
        task = self.row("one")["value"]
        self.assertEqual(task["owner"], task["claim"]["principal"])
        self.assertEqual(task["attempt_generation"], 1)

    def test_transfer_fences_old_worker_but_permits_labelled_late_evidence_only(self):
        self.create("one")
        self.action("claim")
        old = self.row("one")["value"]
        self.action("assign", who=OWNER, owner="p:new", reason="Explicit reassignment after inspection")
        self.rejects("not_owner", self.action, "submit", report=self.report(),
                     generation=old["attempt_generation"], incarnation=old["claim"]["incarnation"])
        self.action("report", report=self.report("late", "late"), generation=old["attempt_generation"], definition_rev=old["definition_rev"])
        task = self.row("one")["value"]
        self.assertEqual((task["state"], task["owner"], task["candidate"]), ("open", "p:new", None))
        self.assertEqual(task["reports"][-1]["outcome"], "late")
        self.action("claim", who=NEW)
        self.submit(who=NEW)

    def test_restart_keeps_claim_until_explicit_reconciliation_and_never_reuses_generation(self):
        self.create("one")
        self.action("claim")
        old = copy.deepcopy(self.row("one")["value"]["claim"])
        self.engine = TaskAuthority(self.engine.store, snapshot=self.f.snapshot)
        self.f.engine = self.engine
        self.tasks = Tasks(self.engine)
        self.assertEqual(self.row("one")["value"]["claim"], old)
        self.rejects("reconciliation_required", self.action, "report", report=self.report())
        confirmed = self.action("reconcile", action="confirm")
        self.assertGreater(confirmed["generation"], old["generation"])
        self.assertNotEqual(confirmed["incarnation"], old["incarnation"])
        self.rejects("stale_claim", self.action, "report", report=self.report(),
                     generation=old["generation"], incarnation=old["incarnation"])
        self.submit()

    def test_submit_is_not_acceptance_and_only_exact_reviewer_report_definition_can_be_accepted(self):
        self.create("one")
        self.action("claim")
        self.submit()
        submitted = self.row("one")["value"]
        self.assertEqual(submitted["state"], "submitted")
        self.assertIsNone(submitted["acceptance"])
        self.assertIsNone(submitted["claim"])
        self.rejects("conflict", self.action, "decide", who=REVIEWER, action="accept", reason="wrong pin", candidate="0" * 64)
        self.rejects("conflict", self.action, "decide", who=REVIEWER, action="accept", reason="wrong definition", definition_rev=0)
        self.action("decide", who=REVIEWER, action="accept", reason="Exact report reviewed")
        task = self.row("one")["value"]
        self.assertEqual(task["state"], "accepted")
        self.assertEqual(task["acceptance"][1], "p:reviewer")
        self.assertEqual(task["acceptance"][2], digest(task["reports"][0]["id"]))
        self.assertEqual(task["acceptance"][3], digest(task["reports"][0]))
        self.assertEqual(task["acceptance"][4], task["definition_digest"])
        self.assertEqual(task["acceptance"][5], digest(task["basis"]))

    def test_reviewer_transfer_keeps_candidate_but_does_not_transfer_grants(self):
        self.create("one")
        self.action("claim")
        self.submit()
        candidate = self.row("one")["value"]["candidate"]
        self.edit("one", {"reviewer": "p:replacement"})
        self.assertEqual(self.row("one")["value"]["candidate"], candidate)
        self.rejects("not_reviewer", self.action, "decide", who=REVIEWER, action="accept", reason="Old reviewer")
        replacement = caller("p:replacement")
        self.rejects("no_grant", self.action, "decide", who=replacement, action="accept", reason="No implicit rights")
        self.grant("replacement", "p:replacement", ["task.accept"])
        self.action("decide", who=replacement, action="accept", reason="Explicit replacement review")

    def test_self_accept_denied_even_with_accept_right_until_explicit_owner_override(self):
        self.grant("worker-accept", "p:worker", ["task.accept"])
        self.create("one", reviewer="p:worker")
        self.action("claim")
        self.submit()
        self.rejects("self_accept", self.action, "decide", action="accept", reason="Self review")
        self.rejects("self_accept", self.action, "decide", action="accept", reason="Not owner override", override=True)
        self.action("decide", who=OWNER, action="accept", reason="Explicit workspace-owner override", override=True)
        self.assertEqual(self.row("one")["value"]["acceptance"][1], "p:owner")
        self.create("owner-work", owner="p:owner", reviewer="p:owner")
        self.action("claim", "owner-work", OWNER)
        self.submit("owner-work", who=OWNER)
        self.rejects("self_accept", self.action, "decide", "owner-work", OWNER, action="accept", reason="Owner still needs override")
        self.action("decide", "owner-work", OWNER, action="accept", reason="Explicit owner decision", override=True)

    def test_failed_reports_do_not_complete_and_prior_report_identity_is_immutable(self):
        self.create("one")
        self.action("claim")
        self.action("report", report=self.report("failed", "failed", author="p:forged"))
        first = copy.deepcopy(self.row("one")["value"]["reports"][0])
        self.assertEqual(first["author"], "p:worker")
        self.assertEqual(self.row("one")["value"]["state"], "active")
        self.rejects("conflict", self.action, "report", report=self.report("failed", "failed", summary="changed"))
        self.assertEqual(self.row("one")["value"]["reports"][0], first)
        self.rejects("stale_report", self.action, "submit", report_id="failed")
        self.submit(report_id="candidate")
        self.action("decide", who=REVIEWER, action="request_changes", reason="New report required")
        self.action("claim")
        self.rejects("stale_report", self.action, "submit", report_id="candidate")
        self.submit(report_id="replacement")
        self.assertEqual(self.row("one")["value"]["reports"][0], first)

    def test_unaccepted_dependencies_or_explicit_hold_prevent_claim_without_invoking_anything(self):
        self.create("prerequisite")
        self.create("one", blocked_by=["prerequisite"])
        self.rejects("blocked", self.action, "claim")
        self.action("claim", "prerequisite")
        self.submit("prerequisite")
        self.action("decide", "prerequisite", REVIEWER, action="accept", reason="Prerequisite reviewed")
        self.action("claim")
        self.assertEqual(len(self.row("one")["value"]["basis"][1]), 1)
        self.create("held", hold={"reason": "Waiting review", "next_action": "Inspect exact pin", "check_after_ms": 1})
        self.rejects("blocked", self.action, "claim", "held")
        self.assertIsNone(self.row("held")["value"]["claim"])

    def test_funded_release_and_public_results_fit_even_at_maximum_generation_and_cut(self):
        self.create("one")
        row = self.row("one")
        task = row["value"]
        task["attempt_generation"] = MAX - 1
        self.engine.store.apply([{"op": "set", "key": task_key("one"), "expect": row["version"], "value": task}], control=True)
        self.assertEqual(self.action("claim")["generation"], MAX)
        self.action("release")
        self.assertEqual(self.row("one")["value"]["attempt_generation"], MAX)
        self.rejects("successor_required", self.action, "claim")
        cut = admission_cut({"configuration": {"epoch": "e" * 32, "seq": 2**64 - 1}, "incarnation": "f" * 32, "at_ms": MAX})
        results = [{"state": "active", "generation": MAX, "incarnation": "f" * 32},
                   {"state": "accepted", "acceptance_sha256": "f" * 64},
                   {"state": "recorded", "report_sha256": "f" * 64},
                   {"state": "submitted", "candidate": "f" * 64}]
        for result in results:
            with self.subTest(result=result):
                receipt = [0, "f" * 64, "e" * 64, "d" * 64, {"result": result}, cut]
                self.assertLessEqual(record_bytes("op/1023", receipt), 512)


if __name__ == "__main__":
    unittest.main()
