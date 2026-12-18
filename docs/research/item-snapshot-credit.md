# Item snapshot credit/queue accounting (2026-12-18)

## Root cause

The provider wire advertised a 256 KiB decoded-byte window and placed its frames in a 256 KiB queue.
Queue admission charged `max(payload_bytes, 64)` per frame, while credit charged only payload bytes.
A legal full window containing a short tail therefore could overflow the queue and close `slow_consumer`.

An instrumented private-core replay of the previously failing current/medium Pi fixture (four model-free
bridges, no real sessions) captured the exact ingress rejection:

```
stream=1 offset=262144 outstanding=262144 decoded=59633
charged_before=202555 window=262144 error=queue Full
```

202555 + 59633 = 262188: exactly **44 excess bytes**, from a **20-byte tail charged as 64**.
This is not a socket-buffer hypothesis, retention gap, viewer-count rejection or timeout. The core declares
this closure in `provider_wire::WireProvider::stream_message` after queue admission fails.

`ItemCursor::next` emits whole-line snapshot pieces, potentially larger than its requested 64 KiB; the SDK
splits each piece by available credit and 64 KiB. An individual piece can end with a short transport frame.
The defect is packetization-sensitive, not a whole-snapshot-size threshold. One viewer suffices; multiple
viewers add scheduling pressure but are not necessary. Reducing credit to 128 KiB leaves accounting slack
for ordinary fragments, but does not establish the receiver invariant for arbitrary fragmentation.

Independent bounds remain independent:

- `retain_bytes` bounds journal deltas, not snapshot transport.
- `snapshot_buffer_bytes` bounds pinned post-cut journal records, not the ingress queue.
- `max_viewers` limits per-agent snapshot cursors.
- The viewer connection has a separate 1 MiB **encoded** stream writer budget. That can still close an actually
  backlogged viewer; four decoded windows do not all fit it after base64/envelopes. It did not declare the traced
  failure above. No end-to-end viewer acknowledgement is claimed.

History: `git log -S '256 * 1024'` identifies c5484cec, which introduced bounded adapter streams and downstream
handoff credit. e9349179 made the wire window equal that queue budget; 558589a6 introduced the Rust SDK with
the same 262144 cap. These commits establish a chosen memory bound, not a derivation from socket sizes or four
viewers.

## Fix and compatibility

`core-protocol.md` and provider-v0 §9.5 specify a negotiated credit minimum. New Rust/Python senders advertise
64, and the core counts each nonempty frame in the same units as its queue. Offsets still count decoded bytes.
The forwarding task releases the ingress lease before returning its charge as credit. Python native-consumption
callbacks translate charge units back to decoded bytes, including partial credit grants.

Old bridges keep running across core restarts. Missing negotiation selects decoded-byte accounting and an
exact-payload ingress queue, with the existing independent queued-frame bound (4096) preserved. Pathological
legacy tiny-frame traffic can still hit that metadata bound and close explicitly; there is no 64-times queue
allocation. New SDKs also retain legacy semantics when connecting to old cores. No timers, retries, raised
windows, retention limits, viewer caps or timeouts are introduced.

### Review follow-up: uncredited errors

Source review found another inherited way to violate the new receiver invariant: asynchronous `stream.error`
records spent no data credit but occupied that same ingress queue. One pending ordinary rejection plus a full
legal window could therefore close `slow_consumer` even after correcting short-tail data accounting. Errors are
**repeatable and nonterminal**, not a one-shot substitute for stream closure.

Errors now have a separate queue with **one shared 1 MiB budget per provider connection**, equal to the existing
maximum provider wire record. Its charge is `max(encoded_error_bytes,64)`, so all that connection's live/draining
streams together retain at most **1 MiB / 16384 error items**, including items being handled. One stream may consume
the entire allowance; increasing stream count does not multiply it. Exhausting error headroom remains an honest
`slow_consumer` closure of the affected stream. Dropping one stream's reader releases its permits without closing
the shared budget for other streams. The existing terminal gap/closed one-shot slot and shared 4 MiB terminal
budget remain separate, so a legal data window, one maximum error, and a terminal marker cannot steal each other's
capacity when their respective budgets are otherwise free.

These are encoded/payload and item bounds, not allocator-exact RSS; queue structures also have bounded per-stream
implementation overhead. Existing input/data queues remain 256 KiB each
per stream. For N retained live/draining stream buffers, admitted stream charges on a provider connection are at
most `N × 512 KiB + 1 MiB errors + 4 MiB terminal markers`, excluding independent RPC budgets, JSON allocations and
framing copies. The live limits (512 terminal / 8192 item streams) do not count already-closing forwarders, so that
formula deliberately uses retained buffers rather than claiming a global RSS cap. Across P provider connections,
the **new error allowance** is at most P MiB / P × 16384 error items, where P includes every retained connection
generation, including retiring ones. The 1024 limit bounds current registry names only, not old connection budgets
whose receivers are still draining. Retirement closes admission, but charged permits release only as route
forwarders consume/drop queued and in-hand errors. There is no synchronous reclamation or churn-independent
1024-budget/global RSS claim.

A second review found a close-boundary race: biased selection can poll an empty error channel, then select data
EOF after an error and terminal marker arrive on another worker. The forwarder now freezes error admission and
drains it on **every** termination before enqueueing the end. A deterministic per-receiver poll hook injects the
error and end after the production forwarder's control poll and before its data poll; with the previous EOF path,
the first viewer notification is wrongly `stream.closed` rather than the admitted rejection. The regression covers
normal wire close, gap, and a native `StreamOutput::Closed`, without sleeps or retry loops. Errors remain
asynchronous rather than position barriers relative to data; SDK callbacks observe received wire order.

The same non-atomic select pattern existed in the downstream RPC writer: it could select an end from data after
polling control empty, despite the error having been admitted before that end. The Python SDK then removes its
registered sink on end and never delivers the later error. Two deterministic regressions reproduce **only closed**
and **only gap** at the Python sink through the private provider handler, production forwarder and actual RPC wire.
The writer now reuses its existing empty control-FIFO barrier as the end's prerequisite. Both admissions are
nonblocking; only the writer drains that finite FIFO prefix before writing the end. Later controls cannot extend
it, the forwarder never waits for a flush, and barrier admission failure explicitly disconnects. No priority-poll,
sleep or retry assumption is used, and existing control/data byte caps and cancellable socket I/O remain intact.

## Regression evidence

- `provider_wire::qa2_tests::credited_snapshot_fragments_fit_each_viewers_window`: private in-memory core,
  four simultaneously full viewer queues, valid approximately 480 KiB journal snapshot, and deterministic
  1-byte tails. The original floor-charged legacy queue fails at its first full 256 KiB window. Both negotiated
  and legacy accounting complete all four snapshots with matching digests and zero viewer errors after the fix.
- `queue::tests::payload_credit_counts_exact_bytes_but_keeps_the_frame_bound`: payload accounting does not
  remove metadata admission or release byte permits at dequeue.
- Core `legacy_full_credit_window_and_uncredited_error_have_independent_capacity` and the equivalent floor-mode
  test: paused consumer, ordinary rejection before/after a full legal window, repeated near-maximum error, and
  independent terminal marker. Restoring the shared data/error queue reproduces `slow_consumer` in both modes.
- Core `repeated_errors_share_one_connection_budget_and_exhaustion_is_slow_consumer`: shared aggregate headroom,
  repeated nonterminal errors, honest overflow, unaffected other streams, and permit reclamation.
- Queue `shared_headroom_is_aggregate_and_one_reader_close_does_not_poison_others`: shared admission and an
  explicitly polled-Pending sender waking when its own reader closes, without poisoning other streams' budget.
- Core `python_sink_sees_error_before_closed_at_writer_poll_boundary` and the equivalent gap test: exact downstream
  control-Pending/data-end interleaving, private provider handler through production forwarding and RPC bytes to the
  real Python SDK registered sink. The client must observe the rejection before its end, not merely a core enqueue.
- RPC `normal_end_with_full_control_budget_disconnects_without_a_flush_wait`: an unread client and saturated control
  admission cannot make the forwarder wait or create an unbounded end-marker reservation.
- Server `admitted_error_between_control_poll_and_data_end_precedes_every_normal_end`: the production forwarder's
  exact control-poll/data-end boundary, with normal close, gap and native close; no arrival-order sleeps.
- Core `disconnect_keeps_dequeued_error_charged_until_the_holder_drops_it`: closing a retired connection's
  semaphore does not falsely reclaim an error still held by a forwarder.
- Rust SDK `short_frames_use_negotiated_credit_but_offsets_still_count_payload`: two 1-byte frames exhaust a
  128-unit window; 32 returned units cannot send another, 64 can; offsets remain 0, 1, 2.
- Python SDK `test_floor_credit_paces_short_frames_and_backend_callbacks_stay_decoded`: equivalent floor pacing,
  partial credit, and native-consumption callbacks without counting padding as native bytes.
- Private original current/medium fixture replay: four snapshots complete with **327 entities each, zero viewer
  errors**, using both the pre-fix bridge and the newly built bridge against the fixed core. Binaries were copied
  to private evidence storage while holding the shared-target lock, so another stream's build cannot replace the
  measured executable.
