# Inventory core-lock CPU budget investigation (2026-12-15)

## Finding and fix

The merge gate for `c1173da8` failed its 600-identity inventory guard at **151.994 ms thread CPU,
162.314 ms wall**, against a 150 ms CPU budget. That exact tail did not recur in this investigation.
Do not attribute it conclusively to one subsystem, or raise the budget from a single sample.

There was nevertheless a concrete avoidable regression in slice 2 (`c44e6a76`, included in
`23ce21fc`): `Core::emit` cloned its `Event` into the byte-charged log, then
`BroadcastEvent::from(&event)` deep-cloned the raw JSON again and discarded the original. Before
slice 2, the remaining raw event was moved into broadcast. The fix consumes `Event` into
`BroadcastEvent`, moving the raw payload while retaining only the existing weak index fence.
No event contents, ordering, log accounting, durability, projection or recovery contract changes.
**The 150 ms CPU budget stays unchanged.**

The allocation-identity regression in `src/extension_names_budget_tests.rs` verifies that this
conversion preserves a pre-existing 4096-byte payload allocation and does not retain a strong
index reference. A scratch mutation restoring `raw.clone()` made that test fail; moving the raw
payload passed it and both existing fence-retention/eviction tests. No global allocator or timing
oracle was added to production tests.

## Measurements

Machine: AMD Ryzen AI MAX+ 395, 16 cores / 32 hardware threads; default unoptimized Cargo test
profile. Each exact revision was archived and built offline/locked into a private target. The
root `src/lib.rs` was touched before each build and Cargo's executable artifact was verified
**not fresh**: archived historical mtimes otherwise allowed stale same-target cross-checkout
reuse. Initial stale-artifact observations were discarded, not included below.

Each row has **20 observations per condition**:

- **Quiet:** only the selected inventory test in its process.
- **Processes:** selected test while six other processes continuously apply the same inventory.
- **Suite32:** the entire revision's library suite with 32 libtest threads, matching the gate's
  default parallelism on this machine. Historical suites differ in size (124 tests originally,
  770 on main); this is representative load, not a constant-workload comparison across history.

All commands used `env -i`, private runtime/socket/state paths and temporary test-owned files.
Repeat loops used quick-pool admission with full-slot exclusion; no full gate overlapped them.
The original revision used a wall-only guard; scratch-only Linux thread-clock instrumentation
added comparable CPU readings without changing that guard. Wall and CPU were recorded separately.

Milliseconds below are **median / maximum**, not an inferred p99:

| Revision | Quiet CPU | Quiet wall | Processes CPU | Processes wall | Suite32 CPU | Suite32 wall |
|---|---:|---:|---:|---:|---:|---:|
| `847f6a71` original budget | 31.162 / 33.407 | 31.276 / 33.763 | 31.007 / 32.525 | 31.292 / 33.295 | 34.971 / 39.598 | 36.186 / 40.712 |
| `aa643b3c` relay-66 | 40.740 / 42.693 | 41.096 / 44.065 | 42.335 / 44.092 | 42.547 / 44.403 | 75.257 / 81.488 | 80.537 / 89.571 |
| `03d1d7c5` relay-67 | 39.622 / 42.436 | 39.879 / 42.835 | 40.793 / 42.582 | 40.956 / 42.909 | 77.524 / 86.860 | 80.897 / 161.931 |
| `23ce21fc` slice 2 | 46.586 / 53.496 | 46.829 / 54.321 | 46.543 / 49.978 | 46.811 / 50.471 | 80.524 / 91.918 | 84.969 / 97.235 |
| `c1173da8` main before fix | 44.681 / 48.496 | 44.897 / 49.041 | 45.240 / 49.766 | 45.697 / 50.918 | 80.602 / 95.757 | 86.148 / 99.908 |
| Main, owned-conversion ablation | 41.071 / 42.586 | 41.469 / 43.211 | 42.112 / 47.009 | 42.366 / 48.457 | 75.873 / 92.275 | 81.244 / 129.874 |

All **360 inventory observations passed**, including the one-durable-write assertion. Two of
20 full library runs at historical `aa643b3c` failed the unrelated
`commit::tests::late_deferred_flush_keeps_its_fence_after_shutdown_deadline`; all other library
runs passed. Those historical failures are not reported as green gates.

Same-process suite load almost doubled main's measured CPU compared with quiet execution;
six separate processes did not. Thread CPU excludes descheduling but not contention/cache or
frequency costs while executing. This is evidence of a load-sensitive CPU tail, not proof of
the exact cause of the original 151.994 ms observation. Twenty samples per condition cannot
establish a reliable rare-tail p99. The measured maxima do not support a budget increase, and
the fix does not promise to eliminate every possible heavily contended tail.

## Hot path

Neither `perf` nor `cargo-flamegraph` was available; no tools were installed. Scratch-only
section spans profiled ten quiet runs each. Current/ablation spans measured thread CPU and wall;
original spans used `Instant` wall time. Nested sections overlap their parent phases.

| Section, median wall ms | Original | Main before fix | Owned conversion |
|---|---:|---:|---:|
| Validation / fencing | 0.782 | 1.346 | 1.276 |
| Admission phase | 9.840 | 13.537 | 13.485 |
| Identity phase | 4.502 | 5.133 | 4.630 |
| Publication phase | 16.713 | 26.496 | 22.459 |
| Recovery | 0.005 | 0.005 | 0.005 |
| Nested: emit (602 calls) | 10.699 | 17.831 | 14.177 |
| Nested: resource JSON (600 calls) | 2.509 | 4.296 | 3.986 |
| Nested: facts charge (600 calls) | 6.491 | 9.036 | 9.103 |
| Nested: identity atomic write (1 call) | 0.091 | 0.097 | 0.102 |

The requested measurable-publication check is positive: median publication **CPU** falls
**26.410 → 22.371 ms (15.3%)**; nested emit CPU falls **17.762 → 14.101 ms (20.6%)**.
Uninstrumented quiet inventory CPU falls **44.681 → 41.071 ms (8.1%)**. These measurements and
the deterministic clone mutation control support the ownership fix independently of the budget.

The longer-term growth is in JSON admission/publication as resource facts gained fields, not
per-identity persistence. `IdentityMap::commit` still writes once directly through its identity
writer, not the deferred workspace persistence coordinator. The relay-67 range does not alter
the core/provider/admission hot path. Slice 2 adds event/index envelopes on emit, but this
fixture's name index is empty and resource upsert does not perform extension-name projection.

Evidence retained outside git:
`measure.py`, `proof.py`, `measure-corrected.log`, per-run result JSON/logs,
`clone-mutation-red.log`, `clone-proof-green.log`, and the section profiles. The original
read-only failure is in `vqro-lead-target/check-logs/20261215-112026-2758042/cargo-test.log`.
