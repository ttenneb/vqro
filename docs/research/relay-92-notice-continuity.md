# Relay-92 stage A: protected notice continuity

Status: implemented on the separate stage-A branch; qualification and relay-81-class review pending.
Stage B remains independent. No live agent/core/install effects were used for this work.

## Approved boundary

The owner approved two narrow changes after stage B: (1) live owner intent lets verified Pi reserve exactly the
source's then-current incident protected notice relations, both endpoint roles, immediately before stop; (2)
only protected, never-attempted, fixed settled notices may follow the freshly attested successor. There is no
new general message, handover or delegated-owner permission. Original receipts remain immutable.

Implementation: `coordination_restart_continuity.py` keeps intents, source reservations and appended source-hop
lineage in the existing protected coordination domain. A hop whitelists exact original receipt/role slots, not
all future relations for a physical id. Scoped resolution composes concurrent parent/child replacement in either
order. Actual authenticated source association also supports a genuinely new launch by the original agent;
mutable restore metadata supplies neither initiator nor recipient authority.

`pi_restart_continuity.py` composes this with the existing Pi attempt journal. The live owner callback authorizes
before worker dispatch. Pre-stop reservation freezes the complete set and funds bounded future growth. Only the
shared launch function's immediate observed spawn reply reaches the witness hook. The hook suppresses a new
receipt instead of falsely attributing the old launch to the clicking owner. Exact native history-file/session,
account/model/thinking readback precedes activation. Explicit recovery reads the journal and already recorded
witness, then repeats only readback/lineage/original-pane CAS; it cannot stop, respawn, guess a missing witness or
override a newer human pane binding. Both legacy restart routes compose these same protected boundaries:
live-owner intent precedes watch arming, publication/human authorization survives ticket refresh, and agents
remains the honest native stop actor while Pi writes metadata and immediate witnesses. Weaker idle disclosure
stays visible; revocation at the physical stop cut cancels without carrying any relationship. Recovery of compact
cancelled audit is inspection-only. In-lifetime finish never repeats an uncertain placement; fresh-launcher
recovery reports prior unplaced-pane effects as unconfirmed/not replayed rather than guessing a new placement.

## Pending fixed notices, not a new queue

`coordination_notice_continuity.py` operates only on existing protected inbox records. A genuinely new typed
settlement can be held while the exact parent is reserved, using a frozen parent pin for event validation only.
No native attempt is allowed against that ended endpoint. Activation migrates only fixed, unattempted pending
notices, preserving delivery/event/content/sender/attribution/expiry and appending lineage proof. Ordinary,
request-routing, claimed, inserted, unknown or already-attempted input is excluded. Ordinary owner handover
explicitly excludes typed notices so the two authority paths cannot race each other.

Each historical source/target pin must match every hop's before pin and end at its after pin. An unrelated
session/epoch/provider change cannot turn old fixed intent into new-conversation input. Continuation consumes a
protected one-shot arm marker and takes a fresh observation baseline; it never replays a snapshot transition.
Explicit rearm or event-gap rebaseline changes the token. Stable per-agent Off (including before pane rebind),
notifier declaration revisions, current pause and original expiry still win. No continuation opens a gate.

## Failure and bounds

Known no-effect rejection can release only its exact source reservation. Stop/spawn/witness uncertainty remains
held for inspection, with native, notice, inbox and pane outcomes reported separately. Timeout, disappearance and
launcher loss are not success or permission to replay. Uncertain operational commits are not repaired by guessed
native effects.

Initial future-growth funding is128 KiB/16 records per reservation, including at most two fixed-notice allowances;
normal domain quota remains the limit. At most128 incident slots and128 traversal steps are accepted; prospective
chain exhaustion refuses before stop. Funding is spent as records grow, not borrowed from an unrelated reserve.
History is not silently compacted into new authority. Cancelled/no-effect audit is limited to64 compact intent/
reservation records, with stable finalization order across reload/compaction. Old cancelled reservations provide
positive evidence to finalize their consumed intent; missing records and time do not. Evicted ids are no longer
inspectable and never permit replay. Active reservations drop their consumed receipt-version snapshot. The
existing notice sweep reclaims only positively retired, unreferenced leaf lineage and its final metadata, in
bounded batches. Live/downstream associations, receipt/retired fences, fixed-message references and overlapping
uncertain reservations retain metadata; no timeout or epoch transition releases authority. This provisional
protocol has one implementation, not a stable cross-runtime contract; Codex/Claude restart continuity remains
unsupported.

## Evidence

- `tests/test_coordination_restart_continuity.py`: real handler authority before operation-cache lookup, immutable
  original versions, exact source/role capture, owner/runtime checks, quota and prospective depth refusal,
  concurrent activation, immediate witness and retirement, fixed-event holding/migration, no attempted replay,
  current Off/rearm/declaration fences and unrelated session-reset denial. Reclamation controls run600 no-effect
  cancellations beyond the domain's lifetime record capacity, reload historical full rows/consumed intents,
  reclaim positively ended chains and preserve live associations, uncertain stops and each fixed-message reference.
- `tests/test_pi_restart_continuity.py`: real Pi/coordinator composition, post-stop/readback failures, immediate
  witness ACK loss, delayed explicit finish and protected recovery after Pi lifetime loss without native replay.
- `tests/test_pi_restart_legacy_notice_composition.py`: actual Pi/admission/coordinator composition for both legacy
  routes, exact original receipt preservation, honest stop actor, authorization-before-arm and ticket refresh,
  physical-cut revocation carrying nothing, compact no-effect recovery and non-replaying unplaced recovery.
- `tests/test_notice_restart_pipeline.py`: actual notifier/coordinator live transition, held parent, one preserved
  fixed intent, fresh successor baseline and exactly one native send.
- `tests/test_agent_notices_auto.py`, `test_agent_restart.py`, `test_agent_restart_inbox.py`: stable Off before
  rebind, held-parent cursor/queue, owner authorization/cancellation race and ordinary/typed handover separation.

Final clean-pin gate and private-scan receipts are reported outside tracked source; pending review is not release.
