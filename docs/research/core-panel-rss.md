# Private core panel RSS attribution (18 December 2026)

Status: **interim findings; runs interrupted to prioritize UI regression gates.** No production
behavior changed. This investigation does not inspect, attach to, or read state from the running
daily-use core. The reported daily-use 1.2 GB is an observation supplied by the owner, not a
reproduced measurement.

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

## Measurements so far

Both runs used the same allocator-counted server binary built from `588e8e85`, containing the
unchanged `7bcc0318` core. The default driver was the initial version; arena2 used the bounded
slow-reader version (`33c95d23`). The owner requested both stop at 23:56 EST to prioritize UI
gates. Both stopped; queued calibration and dense-panel runs were also stopped, so they cannot
claim a slot later. No workload will restart until the owner explicitly releases one slot.

All values below are MiB (2^20 bytes), not decimal MB. Samples were taken every two seconds.

| Metric | Default glibc | `MALLOC_ARENA_MAX=2` |
|---|---:|---:|
| Last sample elapsed | 864.7 s | 740.9 s |
| Confirmed publication checkpoint (lower bound) | 11,208 | 6,408 |
| Last event sequence (includes transaction events) | 11,935 | 7,231 |
| Startup RSS / requested live | 14.1 / 0.69 | 14.0 / 0.69 |
| Last RSS | 232.2 | 118.9 |
| Maximum sampled RSS | 232.2 | 133.5 |
| Last requested live Rust heap | 48.2 | 49.4 |
| Highest allocator-observed requested peak | 68.8 | 67.7 |
| Last glibc arena total / allocated / free | 220.5 / 48.1 / 172.4 | 109.4 / 54.5 / 54.9 |
| Live panel encoded charge | 7.39 | 7.39 |
| Last parsed workspace undo history | 7.97 (127 transactions) | 6.96 (113 transactions) |
| Maximum sampled broadcast backlog | 1 event | 1 event |

The default run's median requested live allocation was 42.3, 46.1 and 46.5 MiB over successive
~five-minute windows; median RSS was 205.4, 213.5 and 228.3 MiB. History filled toward its
8 MiB horizon during that interval, accounting for several MiB of actual live growth. Arena2
median RSS stayed approximately 116.3, 118.6 and 118.8 MiB; median live bytes were 41.5,
44.5 and 46.4 MiB as its history filled. These are active-traffic samples, not idle heap cuts.

Both began with three subscription receivers and settled at two: the stalled connection was
closed, while the two draining subscribers remained. The broadcast queue never accumulated a
large sampled backlog. Default glibc's **172.4 MiB free arena space**, compared with about
48 MiB allocated, is direct evidence that most of its late RSS is not reachable panel/history
payload. The arena-cap experiment roughly halved RSS with similar requested live allocations.
This is allocator retention/fragmentation evidence, not an allocation-stack attribution or a
recommendation to change the live service environment. Arena caps may trade memory for
contention; these overlapping runs do not isolate a throughput comparison.

### Answer and remaining uncertainty

**No leak demonstrated in this panel-publishing workload. The reported 1.2 GB is not reproduced
and cannot yet be called expected.** Eight near-limit panels account for 7.39 MiB encoded live
content, not 1.2 GB. The live heap stayed tens of MiB while RSS was dominated by free glibc
arena space. Source inspection establishes bounded replay/history/connection queues; requested
live bytes did not grow in proportion to the more than 17,000 confirmed publications.

This does not rule out a different workload's leak or a larger bounded high-water mark.
Important unresolved cases are many tiny JSON nodes, concurrent publisher bursts, a scheduler-
stalled broadcast receiver, and real native-provider resource/stream state. The broadcast ring
has no aggregate byte cap, so 4,096 near-1-MiB events could retain gigabytes if receiver tasks
stop draining, even though the replay log is 8 MiB. That is a **count-bounded memory risk**, not
an unbounded leak or an explanation supported by the measured 0–1-event backlog.

The interrupted runs did not reach their idle/publisher-disconnect/replay-eviction/trim phases.
Consequently, no claim of full return-to-baseline, final plateau, or `malloc_trim` effectiveness
is made. The controlled per-holder calibration and denser/concurrent fixture are implemented
but have not run. No intentional RED byte-bound test or production fix is warranted by the
current evidence; if the owner chooses a broadcast-byte-budget policy, first add a held-receiver
RED test proving that selected budget, then implement ordinary `missed` recovery on eviction.

Smallest next step: after release, run the controlled calibration and one dense concurrent
fixture, then one complete baseline/idle/trim workload **one run at a time, one QUICK slot**.
No production retention-policy change, arena setting, panel-budget reduction or live-session
experiment is proposed without an owner decision. Harness build passed in the quick pool;
clean-commit project QUICK is still pending, likewise held for the owner's UI gates.
