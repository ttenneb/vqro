# Easy tab groups

A tab group is an ordinary nested layout node, not an execution owner or an agent collection.
These commands change views/layouts, never collection membership. Cross-group **drag is not supported**;
use the menu/picker. Existing drag still reorders only within its own bar.

## Make a group without launching anything

Right-click a pane → **Make tab group here**, or invoke `panes.make_group` with an observed pane context:

```sh
vqro run panes.make_group '{"context":{"layout":"main","layout_version":1,"path":[0],"view":"one"}}'
```

This wraps just that leaf in `{tabs:[{title,node}],active:0}`. Its view and focus remain the same;
no resource is spawned, stopped or rebound. It is one durable CAS transaction and one Undo.
Inspect `workspace.get {"key":"layout/main"}` first; the version, path and view above are illustrative.
The exact registered example is checked against a private fixture in `tests/test_tab_groups.py`.

## New tab in this exact group

Click the group's **+**, or its tab menu → **New tab in this group** (`tabs.new_in_group`).
The small group-local actions menu lists **New shell** first, then available placement-supporting
launchers from [launch-placement.md](launch-placement.md): Pi, Codex, Claude Code and terminal-agent
aliases. Only commands registered and available in the live command list appear. This menu forwards
`placement:{where:"tab",layout,path,expect}`; the existing launchers still own execution and their
runtime/account/model choices. There is no second launch pipeline.

```sh
vqro run tabs.new_in_group '{"context":{"layout":"main","layout_version":1,"tab_path":[1]}}'
```

`tab_path` addresses the group's node, not a tab's content. Every group-menu row retains that exact
layout, path and version through subsequent launcher choices. Stale selection refuses before spawn;
post-spawn placement conflict reports the existing resource, never relaunches it. A shared popup
updated by another window cannot retarget this window's group. Prefix `n` retains its existing
new-shell behavior; the group-local menu is separate.

## Move a complete tab to a group

Tab menu → **Move tab to group…** (`tabs.move_to_group`) lists groups with layout, tab and pane
breadcrumbs, including groups in inactive tabs and other existing layouts. The current group is
visible but disabled; destinations inside the moved tree are disabled too. A layout without tabs
is offered as a destination using the existing root-wrapping behavior.

```sh
vqro run tabs.move_to_group '{"destination":"main","destination_version":1,"destination_path":[1],"context":{"layout":"main","layout_version":1,"tab_path":[],"tab_index":0,"view":"one"}}'
```

This exact example is checked against a fixture whose root tabs are `one`, `destination` (containing
a nested group), and `three`. Removing `one` shifts `destination` from `[1]` to `[0]`; the destination
is resolved **before** removal, so `one` lands in the original nested group, not a shifted path.
`destination_path:[]` selects a root group. For another layout, supply its observed version;
omitting `destination_path` selects its first group or wraps its tabless root. `group:true` moves
the entire source group, preserving its inner selections and split sizes. A whole group cannot move
into itself or any descendant; neither can a tab move into a group inside its own content.

The source needs `context.layout_version`; an explicit destination needs `destination_version`.
Both are fenced, even if an intervening edit left the selected node unchanged. Stale source, target
or CAS conflict says **select again; nothing moved**. There is no retry at a shifted path. An unknown
transaction outcome remains unknown, not a claim that nothing moved and not a reason to replay.

Same-layout moves use **one layout write**; cross-layout moves use **two layout writes in the same
transaction**. Both are one Undo. The destination selects the moved tab; inner selected tabs and
split sizes remain unchanged. Same-layout pane/palette moves retain focus on the moving view supplied in context. Known limit:
**moving from the tab menu focuses the moved tab, not the previously focused pane inside it**;
that context has no pane identity, so focus goes to the first visible leaf of the moved tab's selected
tree (never an inactive nested tab). The client-context follow-up is separate from this release.
Cross-layout moves keep the invoking window in its source layout, as with
[move-tab-workspace.md](move-tab-workspace.md). Remaining source tabs retain their selected tab when
possible. An emptied source group gets the existing `tabs-empty` recovery view, never an unasked
terminal. Moving does not stop/spawn programs, delete views, change resources or change workspace
membership. The existing `tabs.move_to_workspace` command and its compatible retry policy remain
available separately.

Checks: `tests/test_tab_groups.py` covers the registered examples, deep index shifts, source/target
fences, shared-picker refusal, one-transaction Undo structure, recovery, nested selection and no
execution on create/move; `tests/test_tab_workspace_move.py` guards the existing move machinery.
