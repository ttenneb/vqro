# Rust Stack client — implementation review

The Rust client uses the shared `ui_model::stack` allocator, status facts and clipped-input decision. `src/tui/stack.rs` owns window-local occurrence identity, expansion, anchors, temporary zoom and input visibility; it does not own execution or publication.

## Mechanism

- Children remain ordinary terminal/panel/subtree renderers. A visible-only buffer paints a logical viewport through `tui::clip_buffer`; no buffer is allocated for the outer virtual extent. Terminal engines visit only intersecting cells.
- One pinned heading row (C `heading_rows:1`), with the first child title directly after it, fixed semantic-colour dots, adjacent whole-row corner handles, expanded-child gaps and overflow-only rails follow `tests/fixtures/client/stack.json`.
- Every control, including nested ordinary tabs and contributions, intersects the ancestor list clip. Body wheel remains child-owned; title/handle/rail and explicit modified wheel navigate the outer list.
- Resize preview is local. Escape cancels; release performs one version-fenced transaction or one declared resize command, never a write fallback. Outer scrolling does not change logical terminal dimensions.
- Input state uses layout/container/entry/leaf/view identity, not the visible ordinal or resource. Collapse hides declarations. Declaration removal retires owned input copy-only; restoring a declaration creates a fresh local input incarnation, not an automatic transfer.
- Profiles and compact fitting use the shared adaptive selector, including toolbar rows. Composer lifetime reconciles the original declaration, not the effective projection. Paint caches have count/byte limits and are disposable independently of drafts and uncertain outcomes. Body paint and copy joins share the existing process-wide 32 MiB cache with two widths per row; a `view.content` update in one child performs zero production wrap calls for its unchanged sibling (plain text and message probes).
- Submit checks the actual composer ID and detail owner. Terminal keys, paste and mouse check complete target context; rejected input is never retained for replay. Capture prevents controlled hiding; unavoidable resize/layout changes end capture locally without synthesizing a program release.
- Public leaf navigation uses the complete qualified occurrence selector. Structural title menus carry `occurrence:null`; multi-leaf Zoom uses a picker, never a first descendant. Reveal expands the enclosing chain outermost first; replies apply Reveal before Focus.

## Composer target identity

The publisher changes the composer row ID when its native target session/incarnation changes. Routine argument/fence revisions of the same target do not retire a draft. The generic client retains removed nonempty/uncertain inputs copy-only under their old owner/row/send identity; the recovery menu can copy their text. A new row starts from its own declaration. A retired reply may settle only its old input and cannot apply navigation/popup hints to a replacement.

## Review corrections

Queued terminal input captures a per-occurrence monotonic presentation generation. Every chunk and overload retry checks that generation and the original stream identity. Controlled scroll/collapse/resize, source-context replacement and stream retirement invalidate it before repaint, drop queued keys/remainder and join worker cancellation. An already-dispatched chunk may have an unknown outcome; it is never resent or transferred to a reattached stream.

Terminal assignment qualification uses the existing resize request's explicit `outcome:"dispatched"` result plus local paint at that size; it is not a new native-size/program acknowledgement. Results are fenced to connection, stream, requested size and monotonic request generation, including same-size ABA assignments. Enqueuing a notification or merely painting cannot qualify it. Pending/unknown/refused dispatch or a later reported `stream.error` pauses input, including paste and program mouse. A later paint alone does not repair a refusal or retry it. An attach reply carries its requested size: if the local assignment changed while awaiting it, the client dispatches the current resize and waits for its paint instead of qualifying the old request.

Toolbar render, lifetime and safety identities use the same authored/declaration-derived IDs, including after omission or reorder. Only a directly referenced leaf gives a child title a leaf occurrence; one-descendant subtrees remain structural and Zoom uses an explicit picker. Tail fitting spends a named group's wrapped-line budget independently of unrelated rows without changing publication data or raw scroll access. Titles reserve readable status before fitting the name, and remove at most one legacy publisher dot. Terminal status facts come from the persisted binding, not a live notice's ignored resource override.

Every overlay open, replacement, take and close uses the same presentation/capture fence, including public palette commands and restored popups; closing one cannot revive its old paste/retry admission or make already-stale geometry current. Ordinary controlled overlay requests refuse active child capture without changing ownership; only prefix/safe-mode recovery or an explicitly unavoidable change cancels it locally. Paint-context revisions track protected declarations, target labels and warnings (including message bodies, the renderer's `look:"card"` selector, frames and geometry), not unrelated streamed transcript text or opaque argument/fence churn. Necessary message surfaces use the same full body height as their renderer, so a clipped replacement does not become complete merely because its one-line heading fits. Same-ID input retains its draft and uses current publisher arguments. Disposable model caches count bytes once on insert; input ownership is outside those budgets.

## Relay-102 ordinary-pane admission regression

Occurrence identity records cover ordinary tabs/splits as well as Stacks. Membership in that map is not evidence of a Stack ancestor: only a nonempty `Occurrence.stacks` chain enables ancestor-clipping/context admission. Ordinary panes retain exact-composer submission validation and real tiny-input key/paste/send refusal, without demanding every historical coverage notice be simultaneously painted. Within a Stack, non-pinned, non-composer rows scrolled above the first logically rendered history row are not current input context; pinned, partial, missing and ancestor-clipped context remains required. Regression tests cover ordinary compact/full-width inputs, the same history in a Stack, and a truly tiny ordinary input.

## Evidence and limits

`src/tui/stack_tests.rs` exercises real Ratatui rendering, clipping, handle hover/cancel/CAS/delegation, repeated-view draft isolation, occurrence-local profiles, small input fallback and oversized-terminal refusal. The original active-tab-only renderer failed the initial Stack regressions. A second RED regression demonstrated that ordinary composer declaration removal discarded an owned draft/pending outcome.

This is a review pin, not joined acceptance or installation approval. Final quick-gate and independent input/state review results must accompany the offered pin. Two-window, streaming/stress, restore/Undo/safe-mode and real-renderer capture acceptance belong to the joined collections qualification. No live core, sessions, installation, push or provider execution was used by this slice.
