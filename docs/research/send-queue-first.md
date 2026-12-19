# Queue-first message submission

The message-box submission is not delivery. The agents extension now owns a bounded live submission ledger
(`extensions/agent_send_queue.py`), published into every panel/alias for the target resource. Enter clears the
opted-in composer before the command reply; no client-specific fake native queue is created. Other extensions'
composers retain the default held-draft behaviour.

`agents.compose` mints the delivery before publishing its queue row and invoking the bridge. The attributed
invoke stays synchronous: a detached extension thread would lose the live invocation proof. The bridge must
return after bounded local admission, not runtime work; delivery receipts/native operation results arrive later.
The separate adapter change documents and implements that boundary.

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
repeated in the queue after exact delivery-linked insertion. The ledger lives in ordinary live publications;
when retained after an extension restart, unresolved records recover as unknown with no dispatch. Core
restart/history loss has no durable recovery or replay promise.

Retry explicitly creates a fresh delivery of the retained text under current fences. Retrying unknown input
first warns that it may run twice and requires a separate confirmation click. Busy auto keeps one unsent
entry with explicit declared-mode choices; a choice consumes that entry once, cancellation sends nothing.
Edit uses the generic client.composer reply hint to put text in an empty input only. A newer draft is never
overwritten. Text, TUI and OpenTUI implement the same editing mechanism.

Evidence: `tests/test_agent_send_queue.py` exercises publication before native invocation using event barriers,
unknown then late insertion, exact native-item correlation, explicit Retry/Edit, mode-choice single consumption,
capacity and restart/session fences. Rust composer/key-path tests, OpenTUI conformance and text-client tests
exercise immediate clearing and newer-draft protection. No real runtime, credentials or live session is needed.
