# Automatic parent settlement observations

Human decision, 18 December 2026 (relay-81; supersedes the earlier owner-grant/Allow proposal):
any agent can receive a notice back from an agent it started. No general grant row
or Allow click is created or needed.

**The notifier may report a child's settled notice only to the agent that launched it, as named by a protected launch receipt written by the launch itself; it creates no messaging permission.**

- Launch normally through a supported bundled launcher. The actual authenticated
  initiator becomes the recipient, not a supplied parent argument. Protected
  coordination receipts, not editable restore/membership hints, authorize it.
- **Notify parent when idle** defaults on in the agent pane menu and Agent settings.
  Off persists. The status line is armed / not set up: reason / off / skipped.
- An agent launcher gets a low-priority start inbox observation. Direct owner
  launches use the existing workspace notice **visible in every open window,
  not private**. Scope gates still apply to inbox delivery; no automatic reopen.
- Text says **settled**, observed state/reason and evidence references. It says
  **work completion not asserted**. Idle, native end, admission and a notice are
  not an explicit result report or a parent ACK.
- Busy/pending observations are skipped, never retried. Recovery is a logged new
  watermark, never missed-notice replay. A replacement incarnation needs an actual
  new trusted launch receipt, not a copied/rebound document.
- Pi RPC first. Claude/Codex settled observations are explicitly unsupported.
  Autonomous restore with no evidenced agent/owner initiator cannot borrow one;
  it reports **not set up after restore: no launch evidence for <agent>**. This is
  a known limit; a protected restore-receipt chain remains a separate decision.
  Same-incarnation restart/session/epoch changes still re-arm with a fresh baseline.
  See [qualification and limits](../../extensions/agent-notices.md).

## Waiting for an agent you started (instead of polling)

From an existing protected Pi RPC agent, launch a subagent **from its tool** with:

```sh
vqro run pi.new '{"runtime":"<configured runtime>","account":"normal","notify_parent":true}'
```

Use the configured runtime name, not this placeholder. This is the single required-notice path: it refuses before spawning when the caller has no unique supported protected binding or notices are currently unavailable. No supplied parent, environment resource ID, new grant or Allow click establishes that binding. Missing `VQRO_AGENT` is normal for an RPC agent's tools; `agents.context` exposes the same evidence in `notice_binding`. A legacy/unbound caller must get a supported calling-agent launch from the owner, not set a marker to impersonate a parent. Native-TUI/Tier-1 parents are not currently qualified.

Omitting the flag keeps best effort, not a promise. A partial reply preserves the observed child/host and says whether a finish notice is armed, not armed, or unconfirmed. Read `finish_notice`, not `setup_confirmed` alone: an armed notice can coexist with incomplete request-route configuration. Required notice failure **after spawn** reports the existing child in error `data.result`; do not launch it again. A service/identity race cannot be made atomic with backend spawn.

You do not need commit-message prefixes, marker files or a polling loop:

1. Keep the returned child resource id (for example `r2`) and check `finish_notice.state:"armed"` / `recipient:"caller"`, **and** `finish_notice.delivery_gate.state`. Read once if needed: `vqro run agent-notices.status '{"agent":"r2"}'`.
2. Inspect the independent `finish_notice.notice_permission`. `notify_parent:true` also requests only this child's typed RPC finish notice; `eligible` may admit that exact observation while general delivery stays **paused** and ordinary messages stay held. This is not arrival or a future guarantee. If the permission is blocked/unavailable, ask the owner to inspect/resume the observed parent scope using the steps below. Arming alone never opens it; new agents start closed, even after an earlier workspace resume. Explicit owner pause always overrides the requested pair.
3. **End your own turn.** When the child settles, the notice is delivered to you as
   a new message, which starts your next turn. It is delivered only while **you** are
   idle: if you are busy at that moment (including a tool call that sleeps or polls),
   it is skipped, not queued (**notice skipped: parent busy**).
4. On the notice, read the child's actual result: its explicit report (see the
   [return-report recipe](assigned-work-report.md)) or its conversation. The notice
   says only **settled**; it never asserts that the work is complete or correct.

### Owner-controlled delivery resume

An armed result with `delivery_gate.state:"paused"` and no effective typed-pair permission says **finish notice armed but delivery is paused** and supplies a read-only scope-inspection `next.argv`. It does not automatically resume, add a grant or replay setup. With the observed parent `r1` (replace it with the actual protected parent id), the owner first reads:

```sh
vqro run coordination.inbox.window '{}'
vqro run coordination.scope '{"action":"inspect","scope":"agent:r1"}'
```

Verify that the preview selects that parent. Then use the returned window epoch and **all three fresh preview `expect` fields**, replacing the placeholder strings and `0` below:

```sh
vqro run coordination.scope '{"op":"<window epoch>:resume-parent","action":"resume","scope":"agent:r1","expect":{"control_epoch":"<preview control_epoch>","control_revision":0,"membership_revision":"<preview membership_revision>"}}'
```

A stale preview refuses rather than changing another scope. Only the owner or an already-authorized scope controller can do this. An open gate is still not a delivery promise: Off, identity changes, busy parents and expiry remain applicable. Status refreshes the current gate read-only; launch replies and archived finishes retain their launch-time observation.

If a notice may have been skipped (you were busy), held by a paused gate, or was never armed, inspect
`agent-notices.status` and your inbox (`vqro run coordination.inbox.list
'{"target":"<your id>"}'`, read-only; see the
[identity/inbox recipe](agent-identity-inbox.md)) once, rather than polling.

To inspect, substitute the observed source id:

```sh
vqro run agent-notices.status '{"agent":"r2"}'
```

With an existing protected receipt, the original initiator or owner can explicitly rebaseline via `vqro run agent-notices.setup '{"resource":"r2"}'`; Off remains Off and history is not replayed. Without that receipt, setup is not a repair/adoption authority and fails closed; a completed partial launch is not replayed by finish_launch.

For a Pi child whose original registration was never attempted or definitively refused, finish the **original observed host**, then explicitly run `vqro run pi.repair_launch_notices '{"host":"r10"}'` with its actual host. Only the original initiator or owner may do so, and only while the original manager retains its private trusted physical parent/child/spawn provenance. Missing, evicted, restarted, old, ambiguous or uncertain provenance refuses; do not reconstruct it from environment, saved rows or transcripts, and never launch again as repair. Attempted original writes require exact protected original-principal operation evidence; unknown/lost outcomes remain inspection-only unless their exact protected receipt exists. The repair restores only the original relation/current baseline, respects Off and is consumed before dispatch; uncertain writes/baselines are not retried. **It never reconstructs A2 typed-pair permission.** Repaired notices follow the general gate: use the explicit owner inspect/resume steps above. Inspect `agent-notices.status` for current ARM and gate evidence; a repaired relation alone does not imply arrival.

A launch or receipt timeout is unknown. Preserve/inspect the original operation,
never repeat the spawn or registration to discover what happened. A not-set-up
notice does not invalidate an already observed launch. Continue requiring an
[explicit return report and nonce-bearing parent ACK](assigned-work-report.md).
