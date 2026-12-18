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
  Copy classes remain distinct: former Unix plain `cp` outputs keep existing destination permissions or create
  with source permissions filtered by umask; the 17 package rows retain `copy2` metadata semantics. Windows's
  former `Copy-Item` class copies source attributes throughout; native ACL behavior remains unverified.
- The dormant `entry` row generates a small in-process Python compatibility launcher. Current rows never use it.
  Its import precedence is explicit private directory, SDK, shared helpers, root, then interpreter stdlib;
  this only controls post-startup path precedence. Startup hooks may already have run and preloaded modules;
  changing sys.path cannot undo that. Activation should use literal `python3 -I -S -B` argv (no shell), while
  retained old argv has only the narrower lookup guarantee. It preserves arguments and managed stdin lifetime.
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
154 map rows. That first rehearsal covered only the default umask and fresh outputs, not all permission states.
This is copy/layout evidence, not native binary execution evidence. The unit regression separately compares the
complete map's file bytes against the legacy Unix and Windows selection mechanisms.

Review found that the first implementation wrongly used copy2 for the former Unix cp outputs. The expanded
regression executes the unchanged pre-folder shell installer (`tests/fixtures/install/dev-install-before-folders.sh`,
from `cb6de2d7`) and the current shell installer against private roots with stub Cargo/products, not a Python cp
model. Under umask 022 it failed RED for customized existing outputs; under 077 it failed for both fresh and
existing outputs: 137 mode differences in each failing case. The corrected copier preserves the two output
classes. All four complete before/after tree comparisons now cover bytes **and modes**, with pre-existing
0600/0755 output modes and an unrelated file. Dedicated observer/test outputs and binary install modes remain
part of these comparisons. A startup-hook negative control demonstrates the old-argv limitation; isolated
launcher execution is tested with `-I -S -B`.

Native Windows/macOS execution remains unverified. No symlink migration, shell command construction, native
credential/keychain/profile-path move, sealed-asset census revision, receipt restamping or native-effect replay
belongs to this slice. Core recovery never reads the install map or Python launcher. Gate receipts are reported
separately against the clean final commit.

## Slice 5, first owner: icons source only (2026-12-15)

`extensions/icons/{main.py,manifest.json}` now owns the unchanged implementation and metadata.
The flat `icons.py` is a generated **checkout-only** launcher from the existing installer bootstrap;
`manifests/icons.json` is a generated checkout compatibility copy. Regeneration commands are in
`extensions/icons/README.md`. Quick's discovered `test_extension_install_map.py` regenerates both in a private
root and compares exact bytes, with hand-edit negative controls for each artifact. Do not edit the copies.

Only the two install-map **source** paths change. Installed code remains the original flat `icons.py` and
`manifests/icons.json`, not a launcher or new folder; copy classes, modes, platform filters and all declaration
fields/default versions remain unchanged. Updated test bytes invalidate evidence normally; this is not receipt
restamping. The independent legacy-installer oracle reconstructs its two original flat inputs from the approved
move pairs (not the production map), then runs the unchanged old shell installer. Complete tree bytes/path/mode
comparisons retain fresh/existing and umask 022/077 cases. A wrong-source control installs the checkout shim and
proves it breaks equivalence. Unix and Windows file-selection comparisons remain private simulations, not native
Windows ACL/runtime qualification.

The static dependency scanner resolves this repository's installed program/manifest/helper destinations through
the explicit map to real source ASTs. It never imports an extension or scans only a generated `exec` shim.
External `--extensions` fixtures retain flat behavior and cannot borrow repository source. Positive/negative
fixtures cover moved code, mapped helpers, authoritative metadata and undeclared registrations/uses.

The icons suite runs both through checkout compatibility against moved `main.py` and through actual mapped
installed `icons.py`, including offline Unit discovery and installed-product/test poison controls. Both preserve
suite ID `icons`; `tests.json` needs no changes. Built-in recovery remains Rust-only; the existing
`extension_folder_manifests` fixture covers absent owner program plus missing metadata in safe mode without
Python/bootstrap/map dependency. SDK and shared helpers stay at their current paths. No sealed or native input
is touched. In particular `testing_unit.py`, testing helpers and runner/custody/identity files can participate in
conditional tier1 seals: a later move intersecting those inputs is a stop/report, not an ordinary source rename.

Targeted private checks passed for the first owner. Source review then caught full-gate fixtures copying only
flat checkout launchers without their targets. Fixture copiers now use the existing mapped installer with exact
row selection where they previously staged subsets; whole-layout fixtures remain whole. Input-set controls,
changed-fixture lists and deliberate source/evidence exclusions are recorded in
`extension-fixture-layout-audit.md`. No package/closure contract was expanded to hide that fixture error.
Final quick/full gate receipts and review remain separate clean-pin evidence; no live installation or declaration
migration is part of this source-only pin.

## Slice 5, batch 2: gestures (2026-12-18)

`extensions/gestures/{main.py,manifest.json}` follows the same source-only pattern with unchanged implementation,
metadata and source modes. The five bindings are inline data, not separate assets. Generated checkout copies,
map-selected legacy destinations, independent inverse-move oracle and drift/wrong-shim negatives cover gestures
alongside icons. Source and mapped-installed offline Unit exercise the real seven-test suite with product/test
poison controls; mocked checkout imports restore the caller's import path. Static scanning checks the mapped
owner's actual binding command references. Existing fixture selectors and exact input sets remain unchanged;
mapped-byte and isolated standalone-start controls now include gestures. Final clean-pin gates are separate.

### themes

`extensions/themes/{main.py,manifest.json}` repeats that pattern. All palette, accent and preview data is inline
in the unchanged implementation: the map emits it at the original installed `themes.py`, with no separate asset
paths. The existing runpy-based suite now asserts exact owner/installed provenance; both source and mapped-installed
offline Unit have product/test poison controls. Mapped static scanning sees `themes.apply`, `themes.accent` and
the `themes` publication. Compatibility drift, legacy bytes/modes and exact fixture-subset/start controls include
themes without changing a selector, palette, saved setting or receipt identity. Final gates remain separate.

### keys

`extensions/keys/{main.py,manifest.json}` completes this batch. All profile data is inline in the unchanged
implementation; no separate profile files exist. The map still emits installed `keys.py` and the old manifest
path, while shared `vqro_display.py` stays at its original root destination. Source and installed offline Unit
check both module origins, preserve the existing 15 policy controls, and reject product/test poisoning. Mapped
static scanning sees `keys.profile`, `keys` publication and profile command strings. Checkout imports restore
the caller's path. All three owners retain original implementation/metadata bytes and modes, generated-copy
drift checks and wrong-shim controls. No fixture selector, default, SDK/native/sealed input or recovery code changes.
