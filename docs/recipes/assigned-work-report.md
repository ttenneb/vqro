# Assigned work: explicit return report and ACK

A worker's final text in its own pane is **not a report to its parent**. Idle is not
completion. Every role (including helper) must send an explicit return message through
public primitives and obtain a parent ACK. `reports_to` is membership only: it sends no
message and grants no right. `inbox.report` is consumer delivery evidence, **not** this
work report. [Automatic parent settlement observations](automatic-parent-notices.md) supplement this recipe;
they never replace the explicit report/ACK and create no core completion inference.

## Required assignment brief

Before assigning work, the parent supplies:

- Exact parent and worker resources, incarnations, native sessions and independently
  qualified tool principals. Follow [identity/inbox inspection](agent-identity-inbox.md).
- Approved scope, effects, artifact directory and a concrete local-time next-update due-by.
- A per-assignment nonce and exact report recipient, with a contemporaneous friction-log
  path. Log time, command/error/receipt, expected vs actual, workaround, severity and
  observed version/session; distinguish observation from guess, never record secrets.
- Explicit instruction: **ACK the assignment; send results/blockers/decision requests
  to the parent through `coordination.inbox.send`, citing the assignment nonce, artifact
  paths, verification, remaining risks and estimate vs actual; obtain a nonce-bearing
  parent ACK. Do not merely summarize in your own pane.** Report partial/blocked work
  honestly, never claim completion from an accepted send. Check repository status before
  citing a commit; artifacts must actually be included or explicitly outside the commit.

The owner provisions exact reciprocal `send:start` grants (plus `send:boundary` only
if the exercise needs a busy correction), membership and open gates. Example grant
values are `{who:"p:worker",can:["send:start"],on:"agent:r1"}` and
`{who:"p:lead",can:["send:start"],on:"agent:r2"}`; these are configuration examples,
**not permission for the worker to edit grants**. Membership never substitutes for them.
Neither broad grants nor owner borrowing is an acceptable workaround.

## Worker sends once, then inspects

These are checked examples, **not commands to run unchanged against a live session**.
Substitute the observed parent `r1` / incarnation `i1` / native session `s1`, your
assignment nonce, actual evidence paths and result. Obtain the current operation window
and replace `WINDOW` with its `epoch`. Every new mutation needs its own current-window
`op`; send also needs its own `submission`. Keep the exact sent arguments and reply.
Use a unique suffix per assignment, not the example's reusable `report` suffix.

```sh
vqro run coordination.inbox.window '{}'
vqro run coordination.inbox.send '{"op":"WINDOW:report","submission":"WINDOW:report","to":{"agent":"r1","incarnation":"i1","session":"s1"},"mode":"start","priority":"low","content":[{"type":"text","text":"REPORT report-nonce: finding with file:line; evidence NOTES.md; friction FRICTION.md; verified checks; remaining risks; estimate versus actual."}]}'
vqro run coordination.inbox.get '{"delivery":"d:report"}'
vqro run coordination.inbox.op '{"op":"WINDOW:report"}'
vqro run coordination.inbox.list '{"target":"r1"}'
```

Replace `d:report` with the returned `delivery`. For `op` lookup use the *original*
op, even if the window later rotates. `get` supplies record `revision`; inspect `from`,
pinned `to`, `state`, `reason`, `attempt`, initial `result.native.stage` and later
`result.receipt.stage` typed observations. `list` is paged;
pass `page: <next>` with the same target. A stale read cut can be read afresh, never
used as a reason to repeat a send.

This recipe deliberately chooses inbox **`start`**, not direct `agents.send start`:
the coordination extension holds it while a busy target declares `start.busy=reject`,
then makes its first attempt when eligible. A paused/blocked target stays visibly held;
ask the owner/parent to inspect, do not reopen gates yourself. No automatic
start → settle fallback, interrupt, terminal typing or input replay. `settle` is a
separate explicit choice with the target's declared trigger/idle semantics, not a retry.
A busy-boundary correction needs declared support, an exact grant and finite expiry.

### A correction only while still pending

On `pending_exists`, inspect the deliveries in the refusal. Update your own **same**
waiting report, rather than create a duplicate. `send_new:true` is for genuinely separate
intent only. Replace `REPORT_REV` below with the **integer** revision just read from
`get` (the placeholder string is intentionally not a valid revision):

```sh
vqro run coordination.inbox.edit '{"op":"WINDOW:report-edit","delivery":"d:report","expect":"REPORT_REV","content":[{"type":"text","text":"REPORT report-nonce: corrected finding with file:line; evidence NOTES.md; friction FRICTION.md; verified checks; remaining risks; estimate versus actual."}]}'
```

`edit` only works before claim; conflict means inspect the current revision, and
`too_late` means it may already be dispatched. Do not silently send the correction again.
A timeout, disconnect, `unknown` operation or indeterminate result is **not** "did not
happen". Save evidence, inspect the original op/delivery and escalate to the parent.
Do not reissue a send just to discover its outcome. No uncertainty or restart authorizes
resending input. `inbox.take`/`inbox.report` belong to qualified native pull consumers;
workers use non-consuming get/list here.

## Parent ACKs the actual report

The parent checks sender principal/resource and assignment nonce, reads the cited
artifacts and sends an application-level ACK referencing the exact report delivery.
Replace the worker endpoint/session below with its qualified `r2` / `i2` / `s2`, use
the parent's own fresh operation window, and replace `d:report` with the observed report.
An ACK can say received/needs work; it does not have to assert task completion.

```sh
vqro run coordination.inbox.window '{}'
vqro run coordination.inbox.send '{"op":"WINDOW:ack","submission":"WINDOW:ack","to":{"agent":"r2","incarnation":"i2","session":"s2"},"mode":"start","priority":"low","reply_to":"d:report","content":[{"type":"text","text":"ACK report-nonce: report received; evidence checked; disposition recorded by parent."}]}'
vqro run coordination.inbox.get '{"delivery":"d:ack"}'
```

Replace `d:ack` with the ACK send's returned delivery. The worker confirms the actual
parent-authored nonce-bearing ACK in its conversation/inbox and records its time and
references. `accepted`, `admitted`, `queued`, `inserted` and even `read` are delivery
evidence, not this semantic ACK or work completion. A stored ACK waiting behind a
paused gate is not arrival. Before the trial assignment, demonstrate actual two-way
nonce → ACK while idle and busy, with correct tool hello identity and typed receipts.
A missing ACK at the brief's agreed checkpoint is one inspection/escalation, not timer
polling, repeated resends, or automatic completion. The parent owns disposition.

## Checked scope of this recipe

`tests/test_agent_inbox_recipe.py` executes these literal command examples with
epoch/delivery/revision substitutions against the public coordination handlers in a
private in-memory fixture. It checks exact grants, admission-time sender, pending
edit, original-op lookup, report/ACK linking and one dispatch per message. A paused
record is explicitly not counted as native arrival. The fixture's native receipt is
`admitted`: it proves neither a model turn nor semantic report reading. This is not an
installed/native runtime qualification; the approved trial preflight must capture
real two-way ACKs, current image/config/session and friction evidence before basic work.

Source contracts: [coordination §5](../spec/coordination-v0.md#5-inbox),
[agent delivery modes/receipts](../spec/agent-v0.md), and
`extensions/coordination.py` / `extensions/coordination_engine.py`.
