# Extension fixture layout audit — icons source move

The first icons pin exposed a fixture bug: copying root `*.py` copied the checkout launcher but omitted its owner target. The product map was correct; test fixtures were no longer emulating the installed layout. Complete-layout fixtures now call `tests/extension_layout.py::install_extensions`, which uses `scripts/install_extensions.py`, not package discovery or a second code census. The shell/Rust fixtures call that installer directly.

## Changed complete-layout fixtures

All paths below are relative to `tests/`:

| Family | Files |
|---|---|
| Provider/agent fixtures | `pi_provider_e2e.py`, `claude_launcher_e2e.py`, `codex_launcher_e2e.py`, `e2e_agent_stop.py`, `e2e_agent_origin.py`, `coord_harness.py` |
| Layout/TUI fixtures | `e2e_tui_providers.py`, `e2e_tui_keys.py`, `e2e_tui_paste_dropdown.py`, `e2e_tui_pane_basics.py`, `e2e_tui_workspaces.py`, `e2e_tui_sidebar_tree.py`, `e2e_workspace_tabs.py`, `e2e_tui_smoke.sh`, `e2e_same_setup.py` |
| Testing/client fixtures | `e2e_testing_unit.py`, `e2e_testing_rpc.py`, `e2e_testing_policy.py`, `e2e_text_client.py`, `e2e_opentui.py` |
| Scale/measurement fixtures | `e2e_sidebar_scale.py`, `e2e_tui_scale.py`, `agent_popup_latency.py`, `agent_panel_bandwidth.py` |
| Terminal-agent/upgrade/optional provider fixtures | `tier1_smoke.py`, `tier1_e2e.py`, `tier1_restore_e2e.py`, `upgrade_defaults.rs`, `e2e_rex.py` |

The shared helper and `test_account_install_assets.py` / `test_install_extension_tests.py` also change. The latter's installed branches all use the helper; its explicit moved-source branch remains a source copy. `test_account_install_assets.py` statically checks every listed Python fixture calls the map helper, checks the shell/Rust installer routes, and rejects returning to root Python globs. A private isolated startup control executes installed icons without a checkout or owner folder, with SDK/process/network effects mocked; its actual implementation constructs the expected extension, publishes the catalogue and reaches its run loop. Offline Unit controls separately exercise moved source and the real mapped install, including poison controls.

Fixture policy remains explicit. `defaults=False` preserves an existing private defaults file, or its deliberate absence, after installing code/data. This keeps provider-only/manual-extension fixtures from accidentally enabling all bundled defaults. Other fixtures retain their existing filtered defaults overlay. OpenTUI separately copies its development-only client (not a bundled extension) and shares its optional node dependency tree as before; it does not add that client to the product extension map. These fixture changes do not qualify optional/native clients or runtimes merely by changing their file copy mechanism.

## Deliberate exclusions from installed-layout conversion

- `test_extension_install_map.py` reconstructs the old source layout for the independent, unchanged legacy shell installer. Changing that fixture to the new map would destroy its oracle. Its compatibility-artifact drift controls also intentionally copy/generate source artifacts.
- `test_install_extension_tests.py`'s `source_tree=True` branch intentionally exercises checkout `icons.py → icons/main.py`. It is not an installed-layout claim.
- `test_pi_testing_plugin.py` and the limited source staging in `test_tier1.py` construct exact checker/sealed-subset controls, not full default extension installs. Their closures/contracts remain unchanged; no selected input is the icons implementation or manifest.
- `agent_conformance/part_b/runner.py`, `part_b/context.py`, `stream_bound_cases.py` and `item_metadata_cases.py` capture/verify explicitly supplied immutable source evidence, not installed products. Their contracts and historical hashes are not rewritten. See the identity check below.
- `e2e_testing_integration.py` resets only a defaults document over its already-created mapped `PrivateCore` fixture; that is a policy overlay, not a second code copier. Manifest-only synthetic fixtures similarly create their own test metadata.
- Source AST scans, source imports, fixture-native-program inventories, and historical Git snapshot readers do not construct an installed extensions directory. They remain source consumers. No production SDK/native/plugin/bridge/sealed file or census is moved by this repair.

## Immutable conformance identity check

The exclusions do include icons compatibility inputs:

| Capture/verification contract | Icons inputs | Result / activation scope |
|---|---|---|
| `part_b/runner.freeze` recursive snapshot | `icons.py`, `manifests/icons.json`, `icons/main.py`, `icons/manifest.json` | A private snapshot of the current source verified all four captured byte streams against its recorded SHA-256 map. Both compatibility targets are present; no old snapshot was modified. |
| `part_b/context.py` top-level code snapshot | `icons.py`, not its owner target or icons metadata | Its actual metadata records the copied shim hash. It declares coordination only, not icons. This remains a source-evidence closure, not a claim that every copied module is independently activated. |
| `stream_bound_cases.py` revision-bound viewer snapshot | `icons.py`, not its owner target or icons metadata | Exact historical viewer bytes/hashes are checked against their declared trusted Git revision. It activates agents, not icons; old recorded revisions remain valid. A new revision is not silently substituted. |
| `item_metadata_cases.py` top-level viewer verification | `icons.py`, not icons metadata | It verifies the declared current-kit viewer hash set, not an installed icons fixture; icons is not activated. |

Existing immutable-closure regressions passed: 38 stream-bound controls, 38 item-metadata controls, and the recursive freeze control. This demonstrates preserved identity checks, not new whole-table/native qualification. No receipt restamping, closure expansion, old bundle mutation or replayed native effects is part of this repair.
