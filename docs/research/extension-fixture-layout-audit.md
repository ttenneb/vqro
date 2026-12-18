# Extension fixture layout audit — icons source move

The first icons pin exposed a fixture bug: copying root `*.py` copied the checkout launcher but omitted its owner target. The product map was correct; fixture copiers needed to resolve moved sources through that map. A first repair then staged full maps for deliberate subsets. The corrected repair preserves each subset, not just its defaults/activation policy.

`tests/extension_layout.py::install_extensions` selects stable installed destinations from the existing product map. The product installer's optional `files` argument validates/publishes only those map rows, without requiring unselected source files to exist. Unknown selections fail before writes; a selected compatibility entry requires its selected target; a partial package selection cannot delete unselected package files. Default product installation still selects the complete unchanged map. There is no second code census or new installed layout.

## All 29 changed fixture copiers and their input scopes

Paths are relative to `tests/`. “Python” means root installed `*.py` outputs, resolved to their authoritative source through the map; “packages” means the original `pi_bridge`, `pi_accounts` and `tasking_tools` inventories, not owner-folder discovery. Filtered defaults written by the fixture after staging remain fixture policy.

| Previous input subset, retained | Fixtures |
|---|---|
| Python + packages; **no manifests or preset** | `pi_provider_e2e.py`, `e2e_agent_stop.py`, `e2e_tui_scale.py`, `agent_popup_latency.py`, `agent_panel_bandwidth.py`, `e2e_sidebar_scale.py`, `e2e_workspace_tabs.py` |
| Python + all flat manifests + packages; no copied preset | `claude_launcher_e2e.py`, `codex_launcher_e2e.py`, `e2e_agent_origin.py`, `e2e_tui_workspaces.py`, `e2e_tui_sidebar_tree.py` |
| Python + all flat manifests + packages + original preset; no clients or tier1 assets | `e2e_tui_providers.py`, `e2e_tui_keys.py`, `e2e_tui_paste_dropdown.py`, `e2e_tui_pane_basics.py` |
| Python + all flat manifests + packages + **only** `tier1/vqro-pull.ts` | `tier1_smoke.py`, `tier1_e2e.py`, `tier1_restore_e2e.py` |
| Python + **only** `manifests/coord.json` and `manifests/agents.json`; no packages or native assets | `coord_harness.py` |
| **Only** `optional/rex/rex.json` | `e2e_rex.py` |
| Python + original preset + **only** the `pi_bridge` package plus its former `README.md` and `PROGRAM.md`; no manifests | `e2e_tui_smoke.sh` (shared helper CLI, then fixture-only document copy) |
| Python + original preset + **only** the `pi_accounts` package; no manifests | `upgrade_defaults.rs` (shared helper CLI). Its pre-existing ancillary non-Python root-data snapshot remains unchanged; Python always uses the map. |
| Previously whole-tree fixtures: complete product map | `e2e_same_setup.py`, `e2e_text_client.py`, `e2e_opentui.py`, `e2e_testing_unit.py`, `e2e_testing_rpc.py`, `e2e_testing_policy.py` |

The original native integration source overlay in `e2e_testing_rpc.py` remains explicit and unchanged; it is not replaced by an expanded/revisioned native census. OpenTUI separately retains its development-only client and optional node dependency link, outside the bundled extension map. These file-copy changes do not qualify optional/native clients or runtimes.

The shared helper and `test_account_install_assets.py` / `test_install_extension_tests.py` also change. The account layout controls retain Python + packages, without metadata additions. The testing-extension installed-suite fixture retains Python + manifests + preset, without adding packages or native assets. Other installed-suite branches previously copied whole trees and use the full mapped product. The explicit moved-source branch remains a source copy.

## Input-set and startup controls

`test_account_install_assets.py` parses every subset fixture's literal selectors and stages it privately. Its expected file sets come independently from the old root-Python/manifest/package inventories and explicit asset names, not from the selectors or production map. It checks **exact file-set equality**, including the one-file Rex fixture, coordination's two manifests/no packages, all previously manifest-free fixtures, and the shell/Rust/testing-suite subsets. It also checks the fixture call routes and rejects returning to root Python globs. The shell control executes the actual marked copy block from `e2e_tui_smoke.sh`, not just the map helper: its exact set includes the two formerly recursively copied bridge documents (107 files with the current source). Those documents remain fixture-only; the production map is not widened.

A private isolated startup control executes mapped icons without a checkout or owner folder, with SDK/process/network effects mocked; the actual implementation constructs the expected extension, publishes the catalogue and reaches its run loop. Offline Unit separately exercises moved source and the real mapped install, including product/test poison controls. Defaults preservation (including deliberate absence) has its own control.

The generated checkout launcher deliberately owns process import precedence. Importing it into the shared unittest process exposed a lazy `pi_session_tui` import failure in quick. The icons mocked-import fixture now restores its caller's `sys.path` in `finally`, without weakening launcher isolation or editing the SDK/bootstrap contract. A focused icons-then-session-observer sequence was RED before this fix and GREEN after it. The ordinary shared quick suite also exercises the formerly failing lazy import; no cached-module `find_spec` check is claimed as independent path-discovery evidence.

## Deliberate source/evidence exclusions

- `test_extension_install_map.py` reconstructs the old source layout for the independent, unchanged legacy shell installer. Changing that fixture to the new map would destroy its oracle. Its compatibility-artifact drift controls also intentionally copy/generate source artifacts.
- `test_install_extension_tests.py`'s `source_tree=True` branch intentionally exercises checkout `icons.py → icons/main.py`. It is not an installed-layout claim.
- `test_pi_testing_plugin.py` and the limited source staging in `test_tier1.py` construct exact checker/sealed-subset controls, not full default extension installs. Their closures/contracts remain unchanged; no selected input is the icons implementation or manifest.
- `agent_conformance/part_b/runner.py`, `part_b/context.py`, `stream_bound_cases.py` and `item_metadata_cases.py` capture/verify explicitly supplied immutable source evidence, not installed products. Their contracts and historical hashes are not rewritten. See below.
- `e2e_testing_integration.py` resets only a defaults document over its already-created mapped `PrivateCore` fixture; that is a policy overlay, not a second code copier. Manifest-only synthetic fixtures create their own test metadata.
- Source AST scans/imports, fixture-native-program inventories, and historical Git snapshot readers do not construct installed extension directories. No production SDK/native/plugin/bridge/sealed file or census moves in this repair.

## Immutable conformance identity check

The exclusions do include icons compatibility inputs:

| Capture/verification contract | Icons inputs | Result / activation scope |
|---|---|---|
| `part_b/runner.freeze` recursive snapshot | `icons.py`, `manifests/icons.json`, `icons/main.py`, `icons/manifest.json` | A private current-source snapshot verified all four byte streams against its recorded SHA-256 map. Both compatibility targets are present; no old snapshot was modified. |
| `part_b/context.py` top-level code snapshot | `icons.py`, not its owner target or icons metadata | Metadata records the copied shim hash. It declares coordination only, not icons; this is source evidence, not a claim that every copied module is activated. |
| `stream_bound_cases.py` revision-bound viewer snapshot | `icons.py`, not its owner target or icons metadata | Exact historical viewer bytes/hashes remain checked against their declared trusted Git revision. It activates agents, not icons; no new revision is silently substituted. |
| `item_metadata_cases.py` top-level viewer verification | `icons.py`, not icons metadata | It verifies the declared current-kit viewer hash set, not an installed icons fixture; icons is not activated. |

Existing immutable-closure regressions passed: 38 stream-bound controls, 38 item-metadata controls, and the recursive freeze control. This demonstrates preserved identity checks, not new whole-table/native qualification. No receipt restamping, closure expansion, old bundle mutation or replayed native effect is part of this repair.

## Batch 2: gestures, themes and keys (2026-12-18)

These three owners reuse the same map-driven fixture machinery. No copier selector or declaration changes:
all existing Python subsets select their original flat destinations, metadata remains absent where it was absent,
and Rex stays one file. Exact input-set controls above remain intact; mapped-byte and standalone-start controls
now cover all three owners alongside icons. Shell-only bridge documents remain explicit fixture overlays.
Themes' palettes and keys' profiles are inline implementation data, so unchanged installed Python bytes include
the complete data; no new asset namespace is needed. Shared display/SDK modules do not move.

Separate source and real mapped-installed offline Unit controls retain suite IDs and verify owner/installed
provenance plus failing product/test poison controls. Themes uses runpy and checks exact `__file__` in its suite;
keys also checks the shared display module's selected root. Immutable conformance snapshots keep their existing
source-evidence contracts and activation limits (coordination/agents, not these appearance/input owners).
No old snapshot, closure, trusted revision or receipt is rewritten. Final clean-pin gate evidence is separate.
