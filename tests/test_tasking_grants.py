"""Shared grant compatibility only: no task engine, dispatch or live state."""
import unittest
from test_coordination_policy import Fixture, entry, grant
from coordination_policy import Policy, PolicyError, GRANTS, MEMBERS, TASK_RIGHTS


class TaskGrantTests(Fixture):
    def test_mixed_rows_leave_existing_coordination_authorization_unchanged(self):
        self.entries[GRANTS + "mixed"] = entry(grant("p:b", ["send:start", "receive", "task.work"], "project:p"))
        policy = self.policy()
        self.assertTrue(policy.has("p:b", "send:start", "r2"))
        self.assertTrue(policy.has("p:b", "receive", "r3"))
        self.assertFalse(policy.has("p:b", "send:preempt", "r2"))
        self.assertFalse(policy.has("p:b", "receive", "r4"))
        self.assertTrue(policy.has_task("p:b", "task.work", "p"))
        self.assertFalse(policy.has_task("p:b", "task.work", "q"))
        self.assertFalse(policy.has("p:b", "task.work", "r2"))
        self.assertFalse(policy.has_task("p:b", "send:start", "p"))

    def test_exact_project_does_not_need_an_agent_or_task_extension(self):
        entries = {GRANTS + "project": entry(grant("p:worker", list(TASK_RIGHTS), "project:empty"))}
        # No resources, members, task service or extension-availability flag.
        policy = Policy(entries, {}, now_ms=1000)
        for right in TASK_RIGHTS:
            policy.require_task("p:worker", right, "empty")
            self.assertFalse(policy.has_task("p:worker", right, "other"))
        self.assertFalse(policy.has_task("undeclared", "task.work", "empty"))
        self.assertFalse(policy.has_task(None, "task.work", "empty"))

    def test_owner_and_wildcard_are_explicit_not_inferred_from_membership(self):
        policy = self.policy()
        for right in TASK_RIGHTS:
            self.assertTrue(policy.has_task("p:owner", right, "empty"))
            self.assertFalse(policy.has_task("p:a", right, "p"))
        self.entries[GRANTS + "all"] = entry(grant("*", ["task.create"], "*"))
        policy = self.policy()
        self.assertTrue(policy.has_task("p:new", "task.create", "empty"))
        self.assertFalse(policy.has_task("undeclared", "task.create", "empty"))
        self.assertFalse(policy.has_task("p:new", "task.accept", "empty"))
        self.assertFalse(policy.has_task("p:owner", "task.unknown", "empty"))
        self.rejects("no_grant", policy.require_task, "p:owner", None, "empty")

    def test_task_target_selectors_are_only_project_or_wildcard_even_in_mixed_rows(self):
        policy = self.policy()
        for target in ("agent:r2", "team:r1", "@worker"):
            for rights in (["task.work"], ["receive", "task.work"]):
                with self.subTest(target=target, rights=rights):
                    self.rejects("invalid", policy.grant_ops, "p:owner", "bad",
                                 grant("p:b", rights, target), expect=0)
        for project in (None, "", [], "x" * 129):
            self.rejects("invalid", policy.has_task, "p:owner", "task.work", project)

    def test_expiry_and_union_have_same_semantics_as_coordination(self):
        self.entries[GRANTS + "expired"] = entry(grant("p:b", ["task.work"], "project:p", 1000))
        self.entries[GRANTS + "current"] = entry(grant("p:b", ["task.accept"], "project:p", 1001))
        self.entries[GRANTS + "global"] = entry(grant("p:b", ["task.recover"], "*"))
        policy = self.policy()
        self.assertFalse(policy.has_task("p:b", "task.work", "p"))
        self.assertTrue(policy.has_task("p:b", "task.accept", "p"))
        self.assertTrue(policy.has_task("p:b", "task.recover", "q"))
        later = Policy(self.entries, self.resources, now_ms=1001)
        self.assertFalse(later.has_task("p:b", "task.accept", "p"))
        self.assertTrue(later.has_task("p:b", "task.recover", "q"))

    def test_task_right_issuance_cannot_widen_scope_rights_or_duration(self):
        self.entries[GRANTS + "issuer"] = entry(grant("p:b", ["grants.manage", "task.work"], "project:p", 2000))
        policy = self.policy()
        valid = grant("p:new", ["task.work"], "project:p", 2000)
        self.assertEqual(len(policy.grant_ops("p:b", "child", valid, expect=0)), 1)
        for value in (grant("p:new", ["task.work"], "*", 2000),
                      grant("p:new", ["task.work"], "project:q", 2000),
                      grant("p:new", ["task.accept"], "project:p", 2000),
                      grant("p:new", ["task.work"], "project:p", 2001),
                      grant("p:new", ["task.work"], "project:p")):
            self.rejects("no_grant", policy.grant_ops, "p:b", "child", value, expect=0)

    def test_revoking_task_grant_requires_its_scope_and_rights(self):
        self.entries[GRANTS + "existing"] = entry(grant("p:new", ["task.accept"], "project:p"))
        self.entries[GRANTS + "manager"] = entry(grant("p:b", ["grants.manage"], "project:p"))
        self.rejects("no_grant", self.policy().grant_ops, "p:b", "existing", None, expect=1)
        self.entries[GRANTS + "manager"]["value"]["can"].append("task.accept")
        self.assertEqual(len(self.policy().grant_ops("p:b", "existing", None, expect=1)), 1)

    def test_dynamic_project_and_team_subjects_use_native_principal_bindings(self):
        for selector in ("project:p", "team:r1"):
            with self.subTest(selector=selector):
                self.setUp()
                self.entries[GRANTS + "dynamic"] = entry(grant(selector, ["task.work"], "project:q"))
                self.assertTrue(self.policy().has_task("p:b", "task.work", "q"))
                self.entries[MEMBERS + "r2"] = entry({"project": "q", "reports_to": None}, 2)
                # Move its child too to keep the membership forest valid.
                self.entries[MEMBERS + "r3"] = entry({"project": "q", "reports_to": "r2"}, 2)
                self.assertFalse(self.policy().has_task("p:b", "task.work", "q"))
                self.assertFalse(self.policy().has_task("p:spoofed", "task.work", "q"))

    def test_invalid_team_membership_fails_closed_but_independent_rights_survive(self):
        self.entries[GRANTS + "team"] = entry(grant("team:r1", ["task.work"], "project:p"))
        self.entries[MEMBERS + "r1"] = entry({"project": "p", "reports_to": "r2"}, 2)
        policy = self.policy()
        self.assertFalse(policy.has_task("p:b", "task.work", "p"))
        self.rejects("membership_invalid", policy.require_task, "p:b", "task.work", "p")
        self.rejects("membership_invalid", policy.grant_ops, "p:owner", "new",
                     grant("team:r1", ["task.accept"], "project:p"), expect=0)
        self.entries[GRANTS + "exact"] = entry(grant("p:b", ["task.work"], "project:p"))
        self.policy().require_task("p:b", "task.work", "p")

    def test_default_service_accepts_mixed_grants_without_a_task_service(self):
        from test_coordination_service import ServiceTests
        fixture = ServiceTests()
        fixture.setUp()
        epoch = fixture.callback("inbox.window", {})["epoch"]
        fixture.callback("grants", {"op": epoch + ":grant", "id": "mixed",
                                    "value": grant("p:worker", ["send:start", "task.work"], "*"), "expect": 0})
        result = fixture.callback("inbox.send", {
            "op": epoch + ":mixed", "submission": epoch + ":mixed", "to": "r1", "mode": "start",
            "content": [{"type": "text", "text": "mixed vocabulary"}]}, principal="p:worker")
        self.assertIn("delivery", result)
        saved = fixture.callback("inbox.get", {"delivery": result["delivery"]})
        self.assertEqual(saved["from"]["principal"], "p:worker")
        self.assertFalse(any(name.startswith("tasking.") for name in fixture.ext.handlers))

    def test_unknown_rights_fail_closed_per_row_with_upgrade_diagnostic_and_strict_issuance(self):
        future = grant("p:b", ["task.future", "task.work"], "project:p")
        self.entries[GRANTS + "future"] = entry(future)
        self.entries[GRANTS + "valid"] = entry(grant("p:a", ["task.work"], "project:p"))
        policy = self.policy()
        self.assertFalse(policy.has_task("p:b", "task.work", "p"), "no supported subset of a future row")
        self.assertTrue(policy.has_task("p:a", "task.work", "p"))
        self.assertEqual(policy.grant_error_count, 1)
        self.assertEqual(policy.grant_errors[0]['key'], GRANTS + 'future')
        self.assertIn('upgrade grant consumers', policy.grant_errors[0]['message'])
        with self.assertRaises(PolicyError) as caught:
            policy.grant_ops('p:owner', 'new-future', future, expect=0)
        self.assertEqual(caught.exception.kind, "invalid")
        self.assertIn("upgrade grant consumers", str(caught.exception))

    def test_fresh_snapshot_observes_revocation_without_mutating_old_authorization(self):
        self.entries[GRANTS + "worker"] = entry(grant("p:b", ["task.work"], "project:p"))
        before = self.policy()
        before.require_task("p:b", "task.work", "p")
        del self.entries[GRANTS + "worker"]
        self.assertFalse(self.policy().has_task("p:b", "task.work", "p"))
        # Captured authorization cannot be recalled by mutating the input map.
        self.assertTrue(before.has_task("p:b", "task.work", "p"))


if __name__ == "__main__":
    unittest.main()
