# Managed agent restore and delayed reconnection

## Failure and reproduced boundary

A new core epoch does not mean that every agent bridge has re-registered. Shell
`restore.pass.done` is not an all-runtime inventory barrier: shell restore excludes
agent panes from its pending count. Coordination readiness likewise does not prove
that an old native process ended.

The previous managed restore planner considered an absent SDK resource a candidate.
Pi's restore handler already refused a freshly observed live original host, but it
could see neither source nor host while the backend was connected and still sending
its initial, non-final inventory. Its connected backend could accept a spawn before
that authoritative inventory completed. Thus a late original bridge could be
resumed twice on the same native session.

The opt-in `tests/agent_restore_reconnect_e2e.py` reproduces this with an actual
scratch core and production bridge, a persistent exec-fake backend, and synthetic
JSONL native programs. It never starts real Pi, a model, a real backend or a live
service. It stops only its owned original bridge to delay registration and holds a
backend non-final inventory on a fixture marker. On the original source, a second
bridge/native process appeared and the operational receipt reported
`confirmed_restore` with “paused for restart; pause could not be recorded”. Releasing
the barriers brought the original bridge back too, with the same synthetic session.
The fixed source keeps one original bridge/native process and sends no input.

## Eligibility, not elapsed-time proof

`managed_restart_state` is an extension policy over public facts. The initial
provider-inventory readiness marker is clarified/fixed below; the restore rule
itself is unchanged. It uses a fresh snapshot in the selected core epoch:

- A fresh live original agent is observed, not a restore permission.
- An original host that is live, unavailable, stale, from a different provider
  generation, or otherwise unproven defers managed native restore.
- A missing host is end evidence only after the recorded backend positively reports
  connected, synced, a current generation, and successful identity persistence.
- A fresh finished original host with an existing restart reason retains the
  automatic restore path. An explicit user exit does not become automatic restore.
- Missing/malformed snapshots and missing or non-backend provider facts remain
  unknown. A timer never proves absence or exit. Permanently unobservable execution
  can remain deferred indefinitely; existing recovery controls remain available.

The first check precedes the presentation/native-attempt claim; the second is at
the immediate native-dispatch boundary. Both preserve the existing epoch, binding,
account, configuration, principal, reservation and no-replay guards. Fresh claim
comparison prevents either a positive inventory or a readiness deferral from
replacing an intervening UNKNOWN. Known not-submitted readiness waits use the
existing serialized, capped-backoff retry mechanism; dispatched/unknown native work
is never placed in a new executable queue or automatically retried.

A fresh `resource.list == []` also cannot clear the original-reconnect presentation
fence by itself. Clearing it now needs the same authoritative end evidence (or an
explicit fresh original endpoint end). Matching readback remains presentation
recovery, not native admission. Existing owner reopen custody remains unchanged.

This is sampled point-in-time backend evidence, not a global saved-file writer
lease or a continuous cross-layer transaction. It does not invent native exit,
stop a backend-owned process, reopen coordination gates, or replay input.

## Same-epoch extension replacement

A settled observation-only plan has no native receipt/mapping work to recover.
Reconciliation returns without a launch worker for that plan (including an empty
plan); it does not turn `source_observed` into a pause card. Completed/UNKNOWN
native receipts retain their existing recovery/hold paths. In the normal current
epoch, a live source fails `restart_candidate`, the persisted plan stays in that
epoch, and there are zero pending deferred views. Restarting the policy extension
is not a new core epoch or permission to repeat native work.

The first fresh `observed` or `ended` result also settles a neutral marker when no
prior deferred row exists. Fresh protected claim, epoch, record/source/version and
binding cuts prevent replacing an intervening UNKNOWN or a human retarget. This
stops a missing-row plan entry from remaining pending and re-snapshotting forever;
it creates no card, rebind, native submission or input.

The opt-in harness's `--restart-extension` control adds a second distinct live
synthetic agent after reconnect recovery. In a separate no-core-restart phase it
replaces the enabled Python launcher/presenter/restore extension generations
(`pi`, `agents`, `agent-restore`) through their declarations. It checks the same
core/plan epoch, zero pending views and restart candidates, no confirmed native
restore, unchanged two-spawn count, original bridge PID/birth pairs alive, and no
spurious publication pause. Other affected but disabled extensions are not enabled
by the real extension-only installer; declarations preserve their existing state.

## Initial inventory adoption and upgrade evidence

For a new provider registration/generation, core now sets `synced:true` only after
its first complete inventory has been adopted and all reported resources are
visible. The previous prepare-time flag could escape during off-lock identity IO.
The held-writer conformance tests cover both first registration and a replacement
generation. Existing per-reference readiness checks remain useful fixture checks;
the old assertion that the public flag intentionally preceded adoption is inverted.

The flag stays true during later updates/resyncs: it is not a new continuous or
atomic inventory barrier. This explicit sticky-resync limit remains a residual;
restore's current host-generation/staleness and identity checks are not weakened.
This core change requires a full install; bridge error/lifetime policy is unchanged.

Upgrade health failure evidence now retains bounded scalar provider sync/identity,
original source and host state/exit/generation, protected pass/attempt rows, and a
clearly labelled candidate-snapshot classification. The snapshot and protected reads
are not one atomic observation. Successful and failed health phases record observed
backend-sync, original-availability and composer timing in the receipt. Native
payloads/argv are excluded; existing byte/time caps remain. These observations can
distinguish a genuinely withheld/ended source from a slow publication, rather than
inferring inventory deferral from a missing composer or a separate fresh-root pass.

## Bridge behavior and limits of the incident evidence

`vqro-bridge-pi` normally reconnects indefinitely on local transport
unavailable/timeout: jitter starts at 125–250 ms and caps at 15–30 seconds; a healthy
30-second connection resets the failure counter. Idle and a core epoch change are
not exit conditions. Native exit, explicit configured stdin lifetime end, and a
definitive registration/setup refusal can end it. Remote unavailable/timeout are
definitive at the relay-169 base (apart from its safe-mode/durability exceptions).
An installed-bridge/private-wire/synthetic-native probe confirmed this separate
exit condition; the core can return remote unavailable while shutting down.

The controlled delayed-source/incomplete-backend-inventory race is reproduced. It
is **not** a forensic proof of why the two particular live bridges ended or became
absent. Their individual reconnect phase, load and possible registration refusal
remain unproven; idle is not a special case in the reconnect implementation. This
patch changes restore admission, not bridge error classification or native lifetime.

## Integration boundary

Ship the minimal reviewed safety change on live main first. Relay-149 change 1's
uncommitted canonical restore rework also retains absence-based eligibility; its
owner ports this lifecycle guard to the canonical planning/pre-effect admission
path. Do not replace canonical DTO/reservation/ACK semantics with legacy writes or
reset any UNKNOWN to fit the new evidence. No new ledger or schema is required.

Focused tests cover unsynced/disconnected/failed-identity backends, live and stale
hosts, delayed original return, later positive end, no replay, both submission
cuts, UNKNOWN/epoch races, and handback clear ACKs. Existing positive restore
fixtures now explicitly model both old source and host ending in authoritative
backend inventory; a missing agent alone is no longer used as reboot proof.

## Relay-170: native continuity and first-inventory recovery

The Pi bridge now retries remote unavailable/timeout and hard identity `io` without
ending its native process. Genuine authorization/protocol refusals remain fatal.
It retains a rotated credential from an adopted `durability_unconfirmed` registration
receipt without logging it. Reconnect observes `get_state` with a three-second budget
and compares native boot/session/epoch/file identity before registering current facts;
unknown/pending/changing identity defers rather than publishing an old pin. This is
read-only observation, never native session recreation or input replay. Existing guard
latches and Pi-owned queues are not cleared. One plain warning after three unsuccessful
connection attempts keeps the outage visible; backoff remains capped, and recovery is
reported. There is no retry-count native kill or invented backend lifetime guarantee.

Core keeps only a private `(source, generation)` first-final intent. After validation
and admission it can reconstruct complete initial retry material from retained pending
facts plus the already-adopted current-generation prefix. It does not retain/replay a
second stale snapshot body: later positive replacements/removals remain effective.
An empty first-final retries its authoritative identity tombstones even with no pending
rows. Both ordered and synchronous recovery use this mechanism; reservations remain
charged until adoption. Non-final-only material and prior registrations cannot mark
ready. The public flag still stays true during later updates/resyncs, and adopted
uncertain durability is still reported separately. Concurrent prepared finals evaluate
the readiness transition at adoption rather than each emitting a duplicate transition.

RED-first coverage lives in `core_initial_sync_tests.rs`, `identity_commit_tests.rs`,
and `tests/pi_core_reconnect.rs`. The latter uses production bridge images with a
synthetic native: deterministic wire unavailability/timeout/io/credential-rotation and
genuine-refusal controls, plus actual private Core first-sync IO and Core stop/start.
It checks a single native spawn/PID/birth and stable native session/epoch, a different
Core epoch, current facts and zero native input/mutation replay. These are not real-Pi
or live-install claims; real-runtime admission and coordinator release gates remain
separate. Original incident causation above remains unproven.

This is a **full install**, effective only for subsequently started bridges. Old bridges
still run old fatal-error policy during that first cutover. The coordinator owns idle
checks, stopped-agent and duplicate checks, and the human-approved guarded restart round;
nothing automatically resumes an unknown or still-live original.
