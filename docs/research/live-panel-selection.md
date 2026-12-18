# Live panel selection (relay-80)

## Reproduction and cause

A private fake core, with no extensions or native agent runtime, publishes a synthetic agent panel:
Working spinner, two stable transcript rows, and a changing streaming tail. The real `vqro tui` is driven
through a private tmux PTY with SGR mouse presses, drags and releases. On the parent revision, four tail
publishes during a two-row drag remove its highlight and no OSC 52 copy is emitted. Idle selection works.

Two independent TUI checks caused this:

- `App::invalidate_panel` discarded every selection of an affected view on any publication.
- `App::highlight_panel` compared the entire rendered text snapshot, so an unrelated row or spinner frame
  also discarded the selection. The spinner clock itself only advances its frame; key cancellation is
  confined to key input, not live events.

## Fix and verification

Selections validate only their touched rendered rows, including their horizontal cell positions and wrapping
joins. Captured lines retain their panel row identity and visual-line offset, so another row growing above
selected text can move its highlight without cancelling the gesture or changing what release copies.
A scrollbar taking blank trailing space does not count as changed text. Spinner cells retain their captured
glyph for selection/copy purposes. Unselected rows refresh so an extending drag selects current text.
Following is held while a text selection exists, including the initial press, so new tail rows cannot move it.
A changed selected row ends the selection with `selection ended: the text changed`; the remaining release
is consumed without copying or activating a replacement row.

Affected selected panels are also validated on publication using the current content and last viewport:
mouse release can precede a deferred redraw, so checking only at paint time would allow stale copying.
The additional rendering is local to panels with text selections; it changes no workspace state.

Four `live_selection_*` regressions failed before the fix: live drag, word/line selection (including the
spinner row), explicit changed-row notice, and growing following tail. Those pass after the fix; a fifth
checks extending into newly published text and releasing before redraw, and a sixth checks an unrelated
row growing above the selected text. The TUI suite passes as well.
The same real-TUI PTY reproduction then emits exactly `alpha beta\ngamm` through OSC 52 and displays
the explicit notice when the selected row changes. This is a fake streaming fixture, not native-runtime
qualification or an install test. OpenTUI selection parity remains separate.
