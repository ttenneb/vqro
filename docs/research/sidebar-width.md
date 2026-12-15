# Shared sidebar width (relay-67 option B)

The sidebar stays extension policy, using a generic split size `{"cells": N}` and optional
`resize: {"command": "name"}` delegation. Core only validates those declarations; clients allocate cells
and invoke available resize commands. Pure ratio layout behaviour is unchanged.

## Why resize delegation is needed

A client layout write followed by an autonomous sidebar observer write cannot provide one default Undo.
The observer does not inherit the human's invocation principal (D24), and its layout writes invalidate
the client's original compare-and-set undo preimages. The parent approved a generic split resize command:
TUI drags and bundled resize keys delegate before writing, and `sidebar.resize` commits the source,
other sidebar layouts and setting together under the live invocation proof. Missing commands fall back
to raw resizing; errors from an invoked handler never authorize a second raw effect.

The observer still propagates raw fixed-width changes from older clients. That compatibility fallback
cannot promise modern single-Undo behaviour. No sidebar identifiers are interpreted by core or clients.

## Migration deviation approved by ui-owner

The proposal suggested measuring the currently connected window. `client.list` has no viewport dimensions.
Rather than add a new reporting API for a one-time migration, ui-owner approved 30 columns (or an already
stored width). Startup migration is one transaction, `sidebar: fixed width`; it changes only sidebar split
sizes/resize declarations and the width preference. It is not rerun in reaction to Undo events.

## Geometry

Three cells are the normal minimum, including borders. Fixed children shrink first; flexible children
share remaining space by ratio with a three-cell floor. Below the sum of minima, each child retains at
least one cell when physically possible. A requested size can be smaller than three (for example an
explicit one-column setting). A narrow window never persists the temporary shrink just by drawing it
or by pressing/releasing an unmoved divider.

## Tests and rendered evidence

- `src/store.rs`: exact fixed-size and resize-declaration validation.
- `src/ui_model/split.rs`, `tests/fixtures/client/split-sizes.json`: shared integer allocation fixtures,
  narrow shrink order, physical limits, weighted remainder, preserved fixed drag entries.
- `src/tui/mod.rs`: horizontal/vertical layout and drag RPCs, including delegated versus raw resize.
- `extensions/clients/opentui/src/conformance.test.ts`: the same geometry fixtures.
- `tests/test_sidebar_width.py`, `tests/test_pane_basics.py`: policy transactions, migration preimages,
  coherent cache reads, retry, new layouts, missing-handler fallback and no replay after refusal.
- `tests/e2e_tui_workspaces.py`: private-core migration/revert, one default Undo across every layout and
  setting, typed editing, pinned workspace windows and saved width after core restart.
- Render harness/evidence: outside git, private render evidence.
  The harness uses a private fake core and private tmux server, never the live core or backend.
