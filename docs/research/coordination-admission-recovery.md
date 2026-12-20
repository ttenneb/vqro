# Coordination review: missing send-admission service

The main299af636 integration gate failed request routing/ordering/native-start waits. The isolated review harness
disabled every extension, then enabled only coordination; its request-routing case enabled agents only after
waiting for the first delivery. Relay-95 deliberately makes owned coordination sends enter the existing agents
admission service before native invocation. An absent command therefore prevented any native call. Main299's
request-routing standalone fails; unchanged43c87317 extension sources pass with the same private core artifact
(Rust/Cargo sources are unchanged between those pins).

The intended dependency is retained: no fallback bypass and no sender-identity proxy. The harness now starts
agents with coordination and waits for the public admission command. A separate public inverse removes the gate
or substitutes an explicitly unavailable managed callback, then restores the real service.

## Durable unstarted input, not native replay

The added condition exposed a production defect: local `NativeNotInvoked` became a terminal native-style rejection.
Only that typed local proof, before **any** recipe step, now clears its positively unstarted claim and leaves the
same durable delivery pending. Its result states “waiting for the agents extension”; native evidence remains null,
no busy-failure budget is spent, and attribution/content/delivery/expiry remain unchanged. A started recipe tail,
native rejection or uncertain effect still takes the existing non-replay path.

No new queue, worker, retry loop, timer or polling was added. A pending claim captures its dependency generation;
command availability, agents running/reconnect or the generic admission availability revision changes that
generation and the existing dispatcher rechecks ordinary scope/rights/session/expiry/order before offering again.
Agents publishes that one live-data revision from its existing worker, outside cache/policy locks, when release/
proven cancellation, lease release/expiry or target-cache updates may reopen admission. This covers real cache
not_found and capacity overloaded recovery without registration. The revision is a recheck hint, not drain/idle/
grant proof; expiry still retains uncertainty. Capturing the generation at claim preserves a racing event.
An original deferred lane head fences newer same-target/sender/mode input, even higher priority. Producer-local
pre-write timeouts have a distinct dispatch-context dependency; their own lease-leave hints cannot cause a hot
retry loop. A coordinator
restart retains the durable delivery and normal paused recovery. Pull claims remain independent of this native
send dependency.

## Evidence

- `test_coordination_engine`: missing/unreachable RED → pending across restart, no time-only retry, event/failure
  race, exactly one eventual native send, and no automatic replay of a started composition tail.
- `e2e_coordination_review.py admission_recovery`: actual managed core/coordination/agents handlers with fake native
  providers. Both absent and explicitly unavailable gate cases keep the original pending through coordinator
  restart, remain quiet while unavailable, and deliver exactly once after the real gate returns without resubmission.
- `test_coordination_admission_liveness`: actual AdmissionLeases and AgentRestarts target-cache, full256-slot
  capacity, release, proven cancellation and expiry; original/newer lane order; no publication I/O under locks.
- `e2e_coordination_review.py admission_open`: actual managed gate cut and capacity reopening with no native fact
  change; the generic revision reoffers original then higher-priority successor exactly once each.
- Source/gate receipts are outside tracked source; no live endpoint, native model, install or automatic restart used.
