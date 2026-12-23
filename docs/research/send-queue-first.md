# Queue-first message submission

The message-box submission is not delivery. The agents extension now owns a bounded live submission ledger
(`extensions/agent_send_queue.py`), published into every panel/alias for the target resource. Enter clears the
opted-in composer before the command reply; no client-specific fake native queue is created. Other extensions'
composers retain the default held-draft behaviour.

`agents.compose` mints the delivery before publishing its queue row and invoking the bridge. The attributed
invoke stays synchronous: a detached extension thread would lose the live invocation proof. The bridge must
return after bounded local admission, not runtime work; delivery receipts/native operation results arrive later.
The adapters implement that boundary as `dispatched` plus an explicit `recorded` receipt, not native acceptance.
Pi retains its existing start/session preflight ticket and callback after enqueue. Codex admits one request to
the existing byte-bounded RPC control writer and retains its response ticket; an adapter-owned pre-write check
preserves captured session/capability/auth/quota/model fences at the real write boundary. Claude uses the shared
native JSONL writer's notification admission ticket, retaining its effect guard until the actual flush. Writer
expiry before starting is rejected; a started uncertain write remains unknown. Runtime ACKs and control results
are separate observations. Neither blocked pipes nor slow native prompt hooks hold the compose reply.

The ledger is not the native queue, coordination inbox, persistent outbox or a delivery scheduler. It never
executes recovered entries. Native receipt IDs match its delivery IDs; explicit slash commands instead match
the bridge's operation/control-result IDs. Capabilities/inventory/session fences remain in force. An exactly
linked final native user message also establishes insertion; matching text, queue disappearance and run starts
do not. An unknown outcome can therefore become Delivered without another input write. Status is shown on
that same stable queue row, not a stale composer footer or bar.

Stages distinguish local Queued/sending, Sending/unconfirmed, Accepted/placement unconfirmed, native waiting,
Delivered, command handling, context supply, explicit failure and Outcome unknown—not resent. Unknown future
receipt stages remain unknown. There are at most 32 records and 256 KiB of ledger JSON globally; settled
entries may be pruned to admit new input, unresolved records may not. Native transcript bodies are not
repeated in the queue after exact delivery-linked insertion. Only the newest two unresolved entries remain pinned, with an ordinary command linking to the rest; settled
entries are unpinned in the conversation flow. Renderers reserve the input's minimum box and controls even
when earlier pinned content is clipped. Base chip fallbacks expose queue controls in text/OpenTUI too.
Core teardown removes live publications, so a new extension activation starts a fresh ledger and plainly says
"earlier sends before the restart are not shown". It never reconstructs or executes old input. No durable
recovery or replay is promised. Mutable record growth and pruning metadata are included in the byte budget.

Retry explicitly creates a fresh delivery of the retained text under current fences. Retrying unknown input
first warns that it may run twice and requires a separate confirmation click. Busy Auto now selects declared
native settle/follow-up without a popup (relay-137, human decision). Without that declaration it keeps one unsent
entry with inline declared-mode choices and no popup; a choice consumes it once, cancellation sends nothing.
Retry keeps the same visible row while retiring its prior retained delivery lookup; the native delivery id is
always fresh. Edit opens a dedicated prefilled popup composer, leaving the main draft untouched. The text
starts focused with the cursor at its end; Cancel sends nothing. Save is only for locally held Waiting-for-mode
entries and sends nothing. Send again is only for failed/unconfirmed entries; it replaces that row under the
original principal/resource/session fences and warns that an earlier attempt may still arrive. Already handed-off
entries offer no Edit; a state/delivery race refuses while leaving the edited draft in the popup. A stale edit/retry id never creates another send. No new client
API or shared next-submit state is used. Each pending/unconfirmed client submission has its own bounded recovery
identity (16 copies / 256 KiB per composer). Replies settle only their own identities, in either order; full
recovery buffers refuse new submission without clearing its draft. Recover/forget are explicit local actions,
not queue retries or cancellation. Removing a declared input retires its drafts/recoveries before same-id reuse.
Stale Retry/Edit/mode-choice/cancellation actions refuse without rewriting earlier delivery evidence, including
unknown/admitted/queued sends whose target binding or session changed. Popup Edit resolves its actual visible
state; Edit from history transfers keyboard focus to the source pane only after successful restoration.
The wrapper reserves its own truncation warning and exact JSON separators before trimming; restart/history
scope disclosures and the composer survive boundary overflow without raising any publication limit.

Evidence: `tests/test_agent_send_queue.py` exercises publication before native invocation using event barriers,
unknown then late insertion, exact native-item correlation, explicit Retry/Edit, mode-choice single consumption,
capacity and restart/session fences. Native/RPC writer tests hold actual writer admission and native ACKs using
explicit events/peers; expiry uses a paused clock. Adapter tests observe later receipt/fact events before checking
native state, rather than treating the provider reply as a delivery barrier. Rust composer/key-path tests, OpenTUI conformance and text-client tests
exercise immediate clearing and newer-draft protection. Re-review regressions hold Pi's real native writer,
expire an explicit prompt command with a paused clock, and assert rejection plus zero prompt writes. A held
new_session ACK followed by failed readback must still settle the original operation as unknown, not prove
a session change or claim the command never acted (`src/bin/vqro-bridge-pi/command_admission_tests.rs`).
No real runtime, credentials or live session is needed.
