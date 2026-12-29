# Agent identity, delivery modes and inbox inspection

Use only the endpoint and principal supplied by your approved launcher. Do not borrow
an owner's principal, guess from a pane/PID/cwd, or set a principal merely to make a
command succeed. These are cooperative attribution mechanisms, not authentication of
personhood. **Stop new assignments if identity is unknown, inherited owner, or ambiguous.**

## What proves who you are

```sh
vqro run agents.context '{}'
```

This read-only extension command returns the SDK callback's **invoker** identity
(`principal`, `actor`, `initiator`, `actual_author`), not the extension's own hello.
These are the core-bound hello fields forwarded by `command.invoke`. It joins one
`workspace.snapshot` to all resources with an explicit matching principal, their
views, and every layout occurrence. `binding` and `location` are `unique`,
`ambiguous` or `unknown`; paths are JSON key/index paths within the layout value
(for example `["tabs",0,"node"]`), with layout entry versions. Several locations
are not several identities. Resource sessions/incarnations are reported facts, not
inferred from `PI_SESSION_ID`. The observation has core epoch/sequence and query
time; native binding age is null (unknown), not the age of the query. No identity
is inferred from args, environment or placement. `qualification` stays unknown:
compare the session/incarnation with your approved launcher receipt, especially
for owner inheritance, delegation or shared principals. No matches is not proof
that a resource does not exist. No command changes workspace state or input.
Results are bounded to 64 KiB, with global caps of 64 resources, 128 views and
256 locations. Each emitted parent's list reports its omitted count (`resources_more`,
`views_more`, `locations_more`) and `truncated: N more …`; omitted parents' descendants
are not expanded/counted. Multiplicity uses **all** matching resources/occurrences,
not just emitted rows, so truncation never creates a false `unique`. Sessions project
only their bounded opaque id; over-bound ids stay unknown, not shortened. Malformed
layout subtrees are skipped and counted in `observation.layout_parts_unknown`;
any potentially affected singular location remains unknown. Leaf extras are ignored
just as in core layout validation. Use the narrow reads below to inspect omitted facts;
there is no pagination/lease or automatic mutation/retry.
The checked example and defensive/bound tests are in `tests/test_agent_context.py`
(fake public core).

### Is this the same conversation after a restart?

`agents.context.continuity` can say **`same conversation, restarted`** only when the optional protected
`coordination.notice.parent` resolver confirms an ACTIVE current-core restart lineage against the current native
pin and exact receipt/role chain. It reports the predecessor/successor resource ids and an opaque lineage reference.
A changed resource or process is then not evidence of a duplicate conversation. Do not stop a peer merely because
its id or bridge changed. Missing, ambiguous, held, historical or changed-pin evidence remains unknown; a shared
session string, name, cwd or layout is not a substitute. The explanation is read-only, not a stop/resume grant,
and `qualification` of the generic snapshot associations above remains unknown.

Stop consent also is not authority: `agents.stop` requires the configured owner, uniquely evidenced self,
an exact coordination stop grant, or the protected direct launcher. A kill affecting a shared host requires
permission for all its served agents. Others receive a plain refusal before a popup/effect: ask its owner or
launcher to stop it. Confirmation never supplies missing permission; uncertain outcomes are never retried.

### Human owner: stop from the CLI

A bare CLI connection is **undeclared**, not automatically the owner. `--legacy-interaction` only selects
interactive consent; it supplies no authority. The default TUI explicitly binds the workspace owner instead.
An explicitly unbound Core client receives a copyable **POSIX-shell owner command** in the refusal's `next:`:
it looks up the current workspace owner through `vqro call workspace.get`, captures that value into
`VQRO_PRINCIPAL` without printing the raw value, and runs a confirmed `agents.stop` once. It requires `python3`.
Copy the command from the separate `next:` line, not the error headline or its `(not_authorized)` classification.
The extension uses the existing structured SDK refusal action; the CLI never executes that suggestion automatically.
Declared agent/other-principal or ambiguous callbacks only receive “ask its owner or launcher”; no borrowing command.
Unbound does **not** prove human: only the human deliberately acting as owner should use that command.

The same quiet lookup is available directly; replace only `rN` with the intended agent:

```sh
VQRO_PRINCIPAL="$(vqro call workspace.get '{"key":"doc/principals/owner"}' | python3 -c 'import json,sys;v=json.load(sys.stdin).get("value");assert isinstance(v,str) and v not in ("","undeclared","owner-unset");sys.stdout.write(v)')" vqro run agents.stop '{"resource":"rN","how":"auto","confirm":true}'
```

For inspect-first use, keep the same quiet lookup prefix but replace the final Stop command with
`vqro run agents.context '{}'`; check that its identity reports the owner as principal, actor and initiator.
The prefix selects owner attribution only for that deliberate invocation, not future commands. `auto` selects the currently declared graceful stop, or an unshared launcher-bound host kill; it never
escalates a refused graceful stop. Shared/uncertain host coverage needs the explicit Stop chooser in the UI.
No owner configured, an identity mismatch, refusal or unknown outcome means stop and inspect, not retry or
borrow another principal. These instructions are for the human owner, **not permission for an agent to copy
owner identity**; agents keep their approved launcher-supplied principal and ask their owner/launcher when denied.
The environment setting requests attribution; the Core-bound callback is the observation, not an authentication
credential or atomic permission lease. **This prevents mistakes by well-behaved agents; it is not a security
boundary against a process that deliberately borrows owner identity.** An unbound agent can also look like an
unbound client; tightening that residual belongs to plan-24, not this change.

For a direct SDK connection, retain its own hello; for narrow manual inspection:

```sh
vqro call hello '{}'
vqro call resource.list '{"kind":"agent"}'
vqro call workspace.snapshot '{}'
```

`hello.principal` / `actor` are the core's bound identity for **this connection**;
`actual_author` is its boot-qualified connection, and `epoch` qualifies the observation.
`you` is an author/display identifier, not an agent resource. The CLI opens a connection
per invocation: later calls have different authors but should bind the same configured
principal. For a persistent SDK connection retain its own hello reply instead. An
environment variable alone, including `VQRO_PRINCIPAL` or `PI_SESSION_ID`, is not proof.
Do not print host-context or supervision tokens.

Join that principal to **all** matching agent resources using `resource.principal` or
`resource.data.agent.principal`. Check the native session id and resource incarnation
against the launcher receipt; a session id alone is insufficient. Zero matches means
unknown; multiple matches mean ambiguous, not "pick the first". Record the observation's
epoch/time and recheck after reconnect or session changes. Native per-endpoint tool
binding must be qualified by the launcher; an owner-inheriting manually started agent
is not independently identified.

For location, inspect `workspace.snapshot.entries`: collect every `view/*` whose
`value.resource` matches each candidate; traverse **every** `layout/*` tree for those
view references (tabs use `tabs[].node`, splits use `children[]`). Keep all paths, not
one preferred workspace. A resource can have several views, and a view several layout
occurrences. `workspace/active` is shared navigation, not process ownership. Missing
binding/location/age evidence stays unknown. This is a read-only inspection recipe,
not an installed-image identity qualification. `agents.context` automates these joins
without elevating their evidence.

Source: `src/server.rs` (`hello`, `resource.list`, command callback),
`extensions/vqro_ext.py` (`Vqro._call`, `Extension.caller`),
[core protocol AS6](../spec/core-protocol.md#connection-known-principals-as6).

## Which origin kind is shown

`agents.send` / the message composer use only core callback identity and resource facts:

1. An undelegated principal uniquely bound to an agent is `agent` (with that resource).
   This reports the observed resource/principal association, not who wrote the text.
2. With **no** agent binding, the workspace owner principal is `owner`: the configured
   owner acting, through **any** client. It proves neither an interactive UI nor a human.
   The transcript still renders that core-bound owner principal as **You**.
3. Everything else is `unknown`, including missing/shared bindings, non-owner unbound
   connections and delegated/forwarded ambiguous identities. An ambiguous owner/agent
   association is unknown, not owner. An owner with one agent binding is agent.

`agents.send` derives neither `human` nor `tool`. A CLI or unbound agent can declare
hello `client:"tui"`; the core records that diagnostic label without authenticating an
application. An exact actual-author join proves which connection declared a name,
**not** that the name is true. Client names, body fields, labels and `args.context`
cannot select a kind; no client-list lookup is needed. Core still binds principal,
actor and initiator independently. The owner snapshot can change after observation;
this classification is evidence at that observation, not an atomic core role proof.
Agent-principal facts and owner are copied together under the SDK cache lock; later
notification updates cannot invalidate that local snapshot. It is not a lease on
future ownership or an atomic check against the eventual native effect.

Coordination inbox separately preserves its admission-time sender and the extension's
later transport identity; inspect `from` and `origin.sender`, not just the transport
actor. Its existing non-agent callback classification is `tool`, an extension claim,
not a derived human/owner proof and not changed by this agents-command fix.

Source: `src/server.rs` (hello's separately resolved identity and caller-declared client
label), `extensions/vqro_ext.py:Extension.owner`, and
`extensions/agent_transcript.py:Names.sender` (owner principal renders You).
Classification and timing regression: `tests/test_agent_send_evidence.py` (fake core;
not a native runtime or installed-session certification).

## Canonical modes and evidence

Inspect the exact target's `data.agent.caps["agent.send"].modes`, not a provider-wide
upper bound. The UI shows friendly labels **beside** canonical wire values:

| Label | Mode | Meaning (only when declared) |
|---|---|---|
| Prompt | `start` | Start work; inspect `busy` (often `reject`). |
| Steer | `boundary` | Join current work at declared `point`; long tools may delay it. |
| Queue | `settle` | At declared `point`; Pi declares `would_stop`, **not** "after the whole run". |
| Admit | `admit` | Runtime ordering; admission alone does not say when it is read. |
| Interrupt and send | `preempt` | Native declaration only; never an automatic fallback. |

The picker, composer, queue preview and send notification preserve canonical names.
`agents.send` CLI/JSON results add `delivery_evidence` with `mode`, `label`, `trigger`
(the declaration's `point`), `idle`, `busy`, `receipt_stage`. Missing fields are null
(UI: unknown), not guessed policies. Native result/receipt fields remain unchanged.
For Pi, declared `settle.idle=start` starts when idle; always check this target's caps.
For agent/script callers, explicitly pass `mode:"auto"` to `agents.send`: this is the recommended
extension-level selector for evidenced idle `start`, otherwise only declared native `settle`.
Auto is not a native wire mode; explicit native modes never fall back. Omitted script mode still refuses.
If no native follow-up is declared, script Auto refuses instead of opening a chooser or inventing a local queue.
A definite synchronous refusal before admission is the caller's result, not a recipient Failed/Send again row.
Owner-typed composer failures retain their existing rows; admitted/unknown attempts retain their correlation.
There is no boundary ETA without native evidence.

`admitted` means placement unknown; `queued` means held by runtime; `inserted` means
in conversation; `handled` means no model turn. `read` means a model request containing
it completed normally, not attention, obedience or task completion. A send result is
only the current sample; observe later typed receipts through the inbox record below.

## Read your inbox without consuming it

Replace `r2` with your uniquely qualified resource; replace delivery/op placeholders
with the exact saved references. `coordination.*` is the public spelling (`coord.*` is
also registered). Reading never starts a turn by itself.

```sh
vqro run coordination.inbox.list '{"target":"r2"}'
vqro run coordination.inbox.get '{"delivery":"d:assignment"}'
vqro run coordination.inbox.op '{"op":"WINDOW:assignment"}'
```

`list` returns `items` and `next`; pass `page: <next>` with the same filter. A stale-cut
conflict means start that read again, not mutate/retry a send. `get` returns full record
and `revision` while retained; compact/archived/unknown results may be incomplete.
Inspect `from`, exact `to` (resource/incarnation/session), `state`, `reason`, `attempt`,
`result.native.stage` (compact initial receipt), later `result.receipt.stage` (typed
receipt observation), and `ordering_predecessor`. Unknown or missing evidence never
means "not delivered". `inbox.op` is principal-scoped lookup, not a replay or retry.

Do not call `inbox.take` as a casual read: it is a durable consumer claim tied to a
qualified native safe point and consumer incarnation. `inbox.report` reports that
claim's **delivery stage**, not an investigator's work report. See
[coordination §7](../spec/coordination-v0.md#7-pull-at-safe-points-p5) for consumer integration.
For assigned work, use the [explicit return-message/ACK recipe](assigned-work-report.md);
neither idle nor `reports_to` sends a report. Exact grants and open inbox gates must be provisioned by the owner.

## Qualification boundary

`tests/test_agent_send_evidence.py` checks classification/mode output with a fake core;
`tests/test_agent_inbox_recipe.py` checks these command examples against public extension
handlers. Neither makes model calls. Before real work, an approved private/installed
preflight must verify each tool's hello and session binding, reciprocal exact grants,
idle/busy nonce → ACK in both directions, correct sender and typed receipts. Record
op/submission/delivery ids and ACK times. Owner/unknown identity, uncertainty or missing
return message blocks new assignments; never silently change mode or resend.
