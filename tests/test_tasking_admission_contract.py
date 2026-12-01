"""Slice 1 fixture integrity/arithmetic only, NOT task admission conformance.

The future authority harness must execute these ordered scenarios through public
commands and compare authority/evidence after every step. No task engine exists
here; keeping symbolic ceilings prevents a test-only number becoming product policy.
"""
import json
from pathlib import Path
import unittest


FIXTURE = Path(__file__).parent / "fixtures" / "tasking" / "admission.json"


class TaskingAdmissionContractTests(unittest.TestCase):
    def setUp(self):
        self.contract = json.loads(FIXTURE.read_text())

    def test_direction_and_unresolved_upward_bounds_are_explicit(self):
        self.assertEqual(self.contract["status"], "contract-fixtures-not-runtime-conformance")
        self.assertEqual(self.contract["defaults"], {"retained_tasks": 1024, "archive_markers": 256})
        self.assertIsNone(self.contract["hard_bounds"])
        self.assertEqual(set(self.contract["symbols"]), {"above_default", "hard", "over_hard"})
        self.assertEqual(set(self.contract["classes"]), set(self.contract["defaults"]))

    def test_ordered_scenarios_cover_lower_raise_up_undo_and_hard_equality(self):
        scenarios = {row["id"]: row for row in self.contract["scenarios_per_class"]}
        self.assertEqual(len(scenarios), len(self.contract["scenarios_per_class"]))
        expected = {
            "lower-below-occupancy-and-raise": [("configure", 1), ("admit", None),
                ("funded_complete", None), ("recover", None), ("configure", "default"), ("admit", None)],
            "raise-above-default-and-undo": [("admit", None), ("configure", "above_default"),
                ("admit", None), ("undo_settings", None), ("admit", None), ("recover", None)],
            "hard-bound-equality": [("configure", "hard"), ("admit", None),
                ("funded_complete", None), ("recover", None)],
        }
        for name, sequence in expected.items():
            with self.subTest(scenario=name):
                steps = scenarios[name]["steps"]
                self.assertEqual([(step["action"], step.get("value")) for step in steps], sequence)
                self.assertTrue(all("expect" in step for step in steps))
        self.assertEqual([s["expect"] for s in scenarios["raise-above-default-and-undo"]["steps"]],
                         ["quota", "valid", "admitted", "valid", "quota", "available"])

    def test_invalid_settings_require_visible_refusal_and_preserved_recovery(self):
        scenario = next(row for row in self.contract["scenarios_per_class"]
                        if row["id"] == "invalid-refuses-without-reset")
        # Compare JSON encodings: Python equality would conflate false and zero.
        values = {json.dumps(value, sort_keys=True) for value in scenario["invalid_values"]}
        self.assertTrue({"null", "true", "false", "0", "-1", "1.5", '"1024"', "[]", "{}", '"over_hard"'} <= values)
        self.assertEqual([step["expect"] for step in scenario["steps_per_value"]],
                         ["visible_refusal", "invalid_settings", "available", "available", "valid"])
        self.assertIn({}, self.contract["invalid_objects"])
        self.assertIn({"retained_tasks": 1}, self.contract["invalid_objects"])
        self.assertIn({"archive_markers": 1}, self.contract["invalid_objects"])
        self.assertEqual(set(self.contract["preserve_after_settings"]), {
            "task_ids", "owners", "claims", "reports", "acceptances", "operation_fences",
            "funded_completion", "funded_export", "physical_declaration"})

    def test_default_funding_fits_proposed_16_mib_not_current_8_mib(self):
        budget = self.contract["default_funding"]
        allocations = budget["allocations"]
        envelope = next(row for row in allocations if row["name"] == "map_envelope")
        self.assertEqual(envelope, {"name": "map_envelope", "count": 1, "unit_bytes": 2, "records": 0})
        subtotal = sum(row["count"] * row["unit_bytes"] for row in allocations)
        reserve = (budget["domain_bytes"] + 9) // 10
        record_reserve = (budget["domain_records"] + 9) // 10
        self.assertEqual(subtotal, budget["expected_pre_reserve_bytes"])
        self.assertEqual(subtotal + reserve, budget["expected_total_bytes"])
        self.assertLessEqual(subtotal, budget["domain_bytes"] - reserve)
        records = sum(row["records"] for row in allocations) + record_reserve
        self.assertEqual(records, budget["expected_total_records"])
        self.assertLessEqual(records, budget["domain_records"])
        tasks = next(row for row in allocations if row["name"] == "tasks")
        self.assertGreater(tasks["count"] * tasks["unit_bytes"], 8 * 1024 * 1024)
        # Source-audited hypothetical aggregate, not a query of live declarations.
        self.assertEqual(32 * 1024 * 1024 - budget["domain_bytes"] - 4 * 1024 * 1024,
                         12 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
