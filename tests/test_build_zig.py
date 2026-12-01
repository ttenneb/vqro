"""Exercise build.rs compiler selection without building the terminal library."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def find_rustc():
    override = os.environ.get("RUSTC")
    if override:
        selected = shutil.which(override)
        if selected:
            return selected
    selected = shutil.which("rustc")
    if selected:
        return selected
    cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    # Keep the rustc proxy name: resolving its rustup symlink changes dispatch.
    return shutil.which(str(cargo_home / "bin" / "rustc"))


RUSTC = find_rustc()
CARGO = (shutil.which("cargo") or
         shutil.which(str(Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo") / "bin" / "cargo")))


def missing_offline_crates(stderr):
    return re.findall(r"(?:no matching package named|failed to download) `([^`]+)`", stderr)


class FixtureTools(unittest.TestCase):
    def test_override_then_path_then_cargo_home(self):
        with patch.dict(os.environ, {"RUSTC": "chosen-rustc", "CARGO_HOME": "/fixture/cargo"}, clear=True):
            for found, calls in ((["override"], ["chosen-rustc"]),
                                 ([None, "path"], ["chosen-rustc", "rustc"]),
                                 ([None, None, "cargo"], ["chosen-rustc", "rustc", str(Path("/fixture/cargo") / "bin" / "rustc")])):
                with self.subTest(calls=calls), patch.object(shutil, "which", side_effect=found) as lookup:
                    self.assertEqual(find_rustc(), found[-1])
                    self.assertEqual([call.args[0] for call in lookup.call_args_list], calls)

    def test_offline_skip_names_only_missing_crates(self):
        self.assertEqual(missing_offline_crates("error: no matching package named `serde` found"), ["serde"])
        self.assertEqual(missing_offline_crates("error: failed to download `sha2 v0.10.9`"), ["sha2 v0.10.9"])
        self.assertEqual(missing_offline_crates("error[E0432]: unresolved import `serde`"), [])

    def test_default_home_and_missing_compiler(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, "home", return_value=Path("/fixture/home")), \
                patch.object(shutil, "which", return_value=None) as lookup:
            self.assertIsNone(find_rustc())
            self.assertEqual([call.args[0] for call in lookup.call_args_list],
                             ["rustc", str(Path("/fixture/home") / ".cargo/bin/rustc")])


@unittest.skipUnless(os.name == "posix", "Zig selection fixture requires Unix /bin/sh executables")
@unittest.skipUnless(RUSTC, "rustc required (RUSTC, PATH or Cargo bin)")
@unittest.skipUnless(CARGO, "cargo required for the offline build-script fixture")
class ZigSelection(unittest.TestCase):
    def test_wrong_path_version_and_local_fallback(self):
        with tempfile.TemporaryDirectory(prefix="vqro-zig-") as directory:
            root = Path(directory)
            source = root / "selection.rs"
            # Preserve build.rs's relative #[path] modules next to the copied source.
            shutil.copytree(ROOT / "build", root / "build")
            source.write_text((ROOT / "build.rs").read_text() + '''
#[test]
fn selection() {
    let vendor = std::path::Path::new(env!("VQRO_TEST_VENDOR"));
    let selected = find_zig(vendor);
    assert!(selected.ends_with(".local/zig-0.17.1/zig"));
}
''')
            # Compile the exact source with its real dependencies, without running
            # its build-script main (and therefore without building the terminal library).
            dependencies = re.search(r"(?ms)^\[build-dependencies\]\s*\n(.*?)(?=^\[|\Z)",
                                     (ROOT / "Cargo.toml").read_text()).group(1)
            (root / "Cargo.toml").write_text('''[package]
name = "vqro-zig-selection-fixture"
version = "0.0.0"
edition = "2021"
build = false

[[test]]
name = "selection"
path = "selection.rs"

[dependencies]
''' + dependencies)
            shutil.copy2(ROOT / "Cargo.lock", root / "Cargo.lock")
            env = dict(os.environ, VQRO_TEST_VENDOR=str(ROOT / "vendor/libghostty-vt"),
                       RUSTC=RUSTC, CARGO_TARGET_DIR=str(root / "target"))
            compiled = subprocess.run([CARGO, "test", "--offline", "--manifest-path", str(root / "Cargo.toml"),
                                       "--test", "selection", "--no-run", "--message-format=json"],
                                      env=env, capture_output=True, text=True)
            if compiled.returncode:
                missing = missing_offline_crates(compiled.stderr)
                if missing:
                    self.skipTest("offline Cargo fixture missing local crates: " + ", ".join(missing))
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            artifacts = [json.loads(line) for line in compiled.stdout.splitlines() if line.startswith("{")]
            binary, = [item["executable"] for item in artifacts if item.get("reason") == "compiler-artifact"
                       and item.get("target", {}).get("name") == "selection" and item.get("executable")]
            fake = root / "bin"
            fake.mkdir()
            zig = fake / "zig"
            zig.write_text("#!/bin/sh\necho 0.15.2\n")
            zig.chmod(0o755)
            clean = dict(HOME=str(root), PATH=str(fake))
            wrong = subprocess.run([str(binary), "--nocapture"], env=clean, capture_output=True, text=True)
            self.assertNotEqual(wrong.returncode, 0)
            self.assertIn("needs Zig 0.17.1 (found Zig 0.15.2 at PATH zig)", wrong.stderr)
            self.assertNotIn("translate-c", wrong.stderr)
            local = root / ".local/zig-0.17.1/zig"
            local.parent.mkdir(parents=True)
            local.write_text("#!/bin/sh\necho 0.17.1\n")
            local.chmod(0o755)
            good = subprocess.run([str(binary)], env=clean, capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
