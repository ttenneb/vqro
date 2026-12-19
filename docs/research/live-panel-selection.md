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

## Follow-up: sidebar toolbar prompt regression

The standalone `e2e_tui_sidebar_tree.py` passed 11/11 at `bc248f2d` (the parent of the selection change),
then failed its search step at `778fd98e` and at `8e022309`. The selection change caused this regression;
the offscreen publication/cache path was not the cause.

A toolbar chip's text press can be drawn before mouse release. The viewport hold set `State.manual_scroll`
to true in the persisted panel state. Release correctly selected the clicked chip and sent synthetic Enter,
but `App::panel_key_inner` interpreted that flag as wheel scrolling and consumed Enter to reveal the selection
instead of activating the chip. No search prompt opened from the click. The test's subsequent typing reached
the panel, then its Enter opened an empty prompt: the final screen misleadingly looked like a prompt that
had ignored text or a results publication.

The hold is now a render-only projection: `App::render_panel` saves the real list/detail scroll flags,
applies the hold for rendering, then restores those flags before persisting the rendered geometry/drafts.
Normal pane, popup and publication-time validation all use that path. Selection survival stays intact, and
the genuine wheel-scroll reveal-before-activation guard remains unchanged.

A new unit regression failed before the correction. It presses the toolbar search chip, draws while the
press is held, releases, checks that the prompt opened immediately, types `loose`, and submits it. It covers
normal panels and popups and checks that rendering the hold does not persist a wheel-scroll flag. The standalone
sidebar end-to-end test then passes 11/11, including opening the real search-results popup, and all TUI tests
(including the live selection regressions) pass.
