# Text client: Stack outline

Run `vqro ui text`, then `show`. Each Stack has its name and ID; **every direct child** has its full title,
entry ID and expanded/collapsed state. Expanded children expose their ordinary numbered panes. Nested Stacks
work the same way; ordinary tab groups still expose only their active child. Explicit leaf `title_right` status
remains readable text, including its supplied dot; subtree status is not guessed.

```
stack choose helpers
stack expand helpers worker
stack focus helpers worker
stack enter helpers worker
view
stack collapse helpers worker
```

`stack focus` selects the title, not a composer. `stack enter` expands and focuses that child's ordinary body;
`view` lists its content. `stack next`, `stack prev` and `stack reveal` use the focused Stack/entry when IDs are
omitted. `stack choose <stack id>` lists all entries and their IDs without choosing one. `focus <pane>` and
`view <pane>` still work with the pane numbers from `show`. IDs containing whitespace can be addressed through
`run client.stack` with JSON arguments. `help`, `p`, `commands`, `safe` and contributed menus remain available.

The public `client.stack` actions use the frozen Stack contract. The text outline has no clipped viewport or
outer scroll: `scroll` reports that distinction rather than pretending to move a terminal. This client never
shows terminal contents or forwards terminal input. Expand/collapse/focus do not invoke commands on children,
change fallback `active`, transact saved defaults or affect another window. Repeated Stack occurrences retain
independent composer controls, drafts, recovery copies and panel display choices while hidden. Local state is
not durable across client restart. Removed declarations/occurrences retire local state with the existing notice.

The text client advertises `layout_stack`, but not adaptive-panel/profile rendering: it retains the single
ordinary readable panel fallback. Older clients and unknown presentation tags use the **same `tabs` list** as
ordinary tabs, with `active` choosing one child; they do not display simultaneous expansions. No second child
list or workspace projection is needed. `tests/test_text_client_stack.py` exercises this compatibility using
`tests/fixtures/client/stack.json`, plus outline controls and occurrence contexts without a core or socket.
