# Private core panel RSS attribution (18 December 2026)

Status: measurements in progress; no production behavior changed. This investigation does not
inspect, attach to, or read state from the running daily-use core. The reported daily-use 1.2 GB
is an observation supplied by the owner, not a reproduced measurement yet.

## Reproduction

Baseline source: `7bcc0318`. `examples/core_rss_probe.rs` runs the existing `server::start` in a
private state directory, with safe mode, no installed defaults and no backend processes. Its
Tokio runtime has the same default worker count as `vqro serve` (32 workers on the measurement
host). A System allocator wrapper counts requested live Rust bytes and blocks; Linux
`/proc/self/smaps_rollup` reports resident/anonymous bytes; glibc `mallinfo2` separates arena
allocations, free arena space and mmap allocations. Counts are process-wide and sampled, not
an allocation-stack profile. They exclude native allocations from the Rust requested-byte
counter, but not from RSS/mallinfo2.

Build the example separately, then run the opt-in stdlib driver with a new, short private root:

```sh
cargo build --example core_rss_probe
python3 tests/core_rss_workload.py target/debug/examples/core_rss_probe /private/new-root
# A separate new root and process for the allocator experiment:
python3 tests/core_rss_workload.py target/debug/examples/core_rss_probe /private/arena-root --arena-max 2
```

Use the project's shared QUICK admission mechanism where required. The driver starts its
child with an explicit environment, private HOME/runtime/state/endpoint/extensions, disabled
Herdr command and private HC endpoint/session. It never resolves a live core endpoint. The
root must not already exist. It writes `samples.jsonl`, `phases.json`, and `stderr` there.

Default fixture: eight views, each 969,050 encoded bytes (about 946 KiB), with 1,500 structured
text items. Every publication replaces the full panel, changing only its revision. Two
subscribers continuously drain events; a third stops reading. Every eight rounds update a
64 KiB workspace value; every twenty rounds request a full snapshot. Two thousand rounds
produce 16,000 publications, 250 transactions and 100 snapshots, enough publication volume
for 2h15 at 1.98 aggregate publications/second. This is a volume equivalent, not a claim
about the unknown actual update rate or native-provider workload. The driver then idles,
disconnects publishers, closes subscribers, evicts the replay log through its normal count
horizon, and requests one diagnostic `malloc_trim(0)` before shutdown.

The first default run predates the slow-reader read-ahead adjustment: its Python reader
buffered about 160 MiB before pausing native reads. Later runs pause near 128 KiB. This
changes when the intentionally slow peer disconnects, not core queue limits.

`--calibrate` on the example performs controlled retained-allocation deltas using the same
Core/Value types: eight live copies, replay, deliberately held broadcasts, captured and
materialized snapshots. Supply only explicit private state/socket/extensions paths. It is a
separate fixture, not a remote introspection interface.

## Source attribution and bounds

| Holder | Ownership and bound |
|---|---|
| Live published content | `Core.live` owns one `Arc<Value>` per view; `view.publish` clones content into it. 1 MiB per view, 8 MiB aggregate encoded charge (`src/limits.rs:18-19`, `src/server.rs:886-918`). Replacements drop previous values; disconnect removes owned live views (`src/server.rs:500-503`). Not in store/history. |
| Replay log | Independent deep `Value` copy per event, including panel content; evicts oldest by 8 MiB encoded bytes or 10,000 events (`src/core.rs:20-21,354-380`). This is an encoded charge, not heap usage. |
| Broadcast | Independent raw `Value`, cloned for each receiver before projection; a 4,096-record Tokio ring (`src/core.rs:259`, `src/extension_names.rs:141-168`). **Count-bounded, not byte-budgeted.** Tokio releases a slot when all receivers consume it, or on overwrite/drop. A stalled receiver task can retain much more than the replay budget; a stalled socket normally reaches bounded RPC overflow first. |
| Subscriber copies | `BroadcastEvent::project` deep-clones raw content, then `Peer::notify` serializes a wire string (`src/extension_names.rs:160-168`, `src/server.rs:1007-1021`). Per-client shaping does not retain old panel content; partial-resource mode retains one map per resource, retired on removal/reset (`src/events.rs:47-111`). |
| Connection queues | Per connection: 4 MiB control, 1 MiB stream outbound, 4 MiB incoming, one separately charged large reply up to the snapshot envelope (`src/rpc.rs:19-26,284-295,613-626`). Queues include outstanding writer charges, not just waiting records (`src/queue.rs`). Encoded budgets exclude parsed-Value and temporary framing overhead. Control overflow closes the connection; stream-output overflow reports `slow_consumer` (`src/server.rs:1198-1242`). |
| Transaction history | At most 500 transactions and 8 MiB encoded undo/metadata (`src/store.rs:47-48,150-184`); `Arc<Txn>` and unchanged entries are shared across candidate persistence snapshots. `view.publish` does not call Store. |
| Commit queues | Workspace admission: 8 MiB/128 requests, separate 1 MiB control headroom and 4 MiB operational admission (`src/commit.rs:9-15,75-103`). One serialized writer; no publish payload enters this queue. |
| Snapshots | Capture shares current entry/live/resource Arcs; no accumulating workspace snapshot cache. Materialization creates a full Value copy off-lock; two workspace and two provider construction permits (`src/core.rs:54-94,302-303,398-411`, `src/server.rs:744-756,1381-1401`). Outbound large-reply charge is per connection, not global. Operational domains separately cache current serialized fragments, replacing them on mutation (`src/operational.rs:26-97`). |
| Provider credit buffers | Per stream 256 KiB ingress/output plus 256 KiB input; provider uncredited errors share a separate 1 MiB budget. Registration caps terminal streams at 512 and item streams at 8,192 (`src/adapter/mod.rs:119`, `src/provider_wire.rs:221-250,558-571`). Aggregate is proportional to provider/stream count, not a fixed process-RSS bound. This panel-only fixture has no native provider streams. |
| Metadata recorder | Newer than the daily-use observation's pin: 128 fixed sanitized records plus one in flight, max 2,048 encoded bytes each. File retention is disk, not heap (`src/event_log.rs:8-13,177-225`). It never stores panel content. |

All byte bounds above are encoded bytes, not a promise about process RSS. Small JSON nodes,
map allocations, framing, temporary deep copies, allocator size classes/tcaches/arenas and
thread stacks are additional. Likewise, per-connection/provider bounds are not global limits
on the number of same-user clients/providers.

The relevant publish/replay/broadcast/transport/history code is unchanged between
`79f9a9d8` and `7bcc0318`; the newer baseline adds bounded metadata recording and unrelated
command-discovery accounting. This does not establish equal native-provider state or workload.

## Measurements and conclusion

Pending completion of controlled runs. No production fix, retention-policy change, arena
setting, panel-budget reduction or live-session experiment is authorized by this research.
