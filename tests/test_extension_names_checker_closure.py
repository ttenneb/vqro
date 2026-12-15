"""Old sealed checker bytes remain usable under their original receipt; only new closures change."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extensions"
sys.path.insert(0, str(EXT))
from tier1_assets import stage_bundle
from tier1_run import verify_bundle

FILES = ("testing_unit.py", "testing_setup.py", "vqro_testing.py", "vqro_process.py", "vqro_transport.py")


@unittest.skipUnless(os.name == "posix", "sealed closure requires protected POSIX directories")
class CheckerClosureTests(unittest.TestCase):
    def test_installed_testing_descriptor_binds_the_name_helper_and_refuses_old_unbound_sets(self):
        from types import SimpleNamespace
        from plugin_testing_context import capture, verify, TestingContextRefused
        with tempfile.TemporaryDirectory(prefix="checker-descriptor-") as directory:
            root = Path(directory)
            installed, state = root / "installed", root / "state"
            installed.mkdir()
            state.mkdir()
            for name in (*FILES, "vqro_extension_names.py"):
                (installed / name).write_bytes((EXT / name).read_bytes())
            endpoint = str(root / "private.sock")
            ext = SimpleNamespace(info={"state_dir": str(state), "socket": endpoint})
            descriptor = capture(ext, installed)
            self.assertIn("vqro_extension_names.py", {row["name"] for row in descriptor["files"]})
            env = {"VQRO_SOCKET": endpoint, "VQRO_TESTING_SOCKET": endpoint,
                   "VQRO_TESTING_STATE_DIR": str(state), "VQRO_TESTING_EXTENSIONS_DIR": str(installed)}
            verify(descriptor, state, env)
            old = dict(descriptor, files=[row for row in descriptor["files"] if row["name"] != "vqro_extension_names.py"])
            with self.assertRaisesRegex(TestingContextRefused, "testing_helper_set_changed"):
                verify(old, state, env)  # Explicitly unavailable, never silently re-blessed.
            (installed / "vqro_extension_names.py").write_bytes(b"# changed after capture\n")
            with self.assertRaisesRegex(TestingContextRefused, "testing_backend_helper_changed"):
                verify(descriptor, state, env)

    def test_refused_old_descriptor_reaches_the_user_with_the_explicit_approval_fix_path(self):
        import contextlib
        import io
        from unittest import mock
        import tier1_run
        from plugin_testing_context import TestingContextRefused
        error = TestingContextRefused("testing_helper_set_changed")
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"VQRO_PLUGIN_LAUNCH_MANIFEST": "/private/manifest.json",
                                          "VQRO_PLUGIN_LAUNCH_SHA256": "0" * 64}, clear=True), \
                mock.patch.object(tier1_run, "verify_installed_launch", side_effect=error), \
                mock.patch.object(tier1_run.os, "execvpe") as execute, contextlib.redirect_stderr(output):
            self.assertEqual(tier1_run.main(["--", "must-not-start"]), 2)
        execute.assert_not_called()
        self.assertIn("Preview/Apply", output.getvalue())
        self.assertIn("re-approve or reinstall", output.getvalue())
        self.assertIn("automatically", output.getvalue())
        self.assertIn("native runtime not started", output.getvalue())

    def test_old_checker_without_name_helper_still_verifies_and_runs_under_its_original_receipt(self):
        archive = ROOT / "tests/fixtures/checker-legacy/runtime.tar.gz"
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),
                         "488e388eb02436d6b403c191c3e0723a31fb9b384e9b6014c83060d54e4e1366")
        with tempfile.TemporaryDirectory(prefix="legacy-checker-") as directory:
            root = Path(directory)
            old_source = root / "old-source"
            old_source.mkdir()
            with tarfile.open(archive, "r:gz") as source:
                self.assertEqual(set(source.getnames()), {"extensions", *["extensions/" + name for name in FILES]})
                for name in FILES:
                    member = source.getmember("extensions/" + name)
                    self.assertTrue(member.isfile())
                    (old_source / name).write_bytes(source.extractfile(member).read())
            state = root / "state"
            state.mkdir(mode=0o700)
            old = stage_bundle(state, "old-checker", {name: old_source / name for name in FILES})
            receipt = old["manifest_sha256"]
            before = {path.relative_to(old["root"]): path.read_bytes() for path in old["root"].rglob("*") if path.is_file()}
            self.assertNotIn("vqro_extension_names.py", {row["path"] for row in json.loads(old["manifest"].read_text())["files"]})

            offline_state = root / "offline-state"
            offline_state.mkdir()
            installed = root / "installed"
            installed.mkdir()

            def verify_and_run(bundle, digest):
                verify_bundle(bundle["manifest"], digest, bundle["nonce"])
                result = subprocess.run([sys.executable, "-I", str(bundle["root"] / "testing_unit.py"), "--help"],
                                        cwd=root, env={"HOME": str(root), "PATH": os.environ.get("PATH", "")},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                (offline_state / "workspace.json").write_text(json.dumps({"epoch": "private-checker-fixture", "entries": {
                    "extension/old-agent": {"version": 1, "value": {"argv": [sys.executable, str(bundle["root"] / "testing_unit.py")], "enabled": False}}
                }}), encoding="utf-8")
                report = subprocess.run([sys.executable, "-I", str(bundle["root"] / "testing_unit.py"),
                                         "--offline", "--no-tests", "--json", "--state-dir", str(offline_state),
                                         "--extensions-dir", str(installed)], cwd=root,
                                        env={"HOME": str(root), "PATH": ""}, capture_output=True, text=True, timeout=10)
                self.assertEqual(report.returncode, 77, report.stderr)
                value = json.loads(report.stdout)
                self.assertEqual(value["source"], "offline")
                self.assertEqual(value["verdict"], "unverified")
                self.assertFalse(value["recorded"])

            verify_and_run(old, receipt)
            new = stage_bundle(state, "new-checker", {name: EXT / name for name in (*FILES, "vqro_extension_names.py")})
            self.assertNotEqual(new["manifest_sha256"], receipt)
            verify_and_run(new, new["manifest_sha256"])
            verify_and_run(old, receipt)  # Original receipt, no re-consent/re-stamp/re-blessing.
            after = {path.relative_to(old["root"]): path.read_bytes() for path in old["root"].rglob("*") if path.is_file()}
            self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
