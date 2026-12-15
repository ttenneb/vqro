# Composer soft wrapping (relay-70)

The long-input ellipsis was an existing omission, not an option-A frame regression.
`git log -L` over `src/tui/panel.rs`'s composer drawing traces the hard-line iteration,
`truncate(line, width - 2)` and clamped cursor to **c53c706d (2026-11-19)**.
Draft-dependent height was added in **99f736a8 (2026-11-20)** using the number of hard
lines. **868f5724 (2026-12-04)** added the option-A rules and retained both behaviours.

## Implementation

- `src/ui_model/composer.rs` computes pure width-aware visual rows and cursor cells,
  retaining scalar text offsets for editing and clicks. Words wrap; oversized words
  break between graphemes, measured with `unicode-width`, as in markdown rendering.
- Draft whitespace is retained exactly, including trailing/leading spaces at soft
  boundaries. Only explicit newlines produce hard row breaks. Soft rows do not
  change the draft or submitted text.
- The TUI measures the same layout it paints, caps the text area with the existing
  `composer_height_for`, and follows the cursor within that area. A cursor at an
  exactly full row's end uses the spare right margin, not an extra text row.
- Draft hits carry the viewport origin and width. Clicks and wrapped Up/Down map
  display cells back to grapheme boundaries. A soft-boundary offset belongs to the
  next row; clicks/motion beyond a short soft row stop at its last grapheme so they
  remain on the targeted row. Home/End still target hard lines. Unwrapped Up/Down
  retain their existing character-column behaviour. No new sticky-column state.
- Copy captures the painted draft before painting its cursor and restores meaningful
  trailing spaces; soft rows join without inserted newlines. Rules/controls stay out.
- OpenTUI implements the same layout against `composer.json`'s `layout_cases`, grows
  and follows the cursor, and uses matching boxed text-area geometry. Its existing
  controls are unchanged. Scrollbars reserve a cell before measuring/painting so
  they cannot overwrite the draft cursor. No extension or wire additions.
- The line-oriented text client accepts a whole draft through its existing command
  input (`extensions/clients/text.py`); it has no live visual draft area to wrap.

## Regression evidence

A RED snapshot of the pre-fix renderer with the new growth/copy/scroll regression
assertion fails because a long single hard line still measures four total rows
instead of six. Shared fixture cases cover words, long words, CJK, combining marks,
ZWJ emoji, emoji presentation, hard/empty lines, full-width endings, click offsets,
vertical movement, viewport following and unchanged Home/End. TUI renderer tests
also cover copied whitespace and real list/detail click/key routing; OpenTUI tests
exercise actual drawing and click routing with its existing renderer stand-in.
