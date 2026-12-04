# Pi RPC delta envelopes and the stray “User · writing…” row

Relay48 (2026-12-04), baseline358cafec. The human observed the row in a newly launched Pi pane before a
`vqro_setup_finish` tool invocation. Read-only item metadata for r157/m15 showed `role:null`, `final:false`,
no origin—not a user message or an identified testing note. No real message body was inspected or retained.

## Cause

Both installed Pi0.87/1.5.2 `dist/modes/json-event.js` copies had SHA256
`5f3756470739fa4a1595feeaf1ce2dfd29e36a2cffd9e642f914fc23f540d606`.
`toJsonEvent` deliberately emits `message_update` without `message` or `partial`: only `usage` and the typed
`assistantMessageEvent` delta remain. `toolcall_start` supplies its native `id`/`toolName` explicitly.

The bridge treated this normal envelope as a legacy full-message snapshot. Missing `message.role` and timestamp
created a separate `(null,null)` message entity; the real assistant end could not finalize it. The transcript's
unknown-sender fallback named it “User” and its unfinished flag added “writing…”. The earlier renderer exclusion
only hid explicit originless `role:user` echoes; this was not one. The testing note hypothesis is not needed to
reproduce the defect.

## Cause-level correction

`src/bin/vqro-bridge-pi/state.rs` now applies delta-only updates to the current open assistant in the existing
ItemJournal, with no second retained message document. An explicit current assistant ID comes only from native
`message_start`, is revoked on its end/epoch change, and never falls back to older retained open rows or unmatched
legacy full updates. Exact start ID routing also avoids the legacy missing-timestamp matching heuristic; a changed
native identity is unknown rather than guessed. Text/thinking deltas and ends preserve streamed text;
native usage changes get a full put rather than being lost in a text-only append. Tool start/end preserve identity;
partial JSON argument fragments are not invented as argument objects (unknown until the native toolcall end).
Tool execution records retain their independent native arguments/results.

An update with no current retained open assistant, an unsupported delta or an invalid content index is ignored,
never promoted into a new message. A saturating bridge-lifetime `data.agent.diagnostics.ignored_message_updates`
counter reports these refusals; item coverage becomes incomplete rather than pretending a missing start was seen.
The optional diagnostic is absent when zero. Legacy full-message updates and native end identity remain unchanged.

No renderer special case, testing-note change, native request/model-input change, I/O/process change, inferred
origin or replay is involved. Existing old bridge processes are not retroactively repaired by a source change;
installation/relaunch is separately owned by the coordinator.

## Evidence

`tests/fixtures/pi/relay48-delta-envelopes.json` was generated model-free through the real installed
`toJsonEvent` serializer from synthetic assistant text/toolcall/start/end and setup-tool execution records.
`tests/pi_state.rs` reproduces the old second/null-role entity (RED), then checks the corrected real sequence,
update-before-start/after-end counting, thinking/text/usage and legacy full snapshots. Runtime review additionally
found two synthetic identity ambiguities in the first draft: an unmatched full update could steal a delta, and an
ended latest start could fall back to an older open row. Those reviewer RED controls were reproduced before the
explicit current-start correction. All55 Pi state tests then passed, including missing-time and interleaving guards.
The first draft/HOLD and expected failures remain preserved separately; they are not relabeled as final PASS.
The six Rust-produced intermediate snapshots also passed the unchanged Python transcript renderer, with no User
label and synthetic assistant text visible while streaming. This is bridge/transcript evidence, not native-model
qualification or a live-install claim.

Private detailed report/RED/GREEN/clock evidence: `program/impl/root-cause-relay48-user-writing.md` and
`scratch/relay48-user-writing/` in the independent-review program. Root cause was reported before the fix.
Native Pi qualification remains paused; no credentials, model calls or real pane inputs were used.
