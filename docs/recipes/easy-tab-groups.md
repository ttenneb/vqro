# Easy tab groups

A tab group is an ordinary nested layout node, not an execution owner. A Stack uses the same
ordered children with several independently expandable bodies. These commands change layouts,
never execution or agent authority. Cross-group **drag is not supported**;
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

Without an explicit `launch`, that CLI example requests the action picker and script mode refuses it with
`next:`. A script can instead supply a currently available `launch` such as `tabs.open` up front; use the
interactive group menu when a human should choose. `--legacy-interaction` is only for a client deliberately
consuming the chooser result, not permission to infer a choice.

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

## Convert one group to Stack, or back

Tab menu → **Convert this group to Stack** (`tabs.convert_to_stack`) converts just that group.
Commands → **Convert one existing tab group to Stack…** (`tabs.migrate_to_stack`) offers the same
operation through a layout/group breadcrumb picker. Opening the picker writes nothing; select one
group deliberately. The Stack heading menu offers **Convert this Stack to tabs** for the reverse
operation. Existing tabs are **never automatically converted**, including after an upgrade.

```sh
vqro run tabs.convert_to_stack '{"context":{"layout":"main","layout_version":1,"tab_path":[]}}'
vqro run tabs.convert_to_tabs '{"context":{"layout":"main","layout_version":2,"stack_path":[],"stack_id":"observed-stack-id"}}'
```

Inspect the layout/version first; these are illustrative selections. Each direction is **one durable
CAS transaction and one Undo**, restoring the exact previous tree, including unknown metadata.
Conversion does not spawn, stop, rebind or copy resources/views. Tabs → Stack supplies missing stable
container/entry IDs; entries otherwise retain their titles, nodes, order, fallback selection and metadata.
No body-height override is imposed: existing sizes/defaults survive; omitted ones use the Stack contract.
New Stacks explicitly bind `agent-view` to `doc/collections/profiles/<stack-id>` with
`{"values":{"tools":"summary","thinking":"hide"}}`, matching Helpers rather than
inheriting agents' standalone preferences. The record is created in the **same transaction**; Undo
removes that newly created record along with restoring the group. An existing explicit profile binding
and its preferences are preserved, including when converting back from tabs.
Stack → tabs changes only the presentation tag, retaining IDs, sizes, saved expansion and profile bindings
for conversion back. Current expansion/focus/drafts remain client-local; arbitrary moves/conversion do
not promise local draft transfer. Older clients see this same list as ordinary tabs.

## Move a Stack child to Stack or tab group

Stack child menu → **Move child to Stack or tab group…** (`tabs.move_stack_child`) uses the
**same shipped group picker and transaction engine**, not another
membership list. Its source context is `layout`, `layout_version`, `stack_path`, `stack_id` and
`stack_entry_id`; the entry ID identifies the complete child subtree, not a view/resource name.

```sh
vqro run tabs.move_stack_child '{"context":{"layout":"main","layout_version":2,"stack_path":[],"stack_id":"observed-stack-id","stack_entry_id":"observed-child-id"}}'
```

With no destination, that CLI example requests a picker and script mode refuses it with `next:`; scripts
should supply the observed destination fields below instead. The interactive picker explicitly labels
**Stack: title** versus **Tab group** destinations. The tab move picker
can also choose an explicitly labelled Stack. Default new-tab placement still skips Stacks.
An explicit move accepts `destination`, `destination_version`, `destination_path` just like
`tabs.move_to_group`. A Stack destination also needs its observed `destination_stack_id`; the labelled
picker supplies it, while an unqualified legacy tab-group destination refuses. Both source and
destination are fenced; stale selections, self/descendant moves
and CAS conflicts refuse without retry. A moved entry keeps all metadata; only a missing/colliding
entry ID at a Stack destination is assigned a new container-local ID. Empty sources use the existing
recovery view, never a new shell. One Undo restores both exact trees/IDs. Same-layout moves return
Reveal before Focus for the resulting `occurrence:{entries:[{stack_id,stack_entry_id},…],view}` selector, not just a
view ID. A structural Stack title with no focused leaf never invents a first descendant. If a selector
still matches several leaves within the moved subtree, no focus request is emitted. Legacy tab
close/cleanup does not delete Stack children; use explicitly named Stack removal/stop actions instead.

Checks: `tests/test_stack_groups.py` covers conversion, migration and Stack moves; real core history/
Undo is checked by `tests/e2e_stack_groups.py`. `tests/test_tab_groups.py` covers the registered examples, deep index shifts, source/target
fences, shared-picker refusal, one-transaction Undo structure, recovery, nested selection and no
execution on create/move; `tests/test_tab_workspace_move.py` guards the existing move machinery.
