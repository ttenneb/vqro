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
command availability or an agents running/reconnect event changes that generation and the existing dispatcher
rechecks ordinary scope/rights/session/expiry/order before offering it again. Capturing the generation at claim
also preserves an event racing the failed call. Missing/unreachable service holds do not wake on unrelated resource
activity; local busy-cut holds can additionally recheck on the existing native dependency events. A coordinator
restart retains the durable delivery and normal paused recovery. Pull claims remain independent of this native
send dependency.

## Evidence

- `test_coordination_engine`: missing/unreachable RED → pending across restart, no time-only retry, event/failure
  race, exactly one eventual native send, and no automatic replay of a started composition tail.
- `e2e_coordination_review.py admission_recovery`: actual managed core/coordination/agents handlers with fake native
  providers. Both absent and explicitly unavailable gate cases keep the original pending through coordinator
  restart, remain quiet while unavailable, and deliver exactly once after the real gate returns without resubmission.
- Source/gate receipts are outside tracked source; no live endpoint, native model, install or automatic restart used.
