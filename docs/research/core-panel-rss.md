# Private core panel RSS attribution (18 December 2026)

Status: **fan-out copy/CPU fix verified in targeted tests and a private fixture; not an RSS
fix.** The independent source review passed; project QUICK and FULL follow-up are separate
gates. Nothing was installed. Delivery/retention policy is unchanged. This investigation does not inspect, attach
to, or read state from the running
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

## Source-only receiver inventory (19 December, before further runs)

**Only one production site creates a `Core.events` receiver:** `subscribe()` at
`src/server.rs:976-1031`, once for each successful `events.subscribe` connection. The
`conn.subscribed` guard refuses a second subscription on the same connection. The initial
receiver from `broadcast::channel(4096)` is discarded immediately (`src/core.rs:252`), not
retained as an internal subscriber. A repository-wide search of `.events.subscribe()` finds
only this site, one unit-test fixture, and this research example.

This inventory is what the source can create, **not an assertion about which connections
exist in the daily-use core**. No live client list, state or sessions were inspected.

| Category | Does it own a `Core.events` receiver? |
|---|---|
| Each TUI/text/OpenTUI connection | Yes, after explicit subscribe. TUI initial/reconnect paths: `src/tui/mod.rs:502,669`; text: `extensions/clients/text.py:72`; OpenTUI: `extensions/clients/opentui/src/app.ts:152`. Each gets a server-side pumping task. |
| Each running Python `Extension.run()` connection | Yes, even if its type filter is empty (`extensions/vqro_ext.py:692-711`). Coordination's explicit early-subscribe path uses that same connection and avoids registering a second receiver (`extensions/coordination.py:144-154,662-668`). |
| Pi pull plugin / Claude idle-hook waiter | One per connected plugin/waiter, filtered to `view.content` for `coord-status` (`integrations/pi/vqro-pull.ts:47,188`, `src/bin/vqro-claude-hook.rs:814`). These are external connections with the same server pump, not direct in-process receivers. |
| Generic CLI, Rust/Python client, bridge or provider connection | No automatic receiver. Only an explicit `events.subscribe` adds one. Runtime bridges/native providers normally register resources and use separate streams; merely having an agent pane does not create another `Core.events` receiver. Testing facades can explicitly subscribe (`extensions/vqro_testing.py:699`). |
| Workspace replay/event log | **No receiver.** `Core.emit` directly pushes a separate deep copy into its bounded VecDeque before broadcasting (`src/core.rs:354-380`). |
| Metadata flight recorder / disk-log worker | **No receiver.** Explicit `Recorder.offer` calls enqueue sanitized fixed records into its independent queue (`src/event_log.rs:177-225`), not panel payloads. |
| Transaction history / commit writer / snapshots | **No receiver.** History stores `Arc<Txn>`; the committer has independent admission queues/progress watches; snapshots capture current Arcs. |
| Extension supervisors | **No receiver.** They observe native child lifetime and private oneshot stop channels, then emit extension events (`src/ext.rs:87-299`). The only `events_since` use there is a unit test. |
| Herdr/tmux native adapter subscriptions | Not this ring. `src/adapter/herdr.rs:222` subscribes to the underlying herdr-core protocol; tmux's broadcast channels are separate native notification/pane channels (`src/tmux/client.rs:198,272`). |

### Bundled extension connections, individually

The defaults catalogue (`extensions/defaults.json:8-228`) declares the following extension
connections. Each enabled extension reaching `run()` owns one server receiver, regardless of
which event types it ultimately receives. Defaults are not proof of installed/active state.

| Extensions | Requested events / live-view scope |
|---|---|
| `tabs`, `panes`, `tier1`, `accounts`, `links` | Entries, resources, resource removals (`extensions/tabs.py:16`, `panes.py:20`, `tier1.py:935`, `accounts.py:504`, `links.py:34`). |
| `gestures`, `themes`, `icons`, `keys`, `tmux-server` | Entries only (`extensions/gestures/main.py:15`, `themes/main.py:22`, `icons/main.py:24`, `keys/main.py:23`, `tmux_server.py:207`). |
| `workspaces` | Entries/providers (`extensions/workspaces.py:39`). |
| `pi`, `codex` | Entries/resources (`extensions/pi.py:255`, `codex.py:195`). |
| `claude-code` | Entries/resources/providers (`extensions/claude_code.py:232`). |
| `sidebar` | Entries/resources/removals/providers plus only `workspaces` and `agents.terminal_status` live views (`extensions/sidebar.py:52-53`). |
| `agents` | Entries/resources/removals/providers plus `agent-` and `coord-requests-` live-view prefixes (`extensions/agents.py:2622-2623`). This one normally accepts the large agent panels. |
| `settings` | Entries/extensions/providers/safe-mode/commands plus `themes`, `icons`, `keys` and its page prefix (`extensions/settings.py:34-35`). |
| `agent-integrations` | Entries plus `agent-integrations-status` live view (`extensions/agent_integrations.py:39,466`). |
| `agent-restore` | Entries/resources/removals/providers/commands plus `restore.pass` live view (`extensions/agent_restore.py:24,2306-2307`). |
| `restore` | Entries/resources/removals/providers plus `agents.terminal_status` live view (`extensions/restore.py:417-418`). |
| `coord` | Entries/resources/removals/providers/missed/operational (`extensions/coordination.py:668`). |
| `retention` | Entries/resources/removals/providers (`extensions/retention.py:39`). |
| `logs` | Entries/extensions (`extensions/logs.py:36`). |
| `test-unit` | Entries plus `test-integration.report` / `test-perf.report` live views (`extensions/testing_unit.py:455-456`). |
| `test-integration`, `test-perf` | Empty event-type filter, but still subscribe (`extensions/testing_integration.py:232`, `testing_perf.py:593`). |
| `session-observer` | Terminal observations/entries/resources/removals (`extensions/session_observer.py:311`). |
| `agent-notices`, `tasking` (both disabled by default) | Respectively entries/resources/removals/providers, and entries/resources/removals/operational/missed (`extensions/agent_notices.py:297`, `tasking.py:136`). |
| `herdr`, `tmux` provider entries (`tmux` disabled by default) | Provider registration/stream connections, not automatic workspace-event subscriptions. |

### Payload ownership and when a receiver can really pin the ring

1. Live content is one `Arc<Value>` per view, but its payload is **not shared with emitted
   events**. `view.publish` clones content into live state and constructs an owned event
   (`src/server.rs:888,911-916`).
2. `Core.emit` owns another raw event tree; `Event: Clone` deep-clones that `Value` for the
   replay log. `BroadcastEvent::from` moves the remaining raw tree into the broadcast ring;
   only its namespace index is a Weak reference (`src/core.rs:360-380`,
   `src/extension_names.rs:140-168`). It is **not `Arc<Value>` broadcast**.
3. Tokio clones the entire tuple/`BroadcastEvent`/raw Value per receiver on `recv`. Its
   `RecvGuard` decrements the slot's remaining-reader count and drops the slot value only
   at zero. See pinned Tokio 1.54.1 `src/sync/broadcast.rs:1757-1773` and
   `Cargo.lock:1661-1662`. The ring has one raw copy per pending event, **not one pending
   ring copy per receiver**, plus each receiver's temporary clone.
4. `BroadcastEvent::project()` deep-clones that receiver's raw Value again. **Only then**
   does `EventFilter::shape` discard unwanted event types/views (`src/server.rs:1010-1020`,
   `src/extension_names.rs:160-168`, `src/events.rs:61-74`). Consequently even every
   entries-only/empty-filter extension currently deep-copies a large panel twice before
   discarding it. Accepted events also pass through `Peer::notify`'s JSON envelope and
   string serialization (`src/rpc.rs:536-539`). This is a separate fan-out/churn hypothesis
   for large RSS with many extensions; the three-subscriber measurements do not cover it.

**A paused external client/extension is not a paused Core broadcast receiver.** The receiver
is held by an independent server-side task. Its loop has no socket-write await and no credit
wait: it calls nonblocking `peer.notify`, then returns to `rx.recv`. A blocked socket writer
retains its bounded queue charge; after about four 960 KiB control events the next admission
closes the peer (`src/rpc.rs:19-22,192-204,297-326,500-507`). The subscription task's next
biased select observes `peer.closed()` and drops its receiver (`src/server.rs:1006-1009`).
View events are not governed by provider `stream.credit`; the explicit `slow_consumer` stream
path is separate. Thus a remote process being suspended, or a client writer being blocked,
does **not by itself** explain thousands of pinned broadcast events.

A ring-pinning receiver would instead require the **in-core pump itself** to stop getting
polled, be suspended/held by instrumentation, or spend a long time in synchronous
clone/projection/filter/serialization work while other workers keep publishing. There is no
identified production receiver intentionally waiting on a remote ACK/credit or polling
rarely. Every type/view filter shares the same raw ring and is applied after reception;
filtering does not exempt a lagging pump from pinning large payloads. Task starvation or
fan-out CPU/allocator pressure remains possible, but source alone does not establish the
real session had it. Lag of more than 4,096 records leads to normal `missed` recovery.

A deliberately held **in-process** receiver is therefore the right conditional memory-risk
experiment, but it is not equivalent to another socket client that simply stops reading.
No such experiment has yet run; it awaits the owner's explicit QUICK-slot release.

## Owner-authorized fan-out optimization candidate

The source inventory above describes baseline `7bcc0318`. After that report, the owner
requested eliminating unwanted panel clones, sharing ring payloads if contained, and a
24-subscriber RSS/heap/CPU before/after measurement. No retention/delivery policy change
was authorized or introduced.

- RED source pin: `2e82c5f5`. A per-payload test counter records actual deep-copy sites in
  broadcast `Clone` and projection. The test publishes one 960 KiB event to 24 receivers
  with entries-only, empty and unrelated-view filters; each receiver must make zero deep
  panel copies. RED execution on that pin failed exactly **2 versus 0** as intended.
  GREEN on production pin `33768ece` passed with **0** for all 24 receivers.
- The candidate wraps only `BroadcastEvent.raw` in `Arc<Value>`, so Tokio receiver clones
  share the ring's immutable raw payload. Replay `Event`, history and wire event types do
  not change; namespace indexes remain weak in broadcast (the existing fence-byte bound).
- Borrowed kind/view filtering happens before payload materialization. Namespace transition,
  retired-name and evicted-index checks still produce `missed` even with an empty filter.
  Panels and other unprojected events stay borrowed. Only name-changing event kinds and
  partial-resource deltas need owned mutable Values.
- `Peer::notify_borrowed` serializes the referenced Value directly, avoiding another Value
  envelope copy. It retains existing depth, record, queue-overflow and diagnostic-label
  rules. Notification wire shape is unchanged.
- Replay also checks borrowed routing fields before cloning retained payloads. Tiny
  resource-removal records remain ordered through filtering to retire partial-resource
  cache bases; a regression covers removal/reappearance within a replay batch.
- Further regressions cover matching canonical/partial clients sharing the panel allocation,
  filtered live resource removals, evicted namespace fences despite empty filters, and
  borrowed versus owned notification label/depth/record behavior.

No ring byte cap, subscriber quota, lower panel budget, arena setting or new eviction rule
is part of this candidate. In particular, an artificially held in-process receiver can still
retain up to the existing 4,096 distinct event payloads: Arc sharing fixes fan-out copies,
not that separate count-bounded retention risk.

The driver supports 24 subscribers with two panel readers and 22 entries-only readers,
and samples only its child core's process CPU alongside allocator/RSS evidence. Targeted
GREEN tests passed without warnings on `33768ece`: fan-out counting/identity, namespace
fences, filter/cache lifecycle, borrowed notifications and event integration. Independent
source review passed that production pin with no blockers. Its two follow-up notes are a
separate test-only commit, `fcebc8c6`: notification **raw bytes**, including accepted
record/depth boundaries and labels, plus empty-filter namespace transitions and retired-name
collisions in both live and replay paths. Those targeted regressions also passed.

### 24-subscriber before/after measurement

Both active phases completed 1,000 small-revision full publishes of one 969,050-byte panel,
24 continuously draining subscriptions (two panel readers, 22 entries-only), 125 fixture
transactions and 50 snapshots, sequentially with one private core/process tree and one
QUICK-pool slot. Before used the unmodified core binary built from `588e8e85`; after used
`33768ece` (later changes are tests, documentation and the harness-only correction below).
All 24 subscriptions remained connected; maximum sampled broadcast backlog was one event.

| Active publication phase | Before | After |
|---|---:|---:|
| Publication phase wall time | 230.5 s | 255.0 s |
| Core CPU over sampled active window | 294.6 CPU-s | 129.2 CPU-s |
| Sampled mean process CPU | 129.1% | 51.3% |
| Median requested live heap | 26.4 MiB | 24.4 MiB |
| Allocator-observed requested peak | 50.5 MiB | 34.6 MiB |
| Median RSS | 398.6 MiB | 424.3 MiB |
| Maximum sampled active RSS | 466.8 MiB | 464.0 MiB |

The deterministic counting test proves elimination of the unwanted deep copies. The fixture
used **56% less core CPU per 1,000 publishes** and a **31% lower requested allocation peak**.
It did **not** demonstrate RSS reduction: peak RSS was effectively unchanged and median RSS
was higher. Wall throughput was also worse, not better; background load and filesystem waits
were not controlled. Both binaries were unoptimized development allocator probes, whose
per-allocation atomics add overhead, particularly to the allocation-heavy baseline. These
CPU numbers are evidence for this instrumented workload, not a production speedup guarantee.

At quiet live-panel cuts, before/after requested heaps were both about 27 MiB; glibc reported
approximately **420/430 MiB free arena space** versus **30 MiB allocated**, explaining most
RSS without a similarly large reachable Rust heap or a pinned broadcast backlog. The after
run completed publisher disconnect, replay eviction and one diagnostic `malloc_trim(0)`:
RSS fell from **472 MiB to 196 MiB**, while requested heap stayed around **23 MiB**.
That remaining heap includes the bounded undo history and 10,000 small replay records, not
an assertion that all state was cleared to startup.

The before run completed its active and publisher-disconnect phases, then the cleanup tail
failed on an erroneous harness `notify` method. The public primitive is `ui.notify`;
harness-only commit `64c1fb8e` corrected it. The after half was then run without repeating
the valid baseline load. This difference is strictly after the measured publication phase;
**before-side replay eviction/trim is unmeasured** and is not compared. Raw samples, phase
markers, CPU observations and the harness failure were retained; no uncertain effect was
replayed or live service touched.

**Conclusion:** this is a verified copy-amplification/CPU fix, not a demonstrated process-RSS
fix or a reproduction of the reported 1.2 GB. Large allocator retention remains after the
optimization. The earlier private arena-cap experiment supports a separate allocator/arena
follow-up; no arena setting, byte-budget policy or live-service change was made.

## Measurements so far (unmodified baseline)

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

Counting RED/GREEN, the review-note regressions, independent source review and the
24-subscriber comparison are now complete as described above. The earlier controlled
calibration/dense/held-receiver questions remain unverified rather than silently being
counted as complete. No retention-policy change, arena setting, panel-budget reduction or
live-session experiment is proposed without an owner decision. Project QUICK follows on a
clean commit; the owner is routing the protected core/RPC FULL decision separately.
