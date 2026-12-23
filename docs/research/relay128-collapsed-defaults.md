# Relay-128: collapsed publication defaults, local folding and upgrade evidence

## Policy and remembered state

Bundled writers explicitly publish `expanded:false` for a genuinely new Stack slot:

- `collections_state.entry`: automatic Helpers, `collections.add_existing`, and explicit `vqro_placement.place` Stack launches (including `pi.new`).
- `tab_stacks.stack_entry`: tab-to-Stack conversion and moves into a Stack, retaining IDs unless a collision needs repair.
- Collection archive/unarchive moves create a slot in another container, so fold that slot while preserving its existing identity/body request. The Archived container entry was already folded.

All sizes, minima, unknown metadata, nodes and resource/view identities remain intact. Ordinary tab placement rejects Stack targets or searches only real tab groups. Empty-source recovery is an ordinary tab group, not another Stack-entry writer.

A runtime restart/restore/rebind is not a new slot. The existing restore membership hook updates its annotation/binding, not the layout tree; tests cover both saved expansion choices. Rust's current choice remains the existing window-local `StackState.expanded`, overlaid by stable container/entry identity. It is not a new persistence layer or another child list.

Owner clarification supersedes the original transactional bulk-fold brief: `client.stack` now accepts generic `expand_all` and `collapse_all`. They affect every immediate child in this window, including offscreen ones, ignore stale child-specific context, honor capture/input fences and retain drafts. They never write saved defaults, change another window, or create a transaction/Undo entry. The opposite all-fold action reverses the fold, rather than restoring a prior mixed arrangement. Header-menu contributions use the normal exact `stack_id` context. Hidden nested focus returns to its containing entry title.

## One-time shared-default migration

Collections startup first writes `doc/collections/default-collapsed-migration = {version:1}` as a separate CAS transaction. Only then does it change each affected layout in one recorded CAS transaction, note:

`collections: collapse children by default (undo restores)`

Only recognized Stack-child `expanded` fields change; every other layout field is retained exactly. Nested Stacks are included; ordinary tabs are untouched. A fresh install records the marker with no layout conversion. Known CAS conflicts use the existing bounded retry helper; unknown writes never retry. An interrupted/failed conversion is reported, not replayed on restart. Undo of a layout does not delete/rearm the prior marker.

**Visibility caveat:** surviving window-local choices still win. The migration becomes fully visible after a client restart or explicit Collapse all. It does not silently overwrite a user's current overrides.

## Evidence design

- Producer tests cover actual factory/launch/add-existing/Helpers/conversion/move/archive/unarchive paths, exact body metadata and preserved rebind layouts.
- Rust tests cover five folded title/status rows, all/offscreen folding, stale child context, other-window/shared-layout isolation, capture fences, drafts and nested focus.
- The upgraded-workspace harness captures real base-client collapsed/one-expanded before renders, restoring the exact fixture even on capture failure. The fixture explicitly seeds a legacy marker-absent layout with mixed expanded children and fixed14/min6 body declarations. It checks the exact permitted default-only delta, one attested collections transaction per changed layout and exact before-images. It invokes actual `workspace.revert` on those IDs, checks full tree/reference/metadata restoration, and retains that Undo-restored tree through the final core restart while checking the marker's exact entry/version.
- The Rust beside-collection case folds only that window, asserts the ordinary outer frame/title/no extra heading row, and verifies the shared Undo-restored layout entry did not change. All original input/settings/history/resource guards remain.
- In-memory upgrade guards refuse unrelated tree corruption, untrusted authors and extra transaction keys. Native install/Undo/restart and configured real Pi1.5.2 `pi.new` placement still need their actual execution receipts; unit success alone is not that evidence.

No live migration, install, backend/session alteration or model request is part of source preparation. Real-Pi placement proof is a separate private, model-free run; relay-121 framing alone is outside the agent-path requirement.
