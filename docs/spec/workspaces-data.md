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
