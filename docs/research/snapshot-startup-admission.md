# Startup snapshot admission contention (December 15)

## Root cause and reproduction

At `2d16ed23`, both recovery extensions make a startup `operational.snapshot`
(`extensions/agent_restore.py:447`, `extensions/restore.py:39`). These reads share
**two ordinary construction permits** with every SDK `Extension` initial workspace
snapshot and subsequent cache reload (`extensions/vqro_ext.py:593,699`). Hello itself
only registers identity; it does not construct a workspace snapshot.

The core gives acquisition only 250 ms (`src/server.rs:732-736,1325-1333,1367-1373`).
Workspace permits cover capture plus blocking-worker dispatch, preflight, full JSON
Value construction and projected-size validation (`src/core.rs:75-95`). This is not
waiting for operational-domain persistence. The SDK labels `overloaded` transient,
but its startup safe-resend list omits operational reads (`extensions/vqro_ext.py:53-66`),
so these two uncaught startup calls crash instead of waiting. Supervision restarts
them, masking the first failure and spending the crash budget.

A private instrumented core launched all normally enabled bundled extensions
simultaneously, using their unchanged default declarations, a fake backend, private
HOME/state/runtime/backend endpoint, and a disabled real backend command. No live
core or backend was contacted. Four additional read-only clients simulated initial
UI snapshots. The seeded workspace contained sixteen synthetic 512 KiB entries
(8 MiB total payload), not copied user data. Trace records separated request,
permit acquisition, capture, blocking-worker start, encode completion and release;
hello/publication records counted sources. These are debug-build observations,
not a release-build latency claim. Another helper's full gate was active on the host.

| Startup fixture | Workspace attempts / admitted | Operational attempts / admitted | Workspace permit hold | Peak held / outstanding |
|---|---:|---:|---:|---:|
| Empty workspace | 39 / 37 | 4 / 3 | 17.3–96.1 ms | 2 / — |
| Synthetic 8 MiB, **no injected delay** | 102 / 30 | 6 / 2 | 557.0–737.9 ms | 2 / 31 |
| Empty workspace, injected 600 ms workspace encode delay | 106 / 27 | 3 / 2 | 612.6–631.0 ms | 2 / — |

One operational attempt in each run was an immediate unregistered-domain check,
not contention. The 8 MiB run reproduced **both original startup stack traces**:
agent-restore failed after 251.6 ms and restore after 251.8 ms. Coord also reported
one overloaded read without crashing. The other two configurations did not crash
these extensions within the observation window; delay injection alone does not
force the relative arrival order, hence the permanent regression needs barriers.

At agent-restore's failed request, workspace snapshots from **icons** (654.4 ms
hold) and **agent-integrations** (681.6 ms) owned the ordinary slots. By rejection,
icons had completed and **keys** was next in the queue, ahead of this read. At
restore's failed request/rejection, **pi** (593.6 ms) and **test-unit** (623.0 ms)
owned the slots. Maximum workspace capture was 19.1 ms, capture plus blocking
worker scheduling 19.2 ms, while encode reached 725.2 ms: the dominant hold was
workspace construction/encoding, not dispatch queueing. Successful operational
snapshots held permits for only 0.25–0.27 ms.

The 102 workspace attempts comprised four clients and 98 extension attempts
(including retries/cache reloads). Sidebar attempted twice and agents four times;
sidebar published four live views. **`view.publish` itself consumes no snapshot
permit**, nor does hello. All observed snapshot permits belonged to ordinary
connections; registered providers use the distinct provider pool.

The historical installed run was not instrumented: its exact holder identities
and durations cannot be recovered from the existing logs. The private run proves
the same crash mechanism and identifies its actual holders, not the historical ones.
Raw traces and the disposable instrumentation are retained locally under `.run/`.

## Recommended contract: (a), fair cancellable admission

Queue snapshot construction fairly on the existing two-permit pool until the
request future is cancelled, its transport is known closed, or a permit is granted.
Do not attach a second 250 ms lifetime unrelated to the caller's own deadline.
Apply this consistently to workspace snapshots and operational list/snapshot.
Keep existing connection/request admission, depth/byte/reply limits and independent
provider/ordinary pools. Capture the immutable fence only once admitted, so queued
operational requests do not pin superseded domain generations while waiting.

The pools protect bounded simultaneous large snapshot construction/encoding and
reserve ordinary recovery capacity against a **registered provider** snapshot storm.
They do not promise an extension-free pool: ordinary SDK extensions legitimately
use it. Permits must remain inside blocking workers until their actual work ends,
even after cancellation of the awaiting receipt. Existing per-connection large
reply accounting separately protects the queued/writing wire line. This preserves
the streaming design in `7c8a19c7` and the recovery-pool isolation covered by
`src/operational_read_tests.rs` and `docs/research/operational-domains.md`.

Option (b) would require a new, well-defined readiness event: there is no generic
“all snapshot constructors have settled” event to wait on, and publications are not
proof of admission capacity. Expanding the SDK timer-resend list would merely mask
this burst. Option (c) is a useful separate optimization, but moving full workspace
Value construction outside permits would remove precisely their resource guard;
it would not establish correct admission under slower machines/larger states.
No SDK/extension retry is needed to fix this construction-busy failure with (a).
Other typed overload sources (request admission and outbound reply slots) remain
explicit; this change is not a promise that every read always succeeds.

## Fix and verification

`src/server.rs` now uses one cancellable FIFO admission helper for all three read
paths, retaining each permit inside its blocking worker. Operational snapshots/pages
capture and validate their revision after admission rather than pinning old state
in the queue. One-second pending-wait observations and slow completions/cancellations
reuse `src/commit_timing.rs`'s bounded asynchronous sink, rate limiting and hashed
request identities; the diagnostic polls the same acquisition future, never rejoins
the queue. No SDK retries, event protocol, timeout increase or pool-size increase.

`src/operational_read_tests.rs` retains deterministic REDs for the old behavior:

- Two real workspace dispatch workers stall inside a per-core, test-only encode
  hook; two startup operational reads, a page read and eight resyncs queue behind
  them. Advancing 300 ms fails the old startup assertion. The fix waits and succeeds.
- A queued connection closes mid-queue: the old request remains pending instead of
  cancelling. The fix cancels it; request-future cancellation also removes a middle
  waiter, preserves FIFO across the one-second diagnostic boundary and leaks no
  permits. Cancelling a dispatched encode's receipt does not free its worker's slot.
- Both directions of provider/ordinary isolation remain covered, and queued
  operational revision checks/capture use the admitted cut, not stale queue-time data.

All four read tests and fourteen diagnostic tests passed. A fixed private all-bundled
8 MiB startup plus four clients was observed for 40 seconds: **28 enabled extensions
running, zero crashes in every extension, both restore commands registered/available,
all four client snapshots successful, no pre-shutdown traceback/construction-busy
errors**. Seven bounded slow-admission observations made the initial queue visible.
A shorter first fixed observation was stopped during other extensions' registration:
its shutdown-only `core is shutting down` tracebacks were retained, not counted as
startup failures or silently discarded. Clean-pin QUICK/FULL receipts accompany the
handoff rather than being predicted here.

Cancellation uses the existing serving transport distinction: explicit request-future
cancellation and known transport failure cancel a waiter. Clean input EOF still
drains admitted replies, preserving half-close support; it cannot by itself prove
that the peer stopped reading. No new per-request wire-cancellation primitive is
introduced, and a caller's local timeout alone does not notify the server.
