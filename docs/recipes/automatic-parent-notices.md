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

1. Keep the returned resource id (for example `r2`) and check `finish_notice.state:"armed"` / `recipient:"caller"`. If inspection is needed, read once: `vqro run agent-notices.status '{"agent":"r2"}'`.
2. **End your own turn.** When the child settles, the notice is delivered to you as
   a new message, which starts your next turn. It is delivered only while **you** are
   idle: if you are busy at that moment (including a tool call that sleeps or polls),
   it is skipped, not queued (**notice skipped: parent busy**).
3. On the notice, read the child's actual result: its explicit report (see the
   [return-report recipe](assigned-work-report.md)) or its conversation. The notice
   says only **settled**; it never asserts that the work is complete or correct.

If a notice may have been skipped (you were busy) or was never armed, inspect
`agent-notices.status` and your inbox (`vqro run coordination.inbox.list
'{"target":"<your id>"}'`, read-only; see the
[identity/inbox recipe](agent-identity-inbox.md)) once, rather than polling.

To inspect, substitute the observed source id:

```sh
vqro run agent-notices.status '{"agent":"r2"}'
```

With an existing protected receipt, the original initiator or owner can explicitly rebaseline via `vqro run agent-notices.setup '{"resource":"r2"}'`; Off remains Off and history is not replayed. Without that receipt, setup is not a repair/adoption authority and fails closed; a completed partial launch is not replayed by finish_launch.

A launch or receipt timeout is unknown. Preserve/inspect the original operation,
never repeat the spawn or registration to discover what happened. A not-set-up
notice does not invalidate an already observed launch. Continue requiring an
[explicit return report and nonce-bearing parent ACK](assigned-work-report.md).
