# Codex reboot restore and bounded history

Follow-up #167 restores a transport-safe native item-page tail; see
[codex-history-tail.md](codex-history-tail.md). The no-history fallback below
records the earlier paused-agent release and its safety correction.

`codex.restore {view, record}` validates the supplied record against
`doc/agent-restore/views/<view>`. It starts one bridge on the recorded backend,
using the configured runtime and recorded named-account revision/reference (or
normal shared login). Existing account environment and native login binding are
reused. The cutover launch mutex still serializes shared-login changes; reboot
restore does not enter or weaken account-cutover admission.

The shared restore pass owns the durable no-replay claim, runtime/session
reservation, bounded startup concurrency, and final `agents.bind` into the
original view. The launcher also refuses a live original host/session and never
retries its own uncertain spawn. A native exact-session result must be observed;
model/effort, when recorded, must match native readback. Unknown outcomes retain
the endpoint for recovery and return `could_not_resume`, not a fresh session.

Delivery is default closed for the new endpoint: `coordination_engine.py` starts
with an empty live permits set; only explicit scope resume admits an endpoint.
The launcher invokes no scope resume, send, prompt, or native turn operation.
Native session resume restores context, not an interrupted turn.

## History safety correction (platform review, 2026-11-30)

Native resume now sets `excludeTurns:true`. The previous full `thread/read`
history response could exceed the native Peer's existing 1 MiB record cap and
close the resumed connection BEFORE projection limits applied. No global cap is
raised, and no after-decode truncation is used as a safety claim.

Codex 0.170's pinned public schema has count pagination, not a byte-bounded content
read. `ClientRequest.json:5956` (`ThreadItemsListParams`) supplies `limit` and
optional output deferral for successful command/MCP output only. It does not
bound message text. `schema/v2/ThreadItemsListResponse.json:1151` describes native
assistant text as a plain string without a byte/length bound. Turns `summary`
still uses the same unrestricted `ThreadItem` schema; `notLoaded` explicitly
omits items (`schema/v2/ThreadTurnsListResponse.json:2309`). Paths are relative to
the pinned Codex 0.170.0 generated public app-server schema.

Even `notLoaded` is unsafe: `Turn.error.message` and `additionalDetails` have no
length bounds (`schema/v2/ThreadTurnsListResponse.json:2272-2301`). The initially
proposed metadata precheck was rejected by review for this reason.

The release therefore uses the owner-approved conservative fallback: metadata-only
resume with `excludeTurns:true`, **no history/turns/items read at all**, and the
unconditional notice **Earlier messages are not shown after a restart.** Empty
and small histories get the same notice; there is no claim about actual size.
No conversation content is fetched, no native transcript file is read, and the
agent remains connected/idle behind the unchanged closed coordination gate.
A future per-request bounded discard mechanism may enable safe historical tails;
the existing projection helper is not called by this restore path.

`tests/codex_resume_history_bounds.rs` uses the real production-limited Peer and
a server-side legal 1024-small-item history exceeding 1 MiB. Before the fix the
actual full response disconnected the Peer (RED); after the fix it is never
requested, later RPC succeeds, the idle state and notice are published, and there
is no turn/start or turn/steer (GREEN). The fixture also supplies a legal >1 MiB
`notLoaded` historical turn error if a metadata precheck is issued: the previous
metadata-precheck commit fails with actual disconnected RPC, while the corrected
path issues neither content nor metadata history reads.

## Evidence and qualification (2026-11-30)

- Fake launcher tests: `tests/test_codex_restore.py` cover durable-record mismatch,
  backend absence, credential revision, existing session, uncertain launch
  no-replay, and exact native resume without a prompt or gate-opening call.
- Rust historical projection test: `resume_history_is_bounded_historical_and_uses_live_item_identity`.
- Native empty-profile smoke used only the test Codex 0.170.0 executable, an empty
  private HOME/CODEX_HOME, private core/hc, and its own empty session. Native
  `thread/start` succeeded, but the ONE `thread/resume` refused with `no rollout
  found for thread id`: an empty session had no saved rollout. Zero `turn/start`
  or `turn/steer`; private services stopped and scratch homes removed.
- Therefore **real saved-conversation resume is unverified**. No daily login,
  credential, or native transcript file was opened; no login fallback or model
  call was attempted. This smoke evidenced honest refusal/fallback only.
- Private synthetic-fixture evidence is retained outside the repository; no machine-specific evidence path is part of this contract.
  The initial harness stopped before resume because shared record capture used
  the pre-initialization resource row; the shared-launch owner was notified.
