# Workspaces live data (extension-owned)

The bundled workspaces extension publishes `data/workspaces` through `view.publish`:
`{"data": [workspace, ...], "at": <publication time>}`. This is presentation, never membership or removal authority.
Each workspace identifies `path`, `name`, `layout`, optional Git identity/branch and its `worktrees` rows.

## Git observation status

Every workspace/worktree row has boolean `checked`:

- **`false`**: applicable Git facts have not all been successfully observed. Missing `dirty` or `ahead` means
  **not checked/unknown, never clean or zero**. A partial successful observation may still supply one field.
- **`true`**: last-good applicable facts are available. `dirty` is the porcelain-status entry count; `ahead` is
  commits not on the chosen parent branch, when that comparison applies. It is absent on the parent and when
  no parent branch can be compared. This flag does **not** promise current freshness.

A failed refresh retains last-good fields/observation status rather than flickering to an unknown value. Hidden
rows can retain cached facts, including for `changed_only`, until shown or explicitly refreshed. Plain folders
have no applicable Git facts; check `git` before interpreting the observation fields.

## When facts are read

Startup discovers topology and publishes explicit unchecked rows until an interface needs their facts. Adding a
workspace is a change event: before its first nonempty publication, observe that entry and the worktrees kept by
its default sidebar filter/cut. Opening/reselecting an entry likewise schedules that default scope even with no
client or published sidebar rows. The worktree selector/defaults are shared with the sidebar, not duplicated.

Otherwise the coalesced worker follows published sidebar page/tree visibility, expansion, cheap common-directory
worktree topology stamps and a five-minute visible-row catch-up. This is not pixel-viewport telemetry. Explicit
`workspaces.refresh` forces a full fact scan. No periodic hidden-worktree status sweep is introduced.

Membership and removal always read live membership/ownership with CAS fencing; `checked`, cached badges and
publication time never authorize an effect. `at` is publication time, not a per-field freshness timestamp.

## Missing folders and layout cleanup

An optional `missing: true` on a workspace **or worktree child** means its folder was explicitly observed absent
(`FileNotFoundError`) during the existing scan. Git failure, access denial and other filesystem errors never
establish absence. A later present/unknown observation clears the badge; an absent badge does not prove presence.
No extra Git sweep or automatic cleanup is introduced.

Missing sidebar/switcher rows offer `workspaces.remove {path, missing_only: true}`. This is an **interactive,
layout-only** intent, not the ordinary removal command's script-confirmation flow. It always refuses script
interaction with structured `next` information and no chooser, including when `confirm`, a guard or UI-shaped
layout context is supplied. Normal removal and `only_this` retain their existing semantics.

The popup reveals **Cancel** first. Collapsed Details names the saved listing/layout/settings that will be
removed and shared/active/uncertain layouts retained. It lists retained terminals with bounded native foreground
observations or explicit unknown (never an idle claim), plus Show through existing `tabs.show`; agents/bridges
are kept and are not given a terminal-close shortcut. The user reviews and closes each terminal through the
normal tab-close flow. Cleanup itself never stops, respawns or forgets a resource, and retains every view.
Retained unplaced terminals remain accessible through the existing sidebar/resource picker.

Only the missing folder's own layout is considered, not its still-existing siblings. A separately saved owner
retains a shared layout. An unsaved Git child may release its sole containing entry's layout without
unregistering the parent repository. Cached topology is conservative retention evidence; uncertain Git
ownership retains rather than deletes. As in ordinary removal, an active layout remains when no main layout
exists. The confirmation binds membership, layout/settings/view versions and observed ownership; changed scope
requires reopening. Absence is rechecked before the single workspace transaction.

Undo restores layout/listing state through ordinary transaction history. It does **not** reopen a terminal the
user separately closed; native resource lifecycle is outside workspace Undo.
