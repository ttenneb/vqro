# Codex reboot restore and bounded history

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

On native resume the bridge reads `thread/read {includeTurns:true}` once. It
projects up to 256 historical message/tool/reasoning items and 512 KiB of encoded
content, newest bounded tail first when choosing retention, chronological when
publishing. Native scoped item identities match later live observations. Existing
per-item and stream bounds still apply; older items may be omitted, with
a plain coverage notice. A failed history read is reported separately and does
not reinterpret an observed session resume as failed or replay anything.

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
