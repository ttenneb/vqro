# Move a tab (or group) between workspaces

For pane wrapping, group-local launches and same-layout moves with strict no-retry version fences,
see [Easy tab groups](easy-tab-groups.md). This recipe describes the existing cross-layout command.

`tabs.move_to_workspace` moves the **complete tab node**: splits, nested tab groups, their active
selections and all view/resource identities. It does not stop programs, spawn replacements, close
views, change workspace membership/coordination projects, change working directories or switch the
shared `workspace/active` default. The invoking window stays in the source workspace. The destination
selects the moved tab; other source tabs keep their selection, or the previous tab is selected when
its active tab moves (the next tab if it was first).

Right-click a tab → **Move tab to workspace…**, or choose **Move a complete tab to another
workspace/layout** in the command palette. Choose from existing layouts, named by their workspace
titles. Open the destination workspace once first if it has no layout yet. Picker rows pin both
layout versions; reopen the picker after a stale-selection error.

## Checked command example

The registration's example is executed by `tests/test_tab_workspace_move.py` on private fixtures:

```sh
vqro run tabs.move_to_workspace '{"destination":"other","context":{"layout":"main","tab_path":[1],"tab_index":0}}'
```

Here `main` and `other` are **layout names**, not filesystem paths. `tab_path:[1]` means the tabs node
is the second child of the root split; `tab_index:0` is its first tab. Both are zero-based. Read the
actual source/destination entries from `workspace.snapshot`; use the source entry version as
`context.layout_version` and the destination version as `destination_version` to fence a previously
observed selection. Omitted versions select from fresh state, but **both layout writes always carry
CAS expectations**, captured with their trees under one cache lock.

Optional arguments:

- `group:true`: move the entire tabs node at `context.tab_path` into one destination tab, preserving
  all its tabs and internal selection. Otherwise move only `context.tab_index` and its complete tree.
- `destination_path:[…]`: append to that exact destination tabs node, making its ancestor tabs active.
  Without it, append to the first tabs node; a layout with no tabs is wrapped, keeping its content as
  the first tab. An explicitly selected group that changes during a retry must be selected again.
- No `destination`: open the picker. Missing/ill-typed source context is `invalid`; missing layouts,
  stale versions, vanished source tabs and invalid destination group paths are `conflict`.
- The source context still requires `tab_index` for group moves, as supplied by tab menus/palette.

## Atomicity, recovery and Undo

The command uses one durable `workspace.apply` transaction with expected versions on **both** layouts.
If removing the last tab or a whole group, it leaves a valid recovery tab in the same source frame
(including panels and split sizes), using a `tabs-empty` recovery panel with **Open a new tab**.
This is intentionally distinct from initial Scratch: it must not trigger automatic first-shell startup
and overwrite the move's Undo versions. Recovery remains reachable without any execution backend.
The next tab opened/shown there replaces that known placeholder. Like `tabs-settings`, this concrete
manifest-declared recovery view is contributed at extension startup. Moves only reference it; they
never create or rewrite it.

At most three CAS attempts reload state and rebuild both writes. The same source tab/group must
still be at the selected path/index; a concurrent reorder never moves its replacement. Exhausted
conflicts report **nothing moved**. Other errors (including uncertain durability/acknowledgement) are
not retried and do not claim nothing moved: inspect snapshot/history rather than replaying the command.

**Undo once** reverts both layout values together. The startup recovery view, other existing view
declarations and running resources are untouched. Private real-core coverage of tab/group moves,
CAS versions, attribution, stale selection and single-step Undo is in `tests/e2e_workspace_tabs.py`.
