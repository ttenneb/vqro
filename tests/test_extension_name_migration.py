"""Migration policy is external data; preview never edits declarations, artifacts or old receipts."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("name_migration", ROOT / "scripts/migrate-extension-names.py")
MIGRATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATE)
sys.path.insert(0, str(ROOT / "extensions"))
import vqro_ext


class MigrationTests(unittest.TestCase):
    def test_bundled_plan_is_exact_three_index_only_mappings_with_rollback_manifests(self):
        plan=MIGRATE.bundled_plan(ROOT / "extensions")
        self.assertEqual([(r["backing"],r["id"]) for r in plan["entries"]],
                         [("tier1","terminal-agents"),("coord","coordination"),("restore","shell-restore")])
        for row in plan["entries"]:
            self.assertNotIn("manifest",row,"index-only: no declaration rewrite/restart")
            self.assertEqual(row["aliases"],[row["backing"]])
            self.assertEqual(json.loads((ROOT/"extensions/manifests"/(row["id"]+".json")).read_text())["name"],row["id"])
            self.assertEqual(json.loads((ROOT/"extensions/manifests"/(row["backing"]+".json")).read_text())["name"],row["backing"])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="names with spaces-κ-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        artifact = self.root / "main.py"
        artifact.write_text("# fixture, never executed\n", encoding="utf-8")
        self.plan = {"version": 1, "entries": [{"id": "public-agent", "backing": "old-agent", "aliases": ["old-agent"],
                     "expected": {"argv": ["python3", str(artifact)]},
                     "artifacts": [{"path": "main.py", "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}]}]}
        self.snapshot = {"epoch": "fixture", "seq": 9, "entries": {
            "extension/old-agent": {"version": 7, "value": {"argv": ["python3", str(artifact)], "enabled": False, "custom": {"saved": True}}},
            MIGRATE.LEDGER: {"version": 8, "value": {"version": 2, "installed": ["old-agent"]}},
            "doc/settings/old-agent": {"version": 9, "value": {"keep": "old-agent"}}}}

    def test_preview_preserves_saved_values_uses_one_transaction_and_only_no_write_declaration_fence(self):
        before = copy.deepcopy(self.snapshot)
        plan = MIGRATE.preview(self.snapshot, self.plan, self.root)
        self.assertEqual(self.snapshot, before)
        self.assertEqual([op["key"] for op in plan["ops"]], [MIGRATE.KEY, MIGRATE.BOOK])
        self.assertIn({"key": "extension/old-agent", "expect": 7}, plan["preconditions"])
        self.assertEqual(plan["ops"][0]["value"]["entries"][0]["backing"], "old-agent")

    def test_preview_digest_binds_versions_and_epoch_without_rewriting_the_snapshot(self):
        initial = MIGRATE.preview(self.snapshot, self.plan, self.root)
        self.assertEqual(initial["preview_digest"], MIGRATE.preview(self.snapshot, self.plan, self.root)["preview_digest"])
        changed = copy.deepcopy(self.snapshot)
        changed["epoch"] = "another-core"
        self.assertNotEqual(initial["preview_digest"], MIGRATE.preview(changed, self.plan, self.root)["preview_digest"])
        changed = copy.deepcopy(self.snapshot)
        changed["entries"]["extension/old-agent"]["version"] += 1
        self.assertNotEqual(initial["preview_digest"], MIGRATE.preview(changed, self.plan, self.root)["preview_digest"])

    def test_removed_and_never_installed_stay_absent(self):
        del self.snapshot["entries"]["extension/old-agent"]
        self.assertEqual(MIGRATE.preview(self.snapshot, self.plan, self.root)["skipped"][0]["reason"], "removed")
        self.snapshot["entries"][MIGRATE.LEDGER]["value"]["installed"] = []
        result = MIGRATE.preview(self.snapshot, self.plan, self.root)
        self.assertEqual(result["ops"], [])
        self.assertEqual(result["skipped"][0]["reason"], "never-installed")

    def test_custom_program_collision_cycle_and_changed_artifact_refuse_without_repair(self):
        original = copy.deepcopy(self.snapshot)
        self.snapshot["entries"]["extension/old-agent"]["value"]["argv"] = ["custom"]
        with self.assertRaisesRegex(ValueError, "custom"):
            MIGRATE.preview(self.snapshot, self.plan, self.root)
        self.snapshot = original
        self.snapshot["entries"]["extension/public-agent"] = {"version": 11, "value": {"argv": ["custom"]}}
        with self.assertRaisesRegex(ValueError, "collides"):
            MIGRATE.preview(self.snapshot, self.plan, self.root)
        with self.assertRaisesRegex(ValueError, "collision"):
            MIGRATE.validate_index({"version": 1, "entries": [
                {"id": "two", "backing": "one", "aliases": []},
                {"id": "one", "backing": "two", "aliases": []}]}, {"one", "two"})
        del self.snapshot["entries"]["extension/public-agent"]
        (self.root / "main.py").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            MIGRATE.preview(self.snapshot, self.plan, self.root)

    def test_validated_manifest_change_preserves_custom_fields_and_old_receipt(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"name": "public-agent"}), encoding="utf-8")
        self.plan["entries"][0]["manifest"] = "manifest.json"
        self.plan["entries"][0]["artifacts"].append({"path": "manifest.json", "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()})
        receipt = self.root / "old-receipt.json"
        receipt.write_bytes(b'{"suite":"tests/old-agent","recorded_hash":"old"}\n')
        before = receipt.read_bytes()
        result = MIGRATE.preview(self.snapshot, self.plan, self.root)
        declaration = result["ops"][0]["value"]
        self.assertFalse(declaration["enabled"])
        self.assertEqual(declaration["custom"], {"saved": True})
        self.assertEqual(declaration["manifest"], str(manifest.resolve()))
        self.assertEqual(receipt.read_bytes(), before)

    def test_sdk_opt_in_is_explicit_and_keeps_authentication_separate(self):
        hello = {"extension": "old-agent", "extension_token": "fixture", "features": ["items"]}
        opted = vqro_ext.extension_names_hello(hello)
        self.assertEqual(hello["features"], ["items"])
        self.assertEqual(opted["extension"], "old-agent")
        self.assertEqual(opted["features"], ["items", "extension-names@1"])
        ext = object.__new__(vqro_ext.Extension)
        ext.name = "old-agent"
        ext.snapshot_header = {"extensions": {"public-agent": {"backing": "old-agent"}}}
        self.assertEqual(ext.public_name, "public-agent")
        self.assertEqual(ext.name, "old-agent")

    def test_public_cache_helpers_remain_borrowable_by_entries_only_facades(self):
        from types import SimpleNamespace
        facade = SimpleNamespace(entries={"doc/saved": {"version": 3, "value": {"keep": True}}})
        self.assertEqual(vqro_ext.Extension.value(facade, "doc/saved"), {"keep": True})
        self.assertEqual(vqro_ext.Extension.version(facade, "doc/saved"), 3)
        facade.entries[MIGRATE.KEY] = {"version": 4, "value": {"version": 1, "entries": [
            {"id": "public-agent", "backing": "old-agent", "aliases": []}]}}
        facade.entries["extension/public-agent"] = {"version": 7, "value": {"enabled": False}}
        facade.info = {"extension_names": "canonical"}
        self.assertEqual(vqro_ext.Extension.value(facade, "extension/old-agent"), {"enabled": False})
        self.assertEqual(vqro_ext.Extension.version(facade, "extension/public-agent"), 7)

    def test_canonical_cache_reads_and_test_receipts_use_the_one_backing_suite(self):
        import testing_setup
        document = {"version": 1, "entries": [{"id": "public-agent", "backing": "old-agent", "aliases": ["old-agent"]}]}
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["entries"][MIGRATE.KEY] = {"version": 10, "value": document}
        snapshot["entries"]["extension/public-agent"] = snapshot["entries"].pop("extension/old-agent")
        snapshot["entries"]["extension/public-agent"]["value"]["enabled"] = True
        snapshot["extensions"] = {"public-agent": {"backing": "old-agent", "enabled": True}}
        rows = [{"id": "tests/old-agent", "status": "pass", "evidence": "original receipt"}]
        self.assertEqual(testing_setup.installed_coverage_gaps(rows, snapshot), [])
        self.assertEqual(rows[0]["id"], "tests/old-agent")
        ext = object.__new__(vqro_ext.Extension)
        ext.entries = snapshot["entries"]
        ext.info = {"extension_names": "canonical"}
        ext.snapshot_header = {}
        self.assertEqual(ext.version("extension/old-agent"), ext.version("extension/public-agent"))
        self.assertTrue(ext.value("extension/old-agent")["enabled"])
        self.assertEqual(vqro_ext.extension_backing("public-agent", snapshot), "old-agent")


if __name__ == "__main__":
    unittest.main()
