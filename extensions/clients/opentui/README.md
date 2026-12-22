# vqro OpenTUI client (trial)

A second terminal client for vqro on [OpenTUI](https://github.com/anomalyco/opentui), approved as a trial by the
human (Q-UI-4). It implements the `base`, `keys` and `terminal` profiles (D29, `docs/spec/core-protocol.md`,
"Clients and profiles"). **Optional and separately installed, never bundled** (human decision 2026-11-19, D29):
`scripts/dev-install.sh` and vqro's own installs leave it out; the built-in TUI stays the default and the rescue
client.

    cd extensions/clients/opentui && bun install   # once: pinned packages from bun.lock
    vqro ui opentui                                 # from a checkout whose extensions dir is this one

- `src/model.ts`: the client model, a third independent implementation (after Rust and Python) checked against
  `tests/fixtures/client/*.json` (`bun test`; `scripts/check.sh` step `opentui-model`).
- `src/rpc.ts`: LF JSON-RPC over the core's local endpoint; deadlines, nothing resent.
- `src/app.ts`: layout (splits, tabs, Stack occurrences), panels (pages, tree, toolbar, chips, select/options, prompts, wrap, follow,
  element and view-kind fallbacks), menus, palette, prefix menu with recovery, the safe-mode chooser, reply hints,
  `ui.notify`, themes and icon sets (ignored in safe mode), reconnect after a core restart. Drawn on OpenTUI's
  buffer by two layers: the screen, and menus/popups above terminal panes.
- `src/terminal.ts`: terminal views on `EmbeddedTerminalRenderable` (Ghostty's VT): attach with backend history,
  ordered `stream.input` (64 KiB chunks, 4 MiB paste limit, `overloaded` retried, nothing resent), keys encoded in
  the program's own keyboard mode, bracketed paste, `stream.resize`, fresh emulator and reattach after a gap.
  Query responses from the emulator are dropped: viewers never answer terminal queries.
- `src/stack.ts` and `src/adaptive.ts`: wide Stack geometry, stable qualified occurrence selectors, local presentation
  profiles and size adaptation. Expanded children use ordinary panel/terminal renderers with clipped logical viewports;
  collapsing and outer scrolling retain drafts and ordered terminal streams. The whole corner row resizes a body through
  one version-fenced write; preview/Escape and navigation never replay input. Numeric `fold` uses the ordinary disclosure
  row (unknown `fold_style` values, including the optional inline style, fall back to that presentation).

`bun tests/stack-renderer.ts` runs the native renderer qualification with an in-memory RPC recorder, a canned terminal
stream and synthetic panels/composer. It uses no core, provider, credentials or sessions. Model tests consume the shared
`stack.json` and `stack-occurrence.json` fixtures, including input sequences, profiles and legacy tabs fallback. These
checks are not joined visual/performance acceptance or a claim that the optional Stack contract is stable.

`bun tests/table-dialog.ts` qualifies generic child-table alignment, palette roles, pager placement, wrapped option
context and opaque dialogs in the native renderer at 80/40 columns, using the shared `child-table-parity.json` fixture.
It uses an in-memory RPC recorder only; no core, backend, credentials or agent is started. Set `TABLE_CAPTURE_DIR` to
retain exact native text/spans for comparison. `bun tests/pinned-child-table.ts` additionally checks text table rows,
folded bottom-pinned controls and draft-safe expansion above a compact composer. Unit regressions and the typecheck
remain `bun test` / `bun run check`. `bun tests/options-panel.ts` qualifies generic popup confirmation titles
and descriptions at80/40, negative Enter versus explicit affirmative selection, and explicit markers only when
context exceeds its height budget. Set `POPUP_CAPTURE_DIR` to retain native text/spans; it starts no core or agent.

`bun tests/first-inline-action.ts` qualifies primary declared actions and honest overflow counts at 40/80
columns. `ACTION_PUBLICATIONS` optionally supplies pure producer publications (`{cases:[{name,value,expected}]}`);
`ACTION_CAPTURE_DIR` retains exact native text/spans. It uses only an in-memory RPC recorder, never an agent.

Versions (2026-11-19): Bun 1.4.2 (already user-local at `~/.local/bin/bun`), `@opentui/core` 0.9.5 (MIT; its
Linux native library also contains FFmpeg, LGPL-2.1-or-later), TypeScript 7.0.2 and `@types/bun` 1.4.5 for
`bun run check` only. Panel features: the base set plus `icon_names`, `current_when`, `follow`, `list_detail`
and `embedded_views` (read-only references, `compose` in `src/model.ts`). End to end: `tests/e2e_opentui.py`.
