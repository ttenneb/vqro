# Checked onboarding commands and input diagnostics (relay-78, rows 1–2)

## Row 1

Examples live in the existing command registration **title** (visible in `command.list`), not new wire/SDK metadata. The checked trial set is:

- `workspaces.add`, `workspaces.open`, `workspaces.switch`
- `tabs.show`, `tabs.close` (`keep:true` leaves programs running; closing the last tab still creates a shell)
- `agents.show`, `agents.configure`, `agents.send`
- `pi.new`
- `coord.inbox.window`, `.send`, `.list`, `.get`, `.op`, `.edit`, `.report` (also `coordination.*`)

Run with `vqro run <name> '<JSON args>'`; `vqro call command.list '{}'` discovers registrations. Paths, resource/view IDs, layout paths and settings choices in examples are **illustrative**, not machine defaults: inspect the current snapshot/resources/config first. `tab_path` is the index path to the tabs node, and `tab_index` is zero-based. Pass the observed `context.layout_version` for compare-and-set protection. Do not close your own agent tab as an onboarding experiment.

Coordination examples use `$op`, `$submission`, `$delivery`, `$revision`, `$claim`, `$consumer` as explicit substitution markers. Read `inbox.window`, use its epoch plus a unique suffix for each new operation, retain the operation ID, and inspect `.op` on uncertainty rather than replaying. Use the returned delivery/revision for pending edits. Exact grants and declared runtime modes must already exist; no fallback mode is implied. `inbox.report` is **consumer delivery evidence**, not a worker's findings/completion report: send those as `inbox.send` content. A released claim asserts no insertion/read/completion.

Tests extract JSON from the actual registration titles and execute the handlers against private in-memory fixtures. They verify workspace/view selection, one fake Pi spawn, agent configuration and native send arguments, and coordination send/get/edit/op/list plus an original-claim release. Tests are in `test_workspace_tabs.py`, `test_agents.py`, `test_pi.py`, and `test_coordination_service.py`; no native agent/model is launched.

### Direct-index audit

Searched both quote styles of `ctx[...]` and `args[...]` throughout `extensions/`.

- Tabs: validate required layout/tab path/index and their shapes before lookup. Well-shaped stale paths/indices remain conflicts, not malformed input. Showing a terminal view now retains the invoking layout (the example regression exposed the dropped context).
- Panes: every layout-editing command uses validated layout/path; kill names resource/kind; show names picked/view. Optional tab scope is checked before indexing. Missing view in break no longer indexes an absent field. Moved/missing selections report conflicts, including out-of-range tree traversal.
- Sidebar: kill names a missing/invalid resource and distinguishes a disappeared resource. Text paging and preset/show indexing were already behind presence/type checks.
- Workspaces: startup's direct `value` index already follows a boolean guard. Path-taking open/shell/remove now explicitly require a path; omission can no longer accidentally select the extension process's current directory. Other command arguments are read via `.get` or guarded alternatives.
- Agents: target omission is distinct from a vanished resource, without bypassing authoritative current view bindings. Configure names missing id/value; v0 answer names missing epoch/revision instead of implying a once-valid selection changed. Optional caps_rev is no longer directly indexed on graceful stop. Remaining request/value/text/revision/inventory indices have presence, type, equality or current-inventory guards.
- Settings: toggle no longer silently ignores missing targets or directly indexes an unknown/nonboolean client option.
- Tmux server UI: no text intentionally opens its confirmation popup; supplied text now names missing confirmation fields and rejects non-string text before any effect. Changed observed instance/count stays a conflict.
- Remaining direct indices in accounts/runtime launchers, coordination policy/engine, tasking, testing, clients and bridge helpers follow exact-key/type validators, presence guards or validated internal dispatch. These are not new unguarded UI context requirements; their existing policy/authority checks are retained. No provider/native or core validation is changed.

A missing required field is `invalid`; a correctly shaped selection no longer found is `conflict` (existing runtime-specific `stale`, `not_found` and `unavailable` remain where they describe actual observed state). No SDK schema, persistence field or automatic effect retry was added.

## Row 2: entry inspector

`vqro run settings.inspect '{"key":"workspace/active"}'` returns structured writer evidence plus a client popup instruction. The palette prompts for the same key as `text`. Optional `limit` (1–100; default 100) bounds the **transactions** read; at most ten matching writers are shown, newest first. Each entry gets a separate ephemeral popup publication with a refresh action. Inspection never writes a workspace transaction, persists writer metadata, or publishes the entry's value.

The command reads existing `workspace.history` then `workspace.get`. A history change's `after_version` must match the subsequently observed entry version before it is identified as the current writer. An intervening write, eviction, or a write outside the requested window yields **unknown**. Absent entries have no current version: recent deletion transactions remain visible, but cannot prove who last deleted an absent key. Oversized/unavailable history yields unknown with the actual error kind, not a fabricated author or an automatic effect retry. Failure to read the entry itself remains an explicit RPC error.

Rows preserve actual `author`, the distinct actor/effective principal/initiator/label attribution, optional causal attribution, `on_behalf_of`, and `at_ms` (Unix milliseconds). Missing legacy metadata stays unknown. Neither the inspecting caller nor the initiating agent replaces the recorded writer. Labels do not become identity evidence; author spelling is not inferred from actor or extension name.

`test_entry_inspector.py` covers exact-version proof, missing/evicted/out-of-window history, a racing version, deletion, legacy unknown attribution, bounded/error behaviour and rendered evidence. `test_settings.py` exercises the registered example, text input and ephemeral popup. The new test is included in the existing shipped Settings Unit suite, and both helper modules have explicit existing product-map asset rows (no installer mechanism changes).
