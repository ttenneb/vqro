# Supplied thinking: bounded fragments and lazy detail (relay-101b)

Human-approved option 1: retain supplied text in existing items, then resolve it only when Thinking is explicitly opened. This is not recovery of unreported reasoning, a native read on expand, a capacity increase, or an unbounded transcript store.

## Implementation

- `src/provider_client/text_chunks.rs` is shared by all three normalizers. A typed content part carries a small preview and `text_ref`; private `_content_chunk` records hold the source with owner/part/epoch/generation/index and byte boundaries. Encoded values are at most 32 KiB. No new core operation, dependency or persistence layer was introduced.
- Whole-group admission counts backing values, owner, existing protected controls, per-adapter normal-data reserves, record/count limits and the larger old/new owner header during staging. Before eviction, all three adapters also preflight the budget after every eligible ordinary owner is reclaimed; impossible groups fall back before destroying unrelated conversation. Pi includes optional `_ui` mirrors and shares the exact protected-history predicate with its actual pruner. Owned retained references are verified/preserved, never reinterpreted as their small preview text. Backing puts precede the manifest; replacement/eviction/reset removes owned backing records. Failed admission produces a labelled prefix with exact retained/original counts. Metadata-only loss is not text loss.
- Pi chunks before its 60 KiB message fitter; its existing 512 KiB draft can hold thinking beyond the former 48 KiB display prefix. Streaming and authoritative message-end/history use the same projection. Tool/text priority, native indices and overflow diagnostics remain.
- Codex retains disclosed reasoning-summary text before fitting, including subsequent deltas. Duplicate text mirrors and opaque extra reasoning metadata do not crowd out that text. This does not obtain unreported reasoning. Native writer/admission/authentication paths are unchanged.
- Claude retains supplied live thinking and plaintext thinking in its already-qualified transcript projection instead of replacing the latter with a placeholder. Reader enablement, supported version, session qualification, byte caps and source labels remain unchanged. Opaque signatures are not display text.
- `extensions/agent_thinking.py` resolves only matching owner/scope/epoch/generation/index/count/offset/end/byte totals, independently of arrival order. Any missing or inconsistent value refuses complete copy; no stitched partial is labelled full.
- The agents extension keeps canonical fragments in the existing bounded item reducer, treating them as display data rather than native control inventory. It caps open/page metadata at 32 entries / 32 KiB charged and at most eight core-resolved invoking connections per detail, not an assembled text history. Full source is resolved on explicit open; pages remain at most 16 KiB. Collapse removes detail and copy when the last tracked connection explicitly collapses. The core callback emits identical `caller` and `author` (`src/server.rs:1670–1671`); the SDK exposes its `author` alias through `ext.caller()`, never from arguments. Current native TUI creates one connection/App/Window (`src/tui/mod.rs:549–556,773`), and OpenTUI creates one App and one Peer (`extensions/clients/opentui/src/main.ts:12`, `app.ts:249`). No general per-window identity or disconnect cleanup is promised: a missed collapse/reconnect may retain bounded interest until metadata LRU/epoch reset. Existing Thinking popup/menu supplies fallback without `lazy_children`.
- Full copy is offered only for a complete verified group; it no longer uses the old Thinking 16 KiB prefix. Missing/stale/capacity-loss notices stay inside Thinking. Existing core publication limits still apply. The TUI's generic copy path sends the supplied string (`src/tui/mod.rs`, `copy_text`); terminal clipboard acceptance remains unreported, not guaranteed.

## Verification

`tests/support/whole_thinking.rs` checks reconstructed source and backing ownership. Native tests cover the exact 97,280-byte fixture, metadata-heavy 17,000-byte source, UTF-8, delta/end/restore, replacement generations, whole-owner eviction/reset, staging reserve and truthful refusal above budget. Before the feature, native RED retained only 49,152/97,280 Pi bytes, an earlier five-byte Codex prefix, and no Claude 95 KiB thought.

`tests/test_thinking_chunks.py` and `tests/test_thinking_detail_command.py` cover exact/reordered reconstruction; foreign/missing/stale/bad-offset refusal; child scoping; lazy default; bounded pages; full 95 KiB copy; explicit open/page/collapse publications; two-connection close behavior using FakeCore's real caller envelope; stale action rejection; pane-menu to popup-collapse fallback; bounded missed-close metadata; ignored argument identities; and no native invocation. The display-window test ensures backing text does not consume the control-inventory half-budget or revoke invocation readiness.

`tests/pi_content_parts_render.py` exercises real native output through the SDK item reducer and transcript projection, checking one Activity tool, exact full source, closed lazy row, complete opened copy and bounded detail page. Existing regressions that expected the old 48 KiB loss now require exact retained content; genuine loss is separately tested with 600 KiB against unchanged capacity. No claim is made that a historical live screenshot's exact missing payload has been recovered.

## Pi pressure-path audit (review finding 5)

There are exactly three production `TextPlan::prepare` entry points: Pi `Agent::store`, Codex `Projection::put`, and
Claude `State::put`. Pi live/native-end observations and thinking deltas reach `store`; the ordinary text-only append
shortcut is disabled for thinking. Pi resume uses `main.rs`'s `history::load` then `Agent::historical_messages`, whose
standard assistant-message branch calls the same `store`. There is no fourth group-admission implementation.

The native-end RED fixture supplies 500 KiB thinking plus 48 KiB ordinary text below the unchanged 1 MiB native
record bound. The actual session-v3 file-tail RED uses 500+8 KiB, fitting the unchanged 512 KiB history source window
but exceeding journal capacity after fragment/owner overhead. Both formerly discarded five settled conversation
messages before ultimately falling back anyway. The corrected preflight uses only truly reclaimable owned groups,
optional UI mirrors and the existing open-message/tool/pending-receipt protections before any removal. A positive
440+48 KiB case verifies that reclaimable UI capacity is counted, so an otherwise admissible full group is not
needlessly reduced to a preview. This is source/history qualification, not a larger history window or a new read.

## Relay-104 integration

The retention-code rebase onto relay-104 keeps Claude's public `put` gap-evidence wrapper unchanged and places
thinking admission in `put_inner`. The wrapper and its typed notice call the non-recursive inner writer; owner
and backing cleanup in `evict_except` retains the existing epoch-local conversation-loss latch. Thinking preview
fallback succeeds without an eviction and therefore must not create a conversation gap. Reset still clears it.

The combined regression in `tests/claude_history.rs` restores five records, admits an intrinsically oversized
thought as a preview with every record unchanged and no typed gap, preserves an owned 95 KiB reference during
an incomplete update, then forces genuine retention loss and requires exactly one persistent typed gap. A reset
and complete restore clear the gap. The same test fails against preserved pre-rebase `19b9279f` at the genuine-gap
assertion, then passes on the integrated code. Pi's typed historical-gap change and Codex's native history-gap
runtime remain intact; neither introduced a separate thinking-admission path.

Exact commands, RED/GREEN logs and subsequent gate receipts are recorded in the task's private evidence directory; a source candidate or targeted PASS is not a complete quick/full gate or an install.
