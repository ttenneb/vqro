# Table action alignment (relay 98, part 2)

The TUI formerly drew each row's inline `actions` backwards from its right edge. Rows with different action
counts therefore started their first chip in different columns. The table's text-width reservation used the
widest action set, but painting still used each row's own width, leaving a ragged action boundary.

The table column layout now owns one shared action region for its filtered/expanded rows. It reserves the
widest row's chip widths, capped to retain each fill column's declared `min_width` (12 cells by default, or the
space otherwise available in an already narrower table). Ordinary column dropping remains unchanged. Nested
`child_table` groups use their own layout as before.

Table actions paint left to right from that region's common left edge. Complete leading chips are kept; if
some are hidden, the region reserves a plain `+N` label that opens that row's complete ordinary menu. The TUI
adds any missing inline-action menu equivalents to its local menu projection without mutating the publication;
existing equivalent commands/arguments/input keep their original menu labels. At extremely small widths where
even `+N` cannot fit, the same actions remain available through the ordinary row menu. Non-table inline action
positioning is unchanged.

OpenTUI does not advertise or render inline row `actions` (`extensions/clients/opentui/src/app.ts`, `FEATURES`
and `drawRow`); it has no corresponding backwards-chip layout. Its separate `column_actions` cells are unchanged.
No wire fields, extension API, provider or native execution behavior changes.

Regression coverage in `src/tui/panel.rs` compares rows with one, three and five actions at widths 100 and 48:
first-chip alignment, identical body cuts, visible-action rectangles and overflow. `src/tui/mod.rs` exercises
clicking the painted overflow label, retaining the row context and existing menu, and invoking the final hidden
action. Existing non-table action tests continue to protect their current behavior.
