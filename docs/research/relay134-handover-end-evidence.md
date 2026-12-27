# Handover: retain positive end evidence before the resource is gone

## Scope and source

Standalone fix on installed source511f44c3760a8f811b7611d9641fbb017a9df49b, before Stage2 restacking.
The old final091 P2 run remains FAIL: native Stop reported observed exit, then the resource disappeared,
but coordination retained a live tombstone and correctly refused handover. Exact historical resource-event
bodies were not captured; the event/sweep interleaving was an inference until the deterministic fake-RPC RED.
No live core or native session was used for these new tests.

## Reproduction and controls

`tests/test_coordination_end_events.py` exercises the existing service callback, protected OperationalStore
adapter and engine. Initial11tests on unmodified511:6FAIL/5controlsPASS. Failures cover immediate event
retention, ended→gone before sweep plus coordinator restart and the original handover refusal, payload
retention after cache advancement, deferred bootstrap, duplicate durability, and a retained old-incarnation
end incorrectly authorizing a different never-observed incarnation. Controls reject absence/removal reason,
stale incarnation/provider instance/current replacement, and disconnected/unknown lifecycle.

Five supplemental controls bring the focused suite to16: bounded bootstrap overflow, unknown identity,
definite before-write IO failure, replacement identity in the fallback sweep, and unknown native-end schema.
The replacement-sweep test was independently RED before its fix; these supplemental cases are not claimed
as part of the original11-test RED. All432 coordination tests pass with the normal extensions import path.
Source/log hashes and failures are retained outside git under `acr/stage2-ended-live/resume-511/`.

## Mechanism

- The existing resource callback projects only a positive v0 native `lifecycle=ended` event into a bounded
  identity fact. An unavailable row, removal reason or absent current resource is not end evidence.
- `Coordinator.observe_resource_end` requires the already retained full provider/instance/incarnation/ref
  identity to match. A current replacement prevents a delayed old event from being applied. The event payload
  remains usable if the cache has already advanced to gone. Existing Working.commit persists the tombstone's
  ended/native_ended evidence; no new ledger or schema is introduced. Duplicate observations do not rewrite it.
- Before engine publication, the existing bootstrap lock retains at most512 compact observations, each no
  larger than the existing identity-summary bound. The same observer commits them before publishing the engine.
  Conflicting/overflow/unknown observations are logged and fail bootstrap closed, not silently discarded.
- A write failure is reported and propagated, never called a successful handover or a fabricated native exit.
- The fallback sweep uses the same identity definition and rejects unknown end schemas, so it cannot later
  attribute a replacement's end to the old tombstone or undo the event observer's fail-closed checks.
- Retained ended/retired evidence authorizes only its matching requested incarnation. Existing current native
  end/replacement checks, owner authority, exact pending-delivery list, held handover plan and no-replay rules
  remain in place. No native command or input is invoked by observation retention.

## Protected review: ready-engine CAS conflict recovery

Review of the initial standalone pin found that one transient observation-write conflict still lost the
positive payload before gone. The SDK retry is a synthetic missed notification, not this event's body.
The exact reviewer reproduction is retained; six new CAS tests were RED with5failures/1control pass before
production edits. A seventh supplemental case checks a durable identity replacement while the cache is gone.

Only the end-evidence observer retries a definite StoreError(conflict), at most3attempts. Each attempt builds
a new Working snapshot/body/CAS version and repeats the full retained/current identity checks. Existing store
apply failure invalidation ensures a fresh read; no stale body or competing metadata is overwritten. A
replacement is refused rather than ended. Bootstrap drain uses the same observer. Exhaustion propagates to
the existing visible failure log/held state; IO or uncertain writes are not retried. No native input, request
recipe or external effect enters this retry path. CAS/gone/missed/sweep/handover, competing fields and versions,
current/durable replacement, exhaustion, uncertain write and bootstrap controls are in the focused suite.

This implements the existing coordination lifecycle contract; it adds no public command or core capability.
It is not a native qualification, universal absence lease, full-check receipt or installation approval.
Frozen Stage2 source/harness/failures remain untouched until the standalone pin is reviewed and accepted.
