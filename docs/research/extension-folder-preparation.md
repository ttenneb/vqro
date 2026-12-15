# Extension folder preparation (slice 4, 2026-12-15)

No source moves, saved-declaration changes, native helper changes, or live installation.

## Mechanism reused

- `src/manifest.rs` already resolves explicit declaration `manifest` relative to its extensions root or as an
  absolute core-host path. `src/server.rs::install_defaults` already forwards it. Folder metadata therefore
  needs no new execution-bearing manifest field or discovery fallback. `tests/extension_folder_manifests.rs`
  covers folder/flat/custom paths, defaults pass-through, disabled entries and missing metadata in safe mode.
- `scripts/extension-install-map.json` enumerates 154 Unix and 152 Windows copy rows. The two Unix-only testing
  assets preserve the old platform difference, not a new qualification. Observer assets, native census/closure
  generation and installed test-suite publication remain in their existing dedicated installers.
- `scripts/install_extensions.py` validates all selected source/output paths, stages beside the destination,
  preserves unrelated plain files, and publishes with rollback. Only `pi_bridge` retains whole-directory
  replacement, matching its old stale-code cleanup. A rollback failure retains the previous complete tree.
  This is single-writer, rollback-capable publication, not a crash-durable global installer transaction;
  binary/test/observer publication and Windows retained backups keep their existing rules.
- The dormant `entry` row generates a small in-process Python compatibility launcher. Current rows never use it.
  Its import precedence is explicit private directory, SDK, shared helpers, root, then interpreter stdlib;
  cwd, user site and PYTHONPATH do not choose shared modules. It preserves arguments and managed stdin lifetime.
  Retained flat paths do not create another supervised declaration or transfer authenticated custody.

## Private evidence

The initial six map/bootstrap regressions were run before implementation: five missing-implementation errors and
one installer-routing assertion failure. The expanded suite covers byte-equivalent platform file selection,
read-only preflight, unknown-file exclusion, source/output path/case collisions, generated flat/folder execution,
legacy imports (including dataclasses), managed stdin EOF, spaces/non-ASCII/quoted/backslash argv, hostile
cwd/PYTHONPATH, failed copying, failed publication and failed rollback.

The actual Unix developer installer was rehearsed before and after editing, each with a private HOME and an
explicit stub Cargo/product directory. The products only answer version/status; no real core, backend, agent or
native profile is started. Recursive comparison: **270 entries, 229 files; zero path, byte or permission-mode
changes**. This includes dedicated test/observer output and all nine identical stub binary inputs, not just the
154 map rows. This is copy/layout evidence, not native binary execution evidence. The unit regression separately
compares the complete map's file bytes against the legacy Unix and Windows selection mechanisms.

Native Windows/macOS execution remains unverified. No symlink migration, shell command construction, native
credential/keychain/profile-path move, sealed-asset census revision, receipt restamping or native-effect replay
belongs to this slice. Core recovery never reads the install map or Python launcher. Gate receipts are reported
separately against the clean final commit.
