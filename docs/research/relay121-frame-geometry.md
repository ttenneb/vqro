# Relay-121: frame geometry and regression expectations

The outermost Rust Stack uses the ordinary pane `Block` and `pal.border`, painted after normal focus reconciliation. Its title is in the top border; right-clicking that border opens the same Stack header menu, including Agent view. There was no separate inline Agent view button in the old Rust heading. Nested Stacks retain a plain heading and no second frame. No opaque base/background colour is added.

## Body rows and density

The pane costs two columns and **one row net**: its top border replaces the old heading, and its bottom border consumes one Stack viewport row. Fixed `{cells:N}` requests and `min_rows` remain byte-identical; the frame consumes Stack space, not those body requests. Insufficient space outer-scrolls instead of shrinking fixed bodies. A fixed 18-row body therefore remains full-density; the 14/28-row declarations stay 14/28.

Weighted bodies still divide the remaining list viewport. At an 80×22 terminal (one application status row), that leaves 19 list rows and 17 weighted body rows after title/handle chrome, versus 18 before the new frame. Such a flexible allocation may compact under the unchanged `<18` threshold. It was an allocated height, not a saved `{cells:18}` request. The new boundary regression checks fixed 18 versus weighted 17 in that same box, retained metadata and local typing; no threshold or required-surface guard is changed.

## The eleven original-library failures: exact expectation reconciliation

These are the failures observed after the first frame implementation, not a claim that the rerun has passed. Final receipts must verify every amended assertion.

| Original test | Old → new expectation | Preserved meaning / reason |
|---|---|---|
| `stack_review_tests::a_late_attach_at_an_old_size_dispatches_current_resize_and_waits_for_paint` | Attach columns 39→37 at outer40; resize41→39 at outer42 | Two pane columns plus the existing overflow rail. Current resize receipt **and** a fresh paint still gate input; no old-size dispatch/replay. |
| `stack_review_tests::a_narrow_long_name_preserves_the_fixed_dot_and_textual_status` | Outer18→20, with an explicit assertion that the child title remains18 cells | Same narrow assigned title budget, complete status and fixed dot; add only pane chrome to the fixture, not status-budget relaxation. |
| `stack_regressions::terminal_window_resize_is_deduplicated_and_collapse_never_sends_zero_size` | Current resized columns41→39 | Same two-column inset; one deduplicated dispatch, body rows4, no zero-size collapse resize and retained terminal are unchanged. |
| `stack_regressions::virtual_extent_and_local_expansion_do_not_allocate_or_paint_hidden_children` | `extent-42`→`extent-41` | At terminal44, status1 plus frame2 leave41 list rows, instead of heading1 leaving42. Same huge logical extent, one painted child, bounded state and independent windows. |
| `stack_tests::stack_full_viewport_heading_vectors_match_c_fixture` | Outer width `columns`→`columns+2`; terminal height `viewport_rows+1`→`viewport_rows+2` | Common legacy vectors describe unframed allocation. Add side/bottom pane chrome while asserting exactly the same list rows/columns, first-title position, body allocation, rail and max-scroll vectors. No fixture or allocator change. |
| `stack_tests::stack_real_children_plain_titles_and_adjacent_handle` | Handle corners x0/39→x1/38; sampled blank/body/title cells shift by1 | Same y positions, plain child title and immediately adjacent handle; the old x0 now belongs to the pane border. |
| `stack_tests::stack_status_uses_one_dot_and_plain_text` | Dot/name/status sample x3/5/13→x4/6/14 | Exactly one semantic dot, plain title and dim status remain checked against the palette; do not sample the new leading inset. |
| `stack_tests::stack_whole_handle_row_hover_and_cancel_have_no_effects` | Handle x0..39→x1..38, with both corners and middle sampled | Same centred hint, all-handle capture, drag4→7 preview, unchanged sibling4, Escape cancellation, exact saved layout and zero effects. A separate negative test checks that pane borders do not start child resize. |
| `stack_tests::stack_status_composer_typing_keeps_optional_pinned_siblings` | Outer widths80/40/24→82/42/26, asserting assigned body widths80/40/24 | Original positive **body-width** coverage and typing/no-send checks remain. A new negative outer24/body22 case retains the same required select control and verifies key/Enter/paste refusal with draft retention. No required control is omitted or minimum relaxed. |
| `tiny_notice_tests::tiny_refused_key_enter_and_paste_paint_the_same_warn_headline_at_50_columns` | Warning colour sample x0→the actual headline `P` at x1 | x0 is now the pane border. Full warning text, warn palette, safe-mode footer, all three refusal paths, retained draft and no submission remain required. |
| `tiny_notice_tests::tiny_zoom_recovery_hit_targets_the_clicked_unfocused_pane` | Right pane width W→W+2 for the same body W; add body widths1/2 to original3/4/5/6/24 | Exact visible label/control colour/hit, clicked occurrence rather than focused sibling, retained draft and zero submission remain checked at the original narrow body widths plus the newly exposed edge cases. |

## Other checks

- Ordinary-pane corner/style equivalence, no extra heading row, fixed14/28 body/input geometry, nested line-free rendering and clipped hits are the original frame RED regressions.
- Additional coverage checks focused/unfocused/title-focus palette and terminal-default background, fixed18/weighted17 density, narrow required-control refusal and side-border non-resize behavior.
- Frame rendering alone is not an agent placement path; it does not claim real-Pi evidence. The paired relay-128 placement change separately requires configured real Pi1.5.2 evidence.
