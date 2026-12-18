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

## Regression evidence

- `provider_wire::qa2_tests::credited_snapshot_fragments_fit_each_viewers_window`: private in-memory core,
  four simultaneously full viewer queues, valid approximately 480 KiB journal snapshot, and deterministic
  1-byte tails. The original floor-charged legacy queue fails at its first full 256 KiB window. Both negotiated
  and legacy accounting complete all four snapshots with matching digests and zero viewer errors after the fix.
- `queue::tests::payload_credit_counts_exact_bytes_but_keeps_the_frame_bound`: payload accounting does not
  remove metadata admission or release byte permits at dequeue.
- Rust SDK `short_frames_use_negotiated_credit_but_offsets_still_count_payload`: two 1-byte frames exhaust a
  128-unit window; 32 returned units cannot send another, 64 can; offsets remain 0, 1, 2.
- Python SDK `test_floor_credit_paces_short_frames_and_backend_callbacks_stay_decoded`: equivalent floor pacing,
  partial credit, and native-consumption callbacks without counting padding as native bytes.
- Private original current/medium fixture replay: four snapshots complete with **327 entities each, zero viewer
  errors**, using both the pre-fix bridge and the newly built bridge against the fixed core. Binaries were copied
  to private evidence storage while holding the shared-target lock, so another stream's build cannot replace the
  measured executable.
