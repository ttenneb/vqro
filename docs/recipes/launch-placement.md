# Place a launched view

Placement is extension policy, shared by `tabs.open`, `panes.split`, `pi.new`,
`codex.new`, `claude-code.new`, `tier1.pi`, `tier1.claude` (including
`terminal-agents.*` aliases), `tabs.show` and `agents.show`. It uses public
workspace transactions and client replies, not a backend spawn option.

Omit `placement` to keep existing behaviour. Runtime and account choice popups
retain your placement, context, cwd and fresh-login selection.

```json
{"runtime":"pi","placement":{"where":"tab","layout":"main","path":[1],"expect":12}}
```

Pass this to `vqro run pi.new`. Inspect `workspace.get {"key":"layout/main"}`
first: `expect` is its version, `path` is the target tabs group's child-index
path. Tabs use their tab index; splits use their child index. An empty path
selects the root. This can target an arbitrary nested tabs group. Without a path,
`tab` uses the first tabs group (or wraps a layout without tabs).

### An unopened workspace or worktree

Its layout does not exist until opened or explicitly materialized. To create an empty
placement target without opening a shell, changing the shared workspace selection or
moving any window's focus, run:

```sh
vqro run workspaces.open '{"path":"/observed/worktree/path","materialize":true}'
```

The result includes `layout` (the stable name) and `created` (whether this call created
it). Empty means the tabs extension's neutral “No tabs yet” placeholder, not a shell:
the next tab placement replaces that sole placeholder, never real tabs. Tabs must be
available to prepare its single-owner placeholder. Read `workspace.get` for
`layout/<returned name>` and use that observed version
in `pi.new`'s explicit `placement`. Materialization sets the new layout's cwd/title;
it preserves any existing tabs/settings on repeats or concurrent creation, and returns
no client navigation directives. It does not add a workspace-list entry. Normal
`workspaces.open` remains a switching command; opening an already-materialized empty
layout keeps it empty. Explicit placement still returns client focus/reveal hints to
its own caller; a separate script does not apply those hints to another open window.

For `right`, `below` or `replace`, `path` must point to a view pane:

```json
{"placement":{"where":"below","layout":"main","path":[1,0],"expect":12}}
```

The invoking client's `context.layout`, `context.path` (`context.tab_path` for
`tab`) and `context.layout_version` supply omitted fields. Without an explicit
version, the extension pins its current snapshot **before spawn**. For scripts,
provide layout/path/expect explicitly. Invalid or stale targets refuse before
launch; a concurrent change after launch can still make placement fail. No
absolute path is silently rebased onto a different layout version.

`replace` removes only the selected view reference, never stops its resource or
deletes its declaration. Other references to that view remain unchanged. The
result includes `replaced:{view,resource,execution,stopped:false}` when a resource
was hidden, with `execution` = `running`, `ended` or `unknown` from a scoped read.
A still-running program produces both a result notice and a visible warning:
“the replaced pane's program is still running; reach it from the resource picker”.
Unknown execution says it **may** still be running, never that it stopped. A
failed placement does not claim the old pane was replaced.
Placement is one durable, undoable transaction. Undo does not undo execution.

`tabs.show_unplaced {view,title?}` is the no-retry option for an already bound view.
It refreshes once, returns `placement: "already placed"` without a write when the view
is in any observed layout, otherwise places it with read-only preconditions on **every
observed layout version** and the shared active-layout entry in the same transaction.
A concurrent change refuses placement, rather than rebasing or opening another tab.
It returns `placement: "opened"` only on confirmed apply. Unknown replies or an older
Tabs extension without this command are not permission to fall back to `tabs.show`.
Restore repoints the original view in its current positions; it never repeats a
saved split/tab choice or creates a second agent because placement failed.
Workspace creation and last-pane recovery create their own initial layout and
are not placement launchers.

## Popup capability

`{"placement":{"where":"popup"}}` opens an agent **panel** without changing
its layout. A popup has no layout/path/expect. Current clients cannot display
terminal views as popups: shells, programs and terminal-hosted (`tier1.*`)
agents refuse this choice **before spawn**, with a plain explanation and the
supported alternatives. This is a client capability limit, not an execution
restriction; a future capable client can lift it separately.

## Failure is not another launch

After an observed spawn, a placement conflict returns the existing agent/host
(or terminal `resource`) and `placement:{state:"failed",error:"conflict"}`.
The resource remains reachable through the resource picker/sidebar. Inspect it,
then use `agents.show` or `tabs.show` with a fresh placement fence. Never rerun a
launcher to fix a view position. An unconfirmed launch result likewise requires
inspection, never automatic replay.
