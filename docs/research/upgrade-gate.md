# Upgraded-workspace release gate

Two fresh-install full gates missed failures in already-used workspaces: the saved paused-panel fallback crash
at 92e72e15 and ordinary agent input refusal at 006dcac7. `tests/e2e_upgrade.py`, registered as full-only
`e2e-upgrade`, exercises the real `scripts/dev-install.sh` path twice instead of copying candidate assets into
an invented installation.

## Invocation

The gate runner supplies the previous installed source revision explicitly:

```sh
VQRO_UPGRADE_BASE=<base-revision> scripts/check.sh full
```

The standalone historical-proof route is:

```sh
python3 tests/e2e_upgrade.py --base <base-revision> --candidate <candidate-revision> \
  --target "$CARGO_TARGET_DIR" --receipt "$EVIDENCE/upgrade.json" \
  --opentui-modules "$OPENTUI_NODE_MODULES"
```

OpenTUI defaults to one input/typing smoke case; `--opentui-matrix full` (or `VQRO_UPGRADE_OPENTUI_MATRIX=full`) restores the legacy matrix for nightly runs; Rust coverage is unchanged.

Without `--candidate`, the current checkout (including local changes) is installed. Existing Bun, pinned Zig,
Cargo, tmux, herdr-core and matching OpenTUI dependencies are prerequisites; nothing is automatically installed.
The trial client remains outside the bundled install map, so its candidate source runs against the genuinely
installed core without modifying the immutable extension closure. Dependency `package.json` and `bun.lock`
must match the candidate. Missing required dependencies fail, not pass or silently omit one renderer.

## Fixture and assertions

`tests/fixtures/upgrade_workspace.json` retains only the normalized ordinary layout geometry from the private
upgrade reproduction: a fixed 38-column sidebar, shell tabs around a split agent tab, and nested ordinary agent
tabs. Labels, paths, identities, transcripts and documents are synthetic; no private workspace/store is shipped.

The base's real Pi launcher starts 15 model-free `fake_pi.py` runtimes through its actual bridge and a private
herdr-core. Native message events supply long retained history; startup observes that history in each production
agent publication. The store also contains three shells, two workspaces, saved layouts, changed settings, a
user-disabled Icons declaration, and the paused binding plus restore menu from `agent_panel_fallback.py`.

Named checks cover:

- every enabled declaration running and zero supervised exits, after actual agent panels publish (spawned alone
  is not initialized);
- newly eligible defaults offered exactly once, user Off retained, exact saved layouts and existing settings
  preserved; additive presentation-profile adoption must retain the user's selected values;
- both actual PTYs, every agent composer at 160×45 and 120×35, with a unique draft verified inside the intended
  pane, no Too-small/input-paused/fallback surface; typing does not submit a native prompt;
- a second restart restores every agent composer, leaves defaults/settings/user choices unchanged, and restores
  exactly the same final layouts. Temporary provider-reconnect tab hints may change layout versions;
- no panel-item validation errors and no owned surviving processes.

Receipts record the harness hash, resolved source pins, installed core/bridge hashes, timings and named checks.
Screens, build/install logs and core/extension logs remain beside the receipt. Native-stop errors cannot skip
owned-process signaling/reaping, other worktree removals or directory unfreezing; teardown errors fail the cleanup
receipt, and final receipt writing is attempted even when cleanup raises. Child environments are constructed
explicitly, without inherited Herdr identity, credentials or endpoints; HOME, state, config, runtime directory and
backend endpoint are private. Cargo uses preexisting toolchain/dependency caches offline.

Private temporary children default to the checkout's ignored `.run/`. `VQRO_UPGRADE_SCRATCH` explicitly selects
another root (including a shorter endpoint path); only this setting is forwarded by the gate/supervisor. The
30 GiB free-space guard applies to whichever root is selected, and endpoint-length guards still apply.

## Shared-target freshness

The unchanged real installer can reuse stale release artifacts when another checkout's mtimes precede the last
build in a shared target. Source attribution and copied-byte equality do not prove those bytes were compiled
from that source. The upgrade harness therefore cleans only the `vqro` release package before each real install,
retains dependency artifacts, and requires the build log to identify compilation from the requested checkout.
This is test isolation, not a production-installer fix. Production installer hardening is a separate change.

## Historical witnesses

Required controls are 43f1c0e1 → 006dcac7 (Too-small RED), 0a3d2941 → 92e72e15 (three Agents crashes and invalid
panel-item RED), and 43f1c0e1 → 43f1c0e1 (GREEN). The fixed Collections pin 511e8a74 also passes from 43f1c0e1:
140 checks including all 60 client/viewport/pane typing cases, new defaults adoption, retained user Off and the
second restart. Warm private runs take roughly 3–4 minutes, below the ten-minute full-step target. Historical
witness receipts belong to the release evidence, not this repository; early harness/setup failures are diagnostic,
not product RED or release qualification.
