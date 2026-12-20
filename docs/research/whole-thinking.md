# Supplied thinking: bounded fragments and lazy detail (relay-101b)

Human-approved option 1: retain supplied text in existing items, then resolve it only when Thinking is explicitly opened. This is not recovery of unreported reasoning, a native read on expand, a capacity increase, or an unbounded transcript store.

## Implementation

- `src/provider_client/text_chunks.rs` is shared by all three normalizers. A typed content part carries a small preview and `text_ref`; private `_content_chunk` records hold the source with owner/part/epoch/generation/index and byte boundaries. Encoded values are at most 32 KiB. No new core operation, dependency or persistence layer was introduced.
- Whole-group admission counts backing values, owner, existing protected controls, per-adapter normal-data reserves, record/count limits and the larger old/new owner header during staging. Backing puts precede the manifest; replacement/eviction/reset removes owned backing records. Failed admission produces a labelled prefix with exact retained/original counts. Metadata-only loss is not text loss.
- Pi chunks before its 60 KiB message fitter; its existing 512 KiB draft can hold thinking beyond the former 48 KiB display prefix. Streaming and authoritative message-end/history use the same projection. Tool/text priority, native indices and overflow diagnostics remain.
- Codex retains disclosed reasoning-summary text before fitting, including subsequent deltas. Duplicate text mirrors and opaque extra reasoning metadata do not crowd out that text. This does not obtain unreported reasoning. Native writer/admission/authentication paths are unchanged.
- Claude retains supplied live thinking and plaintext thinking in its already-qualified transcript projection instead of replacing the latter with a placeholder. Reader enablement, supported version, session qualification, byte caps and source labels remain unchanged. Opaque signatures are not display text.
- `extensions/agent_thinking.py` resolves only matching owner/scope/epoch/generation/index/count/offset/end/byte totals, independently of arrival order. Any missing or inconsistent value refuses complete copy; no stitched partial is labelled full.
- The agents extension keeps canonical fragments in the existing bounded item reducer, treating them as display data rather than native control inventory. It caps open/page metadata at 256 entries / 128 KiB charged and at most 16 viewer identities per detail, not an assembled text history. Full source is resolved on explicit open; pages remain at most 16 KiB. Collapse removes detail and copy when the last viewer closes. Existing Thinking popup/menu supplies fallback without `lazy_children`.
- Full copy is offered only for a complete verified group; it no longer uses the old Thinking 16 KiB prefix. Missing/stale/capacity-loss notices stay inside Thinking. Existing core publication limits still apply. The TUI's generic copy path sends the supplied string (`src/tui/mod.rs`, `copy_text`); terminal clipboard acceptance remains unreported, not guaranteed.

## Verification

`tests/support/whole_thinking.rs` checks reconstructed source and backing ownership. Native tests cover the exact 97,280-byte fixture, metadata-heavy 17,000-byte source, UTF-8, delta/end/restore, replacement generations, whole-owner eviction/reset, staging reserve and truthful refusal above budget. Before the feature, native RED retained only 49,152/97,280 Pi bytes, an earlier five-byte Codex prefix, and no Claude 95 KiB thought.

`tests/test_thinking_chunks.py` and `tests/test_thinking_detail_command.py` cover exact/reordered reconstruction; foreign/missing/stale/bad-offset refusal; child scoping; lazy default; bounded pages; full 95 KiB copy; explicit open/page/collapse publications; two-window close behavior; stale action rejection; popup fallback; and no native invocation. The display-window test ensures backing text does not consume the control-inventory half-budget or revoke invocation readiness.

`tests/pi_content_parts_render.py` exercises real native output through the SDK item reducer and transcript projection, checking one Activity tool, exact full source, closed lazy row, complete opened copy and bounded detail page. Existing regressions that expected the old 48 KiB loss now require exact retained content; genuine loss is separately tested with 600 KiB against unchanged capacity. No claim is made that a historical live screenshot's exact missing payload has been recovered.

Exact commands, RED/GREEN logs and subsequent gate receipts are recorded in the task's private evidence directory; a source candidate or targeted PASS is not a complete quick/full gate or an install.
