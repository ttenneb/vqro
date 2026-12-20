# Rust Stack client — implementation review

The Rust client uses the shared `ui_model::stack` allocator, status facts and clipped-input decision. `src/tui/stack.rs` owns window-local occurrence identity, expansion, anchors, temporary zoom and input visibility; it does not own execution or publication.

## Mechanism

- Children remain ordinary terminal/panel/subtree renderers. A visible-only buffer paints a logical viewport through `tui::clip_buffer`; no buffer is allocated for the outer virtual extent. Terminal engines visit only intersecting cells.
- Pinned two-row headings, one plain child title, fixed semantic-colour dot, adjacent whole-row corner handles, expanded-child gaps and overflow-only rail follow `tests/fixtures/client/stack.json`.
- Every control, including nested ordinary tabs and contributions, intersects the ancestor list clip. Body wheel remains child-owned; title/handle/rail and explicit modified wheel navigate the outer list.
- Resize preview is local. Escape cancels; release performs one version-fenced transaction or one declared resize command, never a write fallback. Outer scrolling does not change logical terminal dimensions.
- Input state uses layout/container/entry/leaf/view identity, not the visible ordinal or resource. Collapse hides declarations. Declaration removal retires owned input copy-only; restoring a declaration creates a fresh local input incarnation, not an automatic transfer.
- Profiles and compact fitting use the shared adaptive selector, including toolbar rows. Composer lifetime reconciles the original declaration, not the effective projection. Paint caches have count/byte limits and are disposable independently of drafts and uncertain outcomes.
- Submit checks the actual composer ID and detail owner. Terminal keys, paste and mouse check complete target context; rejected input is never retained for replay. Capture prevents controlled hiding; unavoidable resize/layout changes end capture locally without synthesizing a program release.
- Public leaf navigation uses the complete qualified occurrence selector. Structural title menus carry `occurrence:null`; multi-leaf Zoom uses a picker, never a first descendant. Reveal expands the enclosing chain outermost first; replies apply Reveal before Focus.

## Composer target identity

The publisher changes the composer row ID when its native target session/incarnation changes. Routine argument/fence revisions of the same target do not retire a draft. The generic client retains removed nonempty/uncertain inputs copy-only under their old owner/row/send identity; the recovery menu can copy their text. A new row starts from its own declaration. A retired reply may settle only its old input and cannot apply navigation/popup hints to a replacement.

## Evidence and limits

`src/tui/stack_tests.rs` exercises real Ratatui rendering, clipping, handle hover/cancel/CAS/delegation, repeated-view draft isolation, occurrence-local profiles, small input fallback and oversized-terminal refusal. The original active-tab-only renderer failed the initial Stack regressions. A second RED regression demonstrated that ordinary composer declaration removal discarded an owned draft/pending outcome.

This is a review pin, not joined acceptance or installation approval. Final quick-gate and independent input/state review results must accompany the offered pin. Two-window, streaming/stress, restore/Undo/safe-mode and real-renderer capture acceptance belong to the joined collections qualification. No live core, sessions, installation, push or provider execution was used by this slice.
