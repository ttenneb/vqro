# vqro agent integration contract, v0 (draft)

> **Status (2026-11-20): draft, partially implemented, unqualified** (D28). vqro is a working prototype, and fluid.
> Prototype results P2–P6 are folded in. Core primitives and Pi, Codex app-server and Claude Code integrations exist,
> with different declared capability subsets; this is not whole-contract qualification. Nothing is stable until
> Pi and the two genuinely different real runtimes (Codex app-server and Claude Code) pass Part A of
> `agent-v0-conformance.md`.

**Audience: adapter authors.** This contract says what an agent integration exposes to vqro: endpoint identity,
capabilities, facts, an item stream, send, interrupt and requests, honest evidence, optional modules and lifecycle
evidence. It says nothing about inboxes, grants, names, teams or pause: that is vqro's coordination standard
(`coordination-v0.md`), implemented by a default, replaceable extension on generic core primitives. An adapter only
needs this document.

It reuses `provider-v0.md` (facts, `resource.invoke` → `effect.invoke`, D10 outcomes, deadlines, credited streams) and
`core-protocol.md`, and needs generic core additions (§9). vqro reports what the layer below said and never
compensates (D10, D14). There are no per-protocol profiles; adapters are judged by conformance.

## Restart restore policy (extension; slice A)

`agent-restore` owns bounded transaction-written records at `doc/agent-restore/views/<view-id>`
(maximum 1024 records, 16 KiB each). Each contains runtime/configuration, native session reference
(Pi's observed history file plus id, Codex thread id, Claude session id), cwd, backend provider,
account binding (`account`, opaque credential `ref`, registry `revision`; null means shared login),
model/effort, title and endpoint principal. Pi launch records also carry the actual per-launch
`testing_enabled` selection. Under D31, the freshly read `extension/test-unit` enabled declaration is the
global switch: OFF wins for new launches and exact Restart/restore/Reopen, omitting testing assets/selectors
without rewriting saved intent; Details says “Testing is off; hooks not restored”. While ON, an original
`true` attempts hooks, `false` stays off, and legacy records without selection stay off with the existing
“testing hooks not restored: original setting unknown” notice. Account switches never inject testing hooks;
ON plus saved `true` reports “Testing hooks are not restored on an account switch”, retaining saved selection.
A current/global default never supplies another agent's missing setting. Records are written at launch, observed native
session-reference changes, and account/credential binding changes, not status/token/label churn.
Binding observations keep only public account identity/reference/revision fields. In-place
Codex/Claude switches with an unchanged session update the binding only when native reference
readback matches the registered reference; the recorded runtime configuration remains explicit.
Missing or mismatched binding/configuration sets `account_unknown`: both pass and direct runtime
restore commands refuse with “cannot resume: account binding unknown after a switch”, never
reinterpret a previously named account as shared login. A delayed first binding fact can confirm
already validated launcher metadata without guessing a new reference. Pi account-cutover launches
supply the validated target account and configuration to the same launch recorder. Agents launched before this change have no
restore record and are not retroactively inferred or adopted. Launch ancestry is not recorded.

After live `restore.pass.data` reports the current core epoch and `done:true` (or `enabled:false`),
recorded views with absent agents or explicit finished-by-restart evidence are restored on their
native sessions, idle, with delivery **paused (restart)**. This is D28's existing closed admission
gate with reason `restart`, not native suspension or a new runtime state enum. Coordination must
be ready in the current core epoch first: boot clears its permit set, and newly allocated endpoint
IDs are default-denied before the runtime starts. Neither restore pass nor runtime launcher opens
a gate. Pause/Unpause operation ids use the current public `coord.inbox.window` epoch prefix;
the scope preview's `control_epoch` is a distinct compare-and-set fence, not an operation window.
After launch, explicit `coord.scope pause` uses an owner-issued, visible and revocable
pause-only grant scoped to endpoints launched by this restore pass (never resume or other control).
Without that grant, the endpoint stays default-denied and the panel reports “paused for restart;
pause could not be recorded”. Unpause's normal scope resume can open such a default-denied
endpoint once normal resume authority and current resource/membership binding are present.
No input is replayed and no model call is made on start.

The pass reserves the protected original `resource:session` identity before dispatching
`<runtime>.restore {view,record}`. Runtime/configuration metadata cannot split that reservation and
cause another native launch, even when the first outcome is uncertain. Distinct source records naming
the same native session remain competing writers, not aliases. Launchers
validate the supplied record against its durable entry, return `resumed` with new resource/host
IDs or `could_not_resume` with a reason, and never silently switch account. Several recorded views of
that exact original agent are aliases, not new native work: after one confirmed restore, the pass uses
its existing protected identity receipt to bind every matching recorded alias to the same new endpoint,
without a second resume, pause or membership re-key. Matching requires protected original resource
plus session identity and a fresh live target observation; session id alone is never alias evidence.
Within one source/session group the actual launch record precedes partial adopted records, independent
of view name. An absent configuration/testing/account field is not a conflict: the rebound alias record
copies the canonical confirmed restore metadata, including that agent's own testing selection. Only
positive conflicting runtime or account identity/reference evidence refuses the alias and names the
view and conflicting field; it never authorizes a second launch. Account-registry revision churn alone
is not a different account. A newer public view binding or explicit publication hold wins;
missing/ambiguous identity evidence leaves that view's explicit reserved-session card in place. Each alias handoff is fenced before effect; an uncertain
bind is reported with that view's name and is not replayed after extension restart.
The generic extension
command `agents.bind {view,resource}` binds an existing agents-owned panel to a live agent without
opening a tab, changing layouts, launching, sending input or opening gates. Optional `expect`
compares the persisted view version and returns the committed `version`; a conflicting bind is
never silently retried. Optional `preconditions:[{key,expect}]` forwards the standard read-only
workspace version fences into that SAME binding transaction (for example, saved-record and owner
versions alongside the view CAS); non-list input refuses. These are workspace fences, not an atomic
coordination-domain gate guard. Its view entry keeps
`agent_binding:true` and the new `resource`; live content follows that resource's normal item stream.
`resource:null` suspends that view's agents publication and synchronously releases its live author;
it does not close the endpoint. This lets another extension publish safely. Rebinding resumes
publication; the replacing author must release its own live content BEFORE that bind.
Optional `notice_items` (at most four standard panel items / 4 KiB) adds per-bound-view notices
without another publisher or stream; rebinding with an empty list removes them. Notices are
preserved through refresh/restart and composed only into that view, not other agent aliases.
For a confirmed historical software-agent restart hold, or an already-open current-pass hold,
owner-only Unpause may release presentation without opening a gate, resuming or sending anything.
It requires the exact current live resource/native session/file, known account identity, the captured
paused binding, fresh authenticated owner and current-epoch OPEN scope; binding, saved record and
owner versions fence the UI write. Testing notices and historical native epochs/receipts are preserved.
After releasing it rechecks the gate: closed/unavailable restores the paused presentation through
same-resource CAS, never overwriting a later resource/owner binding. Recovery retains the ORIGINAL
caller/initiator, Core epoch and owner identity/version; a later owner cache never supplies new authority.
A failed bind also recovers the relinquished paused live author, even when its persisted flag stayed true.
If the final fresh cut already observes a later live binding, it preserves that binding and refuses paused
publication as refresh-unconfirmed rather than painting an old card over it.
This is NOT atomic: a concurrent pause can momentarily display the live pane. If compensation loses a CAS or authority, it reports
paused refresh unconfirmed, preserves the later writer and never automatically replays. Only UI-version
provenance is retained after a confirmed compensating hold. A successful handback reports
`pane_hold_released`, not a native resume. Ordinary confirmed current-pass restart Unpause retains its
existing messaging-admission policy; this UI-only recovery does not add permission to that path.
Agent list rows and every resource-pinned dialog action carry `selected_resource` equal to their
explicit `resource` argument, including downstream settings/model/account/customization choices,
send modes, request answers, Stop confirmation and pane/child/tool dialogs. The producer stamps
panel action structure, never literal option values or command argument data. A mismatched marker
is ignored. Inline current-pane controls carry no selection marker and resolve the current persisted
binding; historical Activity/Table and child navigation retain their displayed resource. View names
or differences between popup/origin ids never determine target authority.
The restore observer also adopts unrecorded, live bridge-hosted Pi, Codex and route-1
Claude agents in agents-owned `agents-*` panels, once a native session id is observed.
Tier-1 terminal agents are excluded. Runtime identity comes from the registered runtime
provider's software, never an agent name/title. An `adopted:true` record has the same observed
resource, host, session, cwd, provider, model, principal and account observation as a launch
record. Account binding requires the existing positive native-reference checks; missing or
conflicting evidence never becomes a guessed account. Creation is absent-key CAS only, so
extension restarts and concurrent launch recording cannot replace an existing record.
Configuration is adopted only when the host's literal `argv` after the bridge's `--` equals
exactly one configured runtime entry's `argv`; no basename or lone-entry inference is made.
Unknown/ambiguous settings still produce a record, but restart shows “restart settings unknown
for this adopted agent” without a native launch. The owner may explicitly choose a listed
configuration with `agent-restore.configure {view,configuration}`; that resumes paused through
the same guarded path, never Unpauses. Existing records and `reports_to` edges are untouched.
A failed launch-record write gets one bounded CAS-only retry using the same observations;
an uncertain reply is inspected first, never blindly overwritten. Continued failure keeps the
visible restart-record warning, and the adoption observer can cover it later. Spawn, native
session creation, route setup and input are never replayed by this retry.

The shared pass binds
the new agent into the SAME view. It captures the persisted binding/version before claim, card
and launch, checks it again before dispatch and completion, and atomically commits record plus
view with compare-and-set. A newer public bind wins: “this pane now shows another agent;
restore skipped”, without unbinding that agent, starting another restore, or touching its gate.
If a native launch was already in flight, it is not replayed or destructively undone; its result
cannot replace the newer presentation. The confirmed resumed agent is shown in a NEW paused
tab with “restored here: the original pane now shows another agent”, preserving access without
touching the human's current agent or gate. Records follow public binding changes using the bound
agent's existing restore metadata, or explicit unknown/unresumable metadata when none exists. Native account limits still apply; null account means shared
login. Another pane cannot resume a reserved session; its paused card names a working next step.
Unsupported/missing launchers show a paused recovery card, not an unimplemented fresh-agent action.
Refusals end with “— next: …”: close the card when no recovery applies. When exactly one live held
saved Pi matches that card's native session, the card offers **Restart this paused saved Pi as owner…**.
That action freshly authenticates the human owner before placing an unplaced existing view and opening
the existing owner-confirmed restart preview for that exact Pi; it never launches without confirmation.
A visible **Unpause** action is present in the restored agent's notice and pane menu. Only the
human workspace owner can invoke it, using the authenticated human caller's authority. It launches
nothing. Protected current-epoch confirmed old/new identity receipts authorize the restore extension's
use of generic `coord.membership.set action:rekey`, under an owner-issued `membership.rekey` grant
on each exact old source. Coordination verifies that narrow authority, live empty unique targets
and atomic membership revision/row CAS, not native restore receipts. Either restoration order
produces the same reporting tree; failed/unrestored reports and necessary shadow ancestors stay in
the old forest. No unrelated membership or project edit is overwritten. Missing authority or a
conflict leaves individual Unpause working, with the reporting re-key failure visible. An uncertain
re-key is inspected after extension restart, never blindly resent. Each identity pair is fenced
independently: growing batches never retry prior failed pairs or recreate a publicly removed mapping.

Unpause of any restored node selects only its linked **`reports_to` transitive subtree**, parent
first, never parents, siblings or `launched_by` children. It uses `coord.scope resume team:<new-id>`
with an explicit `only` subset and `available_only:true` (coordination-v0 §5.9). The subset contains
only confirmed restores whose native session and current binding still match, and whose gate is
still default-closed or closed by this pass's exact `restart` pause receipt. A newer human or
coordinator pause, even with the same reason text, stays closed and is reported skipped. Missing
or changed native state, unknown account binding and publication suspension also fail closed.
Without a linked reporting membership, the same checks apply to `agent:<new-id>` only. Outcomes
include accepted members and bounded per-agent skipped/failed-report reasons. Only accepted
members lose their notice/menu, and captured binding CAS preserves newer pane changes even after
accepted admission. No uncertain response is automatically retried; no input is resent. No Start fresh
action or command is registered while fresh launch is unimplemented. Runtime-native children remain
inside their runtime, not invented independently resumable vqro endpoints.

The fallback panel has stable metadata/content and action areas, showing title, runtime, cwd,
account and last session. Later history projection changes WHAT it shows, not its structure.
Pi may read its own published session file in a bounded read-only tail (approved exception);
it never fetches unbounded `get_messages`.
Pi custom messages with strictly boolean `display:true` retain their existing presentation: live `message`
entities (`role:"custom"`) and restored text-only `notice` entities. Either may carry optional `vqro_status`,
projected only from the extension's `details.vqro_status`: `{id, state}`. `id` is 1–64 ASCII characters from
`A-Z a-z 0-9 _ . -`; `state` is `out_of_date | unavailable | failed | ok`. The reconstructed object is at most
128 JSON-encoded bytes. Unknown keys are dropped; invalid/missing required fields silently omit the entire
status. All other custom `details` are discarded, including from live `native` metadata. Hidden/nonboolean-display
messages remain omitted. This is advisory extension-reported presentation data, not runtime state, delivery
acceptance, authorization or restart/settlement evidence. Consumers may use the newest retained `position` for
an `id` (`ok` clears an earlier condition); the bridge neither aggregates status nor infers missing history.
Codex resume excludes turns; after session/idle
publication an optional native descending item page projects at most 128 historical items / 512 KiB.
Its native-only, single-flight transport discards over-cap replies without decoding them; unavailable,
oversized or omitted history gets one short `notice` with `display_hint: "conversation_gap"`, with its diagnostic
under `native.reason` (no invented omitted count). Loading or complete history adds no status message. The caller wait is
bounded; an unresolved reply retains its admission tombstone until it drains, so native controls may
fail with `still loading earlier messages` at their own deadline. Process-level Stop bypasses this gate.
Native peers without this optional discard support retain the earlier-messages-not-shown fallback.
Claude may additionally project earlier messages from its own exact transcript file, with their **extra**
provenance retained in the entity facts, not as a UI history tag or native history capability: the internal format can change. The version-qualified read-only reader
uses only the restored session and launch configuration directory, home and cwd, never enumerates sessions, and refuses
unqualified path mappings before reading (Windows entirely; non-ASCII, explicit empty config, lexical
`.`/`..`, repeated separators, and unsupported location overrides). This extra remains unavailable
with a visible notice on those inputs; the runtime itself is unaffected. The reader reads at most the
last 512 KiB (dropping a partial first line), and projects at most 128 historical items from the active
parent chain only. The newest explicit native leaf checkpoint selects that chain; without one, only
an unambiguous single leaf is usable. Newer conversation rows invalidate an older checkpoint's
freshness. Missing/ambiguous leaves or interior parent holes show no
messages; a chain reaching an evidenced window edge shows a notice for the missing remainder. Unknown format,
missing/ambiguous paths, read errors or a two-second timeout produce a visible notice, never raw JSON,
input or model calls. New activity, a changed epoch or a replaced process discards a late result.
Historical messages may retain `historical`/`history_label` as provenance metadata, not a UI distinction.
The ordinary publisher renders restored and live conversation with the same headers/styles; own user
messages say `You` without changing provenance. There is no History-label setting or presentation axis.
The State publishes the resume cut with ordered negative integer `position`s before the positive live
timeline; existing entity values and positions are never replaced or renumbered by history projection. See [recognition evidence](../research/claude-transcript-history.md).
Only after successful replacement may the old explicitly
finished-by-restart bridge terminal be forgotten; a live terminal is never removed. A durable
per-epoch plan plus pre-dispatch claims prevents automatic replay of uncertain launches after an
extension restart. One worker restores visible panes first, with concurrency one and a 1024-view
bound, including the 200-agent scale floor: it never starts all runtimes at once.

## 1. Shape

| Part | What | Who |
|---|---|---|
| Core (§2, §4) | endpoint model, ids, facts, evidence, capabilities, causality, item stream | every structured adapter |
| Interaction (§3, §5) | `agent.send`, `agent.interrupt`, requests | adapters that accept input |
| Modules (§6) | native queue, sessions, config/commands, history, children/background, display terminals, stop | as declared |
| Lifecycle evidence (§7) | live, stopping, disconnected, unknown, ended | every structured adapter |

A terminal (tier-1) agent needs none of this and stays usable by hand; its pull plugin follows
`coordination-v0.md` §7.

**ACP.** Compatibility is published row by row: each row of the coverage matrix (conformance §A5) binds an ACP feature
at commit `d8cd473e` (2026-11-19; separate v1 and v2 schemas) to normative fields here and passes its trace. P6's
model walks 406 rows (386 native, 6 composed, 14 unsupported). The claim is **ACP v2 base, plus v1 except MCP**: v1
requires agents to support MCP stdio servers, vqro uses no MCP and offers no pass-through, and the gap is stated
openly (the human's decision). Authentication is a visible gap (§6.8); fork and cursors are outside the v2 base. An
ACP fake is a fixture, not an implementation. A vqro **ACP facade** replies to v1 prompts at observed foreground
completion and to v2 prompts at insertion with the retained native message id; these waits are not long-running core
effects.

## 2. Core

### 2.1 Endpoint model and ids

Three dimensions stay separate:
- the **endpoint** `rN`: one logical agent vqro addresses, a provider resource of kind `agent`;
- its **session**: the runtime conversation it currently holds (at most one at a time, none before the first `new`;
  an endpoint may switch sessions);
- its **host** `{id, provider, instance, incarnation, kind: terminal | process | server | _, owns_lifecycle,
  resource?}`: the execution host, qualified by the provider instance and incarnation that reported it (`resource` is
  its core id when it is one). One host may serve many endpoints (an app-server with many threads);
  `owns_lifecycle: true` declares that the host's end entails this endpoint's end (true for a bridge that owns its
  runtime child). Only an end event for the bound host incarnation counts; a late event from an old one does not.

Bundled Pi bridges mint a non-empty opaque `resource.incarnation` for each native Pi launch, independently of
caller-supplied provider labels or instances. It stays fixed across core reconnects and session/observation-epoch
changes in that same process; restart, restore and account resume launch a new process and mint a new value.
Effects and item-stream opens must name the exact current incarnation; empty or previous-launch values are
refused before native dispatch. Retirement names that same incarnation. The native child host uses the same
launch identity, not a platform-specific process id. Codex already qualifies its server launch by a nonce;
Claude separately reports its endpoint boot identity and supervised native-child generation.

Saved empty-incarnation metadata remains readable, without retagging or guessing. An old exact identity pin does
not match a new non-empty launch: existing guarded restore/continuity admission must establish any successor.

A **run** is an interval of foreground work, possibly started without vqro input.

| Id | Meaning |
|---|---|
| `rN` (printed `agent:rN`) + `incarnation` | exact endpoint address; core resource id, never reused (provider-v0 §2) |
| `session`, `host.id` | runtime conversation id; execution host id |
| `delivery` | the caller's opaque id for one input (the coordination standard mints it); keys receipts |
| `epoch` | observation epoch, minted by the adapter (§4) |
| entity, request ids | runtime-native or adapter-minted, unique within their epoch |
| `cause`, `correlation` | optional causal links (§2.5) |

Ids are strings ≤ 128 bytes, compared exactly, opaque except to their minter. Panes, processes and hostnames are never
addresses (D23). Times are integer Unix epoch milliseconds in fields ending `_ms`, as in the core.

### 2.2 Evidence

A stage is recorded only from evidence for that stage, never inferred from silence, text, order, an emptied queue, a
hook firing or a run completing. `queued`, `inserted` and `handled` are alternatives, not a line.

| Stage | Source | Means |
|---|---|---|
| `recorded` | bridge receipt | accepted into the bridge's bounded native writer, not yet written; not native queue membership or durable storage |
| `dispatched` | provider outcome | handed over; no acknowledgement exists |
| `accepted` | provider outcome | acknowledged; `receipt.stage` says what |
| `admitted` | receipt | acknowledged, placement unknown (Pi's `success: true`, which does not tell `handled` apart) |
| `queued` / `inserted` / `handled` | receipt | held by the runtime / in the conversation, native evidence only / consumed by a command or hook, no model input |
| `supplied` | receipt | given to the runtime as context for its next request, with no durable record |
| `read` | receipt | a model request containing it completed normally; evidence of inclusion, not of attention or obedience |
| `completed` | observation | a completion whose run is evidenced to contain this input |
| `rejected` | provider outcome | definitely no effect |

`indeterminate` (core) is unknown, never "not delivered". The coordination standard adds its own pre-dispatch stages.

### 2.3 Facts

Pi's optional `data.agent.native.saved_session` v1 reports a bounded saved-file/cache observation,
with `source: native.input_guard` for the native integration or `adapter.saved_session_guard` for an
execution-host sampler miss (`pending`, not a native cache-miss claim). Slow/unavailable native checks
also report `pending`: new admission waits for a fresh `current` observation, without permanently
latching a change fence. Positive change observations (`stale` or change-qualified `unconfirmed`)
remain latched. One blocking sampler flight is held until its IO actually finishes, including after caller timeout. Neither source reports
writer identity, ownership or a lease. `reload_saved_history` in its existing `agent.command` registry
projects a read-only saved-history snapshot; native context and the process-lifetime input fence stay unchanged.
Previously native-admitted work is not stopped, cleared or replayed. See the [bounds and lifecycle](../recipes/pi-saved-session-change.md).

The resource keeps the coarse OSC-7501-compatible `status` and carries `data.agent` (≤ 64 KiB). The Pi adapter reports `status.app: "pi"` as its own app identity; generic pane-menu presentation may use this reported value. Missing/unknown app identities do not imply Pi, and app identity never authorizes native effects. Facts alone render
current state; they carry no per-token stream position.

```jsonc
"data": {"agent": {"v": 0,
  "state": "running",                  // idle | running | requires_action | unknown
  "lifecycle": "live",                 // §7
  "availability": null,                // optional, §7: live but blocked (rate limit, quota, auth); absent = unknown
  "host": {"id": "t3", "provider": "herdr", "instance": "…", "incarnation": "…", "kind": "terminal",
           "owns_lifecycle": true, "resource": "r12"},
  "completion": null,                  // last {id, reason, error?}; ids never reused
  "session": {"id": "s1", "title": null}, "epoch": "e7",
  "caps": {"rev": 3, …},               // §2.4
  "queue": null,                       // native held input (§6.1); null = not observable
  "requests": [{"request": "q4", "revision": 1, "method": "permission", "title": "Run git push?"}],
  "background": null,                  // null = unknown, [] = known none
  "config": [], "commands": [],        // §6.3
  "usage": null, "incomplete": []}}    // incomplete: fields cut to fit; unknown, not empty
```

`state` never becomes `idle` without evidence; consumers treat unknown values as busy. Completion reasons are
`end_turn | cancelled | error | max_tokens | max_turn_requests | refusal | unknown`, open; unknown native reasons are
preserved, never mapped to success. Coarse mapping: `running` → `working`, `requires_action` → `blocked`, idle after
`error` → `error`, else `idle`.

**Optional settled-transition observation (provisional, Pi first).** A provider declaring
`caps["agent.settled"]:{v:0}` publishes `data.agent.settled:null|{seq,run,session,state,reason,native}`
and a matching `settled` item with id equal to `run`. `seq` is a positive monotonic u64 within
`epoch`; `session` is the evidenced native session id, `state` the observed state at settlement,
`reason` is `end_turn|cancelled|error|max_tokens|unknown`, and `native` names the adapter's native
settlement event (`agent_settled` for Pi). This bounded metadata contains no message/error text.
It is created **once at the existing native settlement seam**, only after a witnessed run;
not from a status diff, startup/get_state, silence, reconnect, disconnection or transcript text.
Unknown state/reason stays unknown. Idle and native turn end do not assert task completion,
empty native queues or no background work. The latest reference resets with the observation
epoch; retained item history is bounded by the existing journal budget. Sequence gaps expose
lost/coalesced publications, not permission to reconstruct/replay notices. Consumers baseline
snapshots and pin resource/incarnation/provider generation/epoch/session before interpreting
new live transitions. The optional `agent-notices` extension uses this seam; recorder consumers
must reuse it rather than add a second detector. Claude/Codex do not declare this observation
and are **not supported** by that notifier; no inference from their existing completion fields.
Unknown capabilities/items remain ignorable. Two runtime implementations are required before
calling this contract stable.

**Optional launcher identity.** `data.agent.principal?` is an adapter-reported, explicitly launcher-tagged
single-endpoint identity, not a principal inferred from a host, placement or process. Codex publishes it only
for an explicit single-endpoint launcher opt-in matching the bridge's configured caller principal. A
multi-endpoint/shared host does not turn its host identity into endpoint claims. This fact alone grants no
rights, proves no tool-process attribution and does not declare `agent.tool_principal: "env"`; those require
their own standing/evidence (§2.4). Coordination already reads this endpoint fact separately from the core's
terminal-launch `resource.principal` marker; neither should be guessed when absent.

**Optional configured account.** `data.agent.account? {id, label?, provider?, kind, sources}` names the credential registration
selected by the launcher, not an authenticated user, verified subscription, billing result or remaining allowance.
`id` is an opaque launcher-registry identifier (1–64 characters), distinct from a provider's native account/workspace
ID; `label`, when known, is a printable display name (1–128 characters), and optional `provider` is the configured provider ID
(1–64 characters). `kind` is the configured `subscription | api_key` choice, open for forward compatibility: unknown
kinds render as unknown, not subscription. `sources` maps each supplied field (`id`, `label`, `provider`, `kind`) to
its evidence source; launcher-configured fields carry `"vqro:launcher"`. An explicit backend-owned restart may
publish only known configured fields (`id`, `provider`, `kind`) with source `"vqro:restart"` and omit an unknown label.
Clients resolve a display label from the accounts registry by id rather than carrying the previous account's label
or inventing a target label. These fields are selected configuration, not
native authentication readback, and do not change when someone signs in/out inside the runtime. A consumer must not
use them as proof of live credential identity or entitlement. No token, credential, native profile contents or
profile path belongs in this fact. The bundled launchers pass only this bounded metadata to their bridges; an
unselected **Shared runtime login** launch omits the account fact because its actual account/kind was not inspected.
Usage-limit observations may reference this configured `account.id` without equating it with a native account ID.
Tier-1 terminals retain the same configured metadata in their launcher declaration; they do not thereby become
agent-v0 structured endpoints. Registry, credential choice and native sign-in UI are replaceable
extension policy, not core authentication or proof of a runtime-account-switching capability. Account selection
never selects a different configuration folder: runtime settings, skills, extensions, plugins and history stay shared.

**Optional view facts.** All fields below are optional; absent means unknown, never zero, empty or inferred.
Adapters publish only what the runtime reports, including estimates labelled as such by the runtime:
- `session.cwd?`: string, as reported by the runtime, not the viewer's or bridge process's working directory.
- `session.native?`: experimental producer-specific, read-only metadata. Pi's `file?` preserves its public native
  history-file reference as an opaque execution-host argument, never transcript bytes or a configuration selector.
  Absent means native persisted-history resume is unproved; consumers must not guess a path from a session ID.
- `tool_principal?`: experimental nonsecret logical tool-work principal, reported only when the producer's
  `caps.agent.tool_principal: "env"` proof succeeds. It is not an authentication token or owner grant. A guarded
  lifecycle restart may preserve this work identity; unknown identity must not silently become a fresh job scope.
- `session.model? {id, label?, effort?, native?}`: read-only facts. Changing it still uses `agent.configure` on an advertised
  config option with `category: "model"`; a fact is not a write interface. The experimental `native` object preserves
  bounded producer-specific model metadata; unknown fields are ignored, never interpreted as capabilities. Pi reports
  its exact native `provider` and `api` strings here, allowing its integration to refuse private virtual-route aliasing.
- Pi may additionally preserve `completion.native? {stopReason, timestamp, error_message_complete}` for a completed
  native assistant error: the original native stop reason/request timestamp and whether the displayed error message
  was retained without truncation. Absence means unknown. These are **not** quota classification or current blocked
  availability. Pi-only account policy may apply its explicitly human-approved, versioned exact-message inference
  table, labelled as inference in the pane; common policy must not classify error text. These experimental native
  metadata fields do not authorize effects or promise native restart/resume. For an otherwise eligible idle Pi
  error with unknown queue membership, Accounts may make one bounded read-only native `get_state` observation per
  source/error episode (shared with guarded Restart's observation primitive). Only matching positive native
  idle/empty evidence AND its runtime publication permit further policy evaluation; no consumer writes `queue: []`.
  Failed, stale or unavailable observations stay inert with a reason in Accounts Details, never a read/replay loop.
- `usage? {context?: {used?, window, limit?}, tokens?: {input, output, cache_read?, cache_write?},
  cost?: {amount, currency, basis: "reported" | "estimated", plan?}, at_ms?, source?}`. Unavailable sections are omitted;
  consumers preserve the currency and basis and never invent cost from token counts or pricing tables. A runtime
  reporting only the context window publishes `context: {window}` with `used` absent: occupancy stays unknown,
  never derived from last-turn token totals. `at_ms` is the sample observation time (Unix milliseconds), not
  proof that counts are live; optional `source` names the native observation path. Missing source/time means
  unknown. These fields are additive optional v0 facts: older consumers ignore unfamiliar `source`/`at_ms`
  fields and continue showing the counts/context/cost they already understand, without a freshness claim.
  Consumers must also ignore future unknown usage fields; absent provenance remains unknown, not live.
  Pi stamps successful, session/revision-fenced `get_session_stats` observations with adapter receipt
  time and `source:"pi.get_session_stats"`; running/tools do not refresh that stamp or invent counts. The generic
  agent pane shows absolute observation time, age **at render**, source and “may update after the turn” separately
  from native Working/tool activity. Zero tokens never establishes inactivity. No busy refresh timer is added.
- `usage_limits? [{scope: {kind, account?, native_account_id?, bucket?, unit?},
  window?: {id, duration_ms?}, used_percent?, resets_at_ms?, remaining?, source, observed_at_ms}]`:
  read-only runtime/provider limit observations, separate from session token/cost usage. `scope.kind` is an open
  string (`account`, `organization`, `project`, `workspace`, `model`); unknown kinds remain displayable.
  `scope.account`, when present, references the configured `data.agent.account.id`, never a guessed native ID.
  `native_account_id` and `bucket` preserve native pool identity; `unit` identifies the native `remaining` unit
  (for example `requests` or `tokens`). Consumers must not sum duplicated account/pool observations across agents
  or treat different API keys as independent capacity. `window.id` is a source-local window name;
  `duration_ms`, `resets_at_ms` (Unix epoch), and `observed_at_ms` (Unix epoch at adapter observation) are
  nonnegative integer milliseconds. Percentages are native reported numbers from 0 through 100; remaining is a
  native reported nonnegative number, never computed from percentages. `source` identifies the native surface,
  not credentials or a profile path. Scope/source/observed_at_ms are required for each entry; all other fields
  are optional. Absent data means unknown, not zero, unlimited or available. Sparse notifications preserve
  previously observed window fields; their timestamps are observations, not a freshness guarantee. Account or
  observation-epoch changes discard old limits. Limits never imply availability/recovery: only native permission
  and error evidence control §7. Consumers show age/staleness explicitly; the standard supplies no polling policy.

Codex publishes at most 32 primary/secondary window observations from native `account/rateLimits/updated`
notifications and the existing bounded quota-blocked `account/rateLimits/read`. It prefers the multi-bucket map
when supplied, including an explicitly empty map. A map supersedes all retained legacy rows; a later valid
legacy window supersedes retained map rows. Switching legacy bucket identity (including anonymous-to-named or
named-to-anonymous) also discards the previous legacy rows: it never guesses which named pool an anonymous
mirror represented. Sparse updates within the same representation retain unmentioned windows/fields; a push
without a map or valid legacy window does not switch representations. This prevents retained mirrors from
double-counting one pool. Because a replacement representation can itself be sparse, retiring any retained
windows also marks the account inventory `incomplete: ["usage_limits"]` (alongside other markers). Even a
same-bucket map-to-legacy transition cannot silently turn a dropped restrictive secondary window into positive
capacity. This conservative incompleteness persists until account/epoch reset; retirement never proves recovery.
Codex converts native seconds/minutes to milliseconds with
checked arithmetic, and omits malformed/overflowing optional values. Any bucket/row truncation or malformed
relevant identifier/window/value marks `data.agent.incomplete` with `"usage_limits"`: displayed positive subsets
are not a complete capacity inventory. This conservative marker remains sticky until native-account or endpoint
observation reset, even if later sparse fields are valid; automatic capacity selection must treat it as unknown,
not rank the surviving rows. The retained facts remain bounded. A missing/null native optional window is not
itself malformed; absent limits still mean unknown. It does not publish credit balances,
backend banners, guessed remaining amounts or reset-credit operations. No credentials/profiles are read and
no new request timer, token refresh or billable probe is introduced. API-header observations require the runtime
itself to expose documented header facts; generic header capture is not a capability promised by this contract.

**Configured shared credential setup and switch-aware facts.** `data.agent.account_setup? {id}` is a bounded,
nonsecret logical setup identifier explicitly configured by the launcher, never inferred from a native path or
login ID. Runtime-specific setup identifiers are opaque to generic consumers. `data.agent.account.rev?` is a
monotonic in-process projection revision; a newer native authentication change invalidates the prior selected
account fact and its usage labels until the adapter confirms a new native selection. Missing is unknown, not the
old account. Configured registry IDs remain distinct from native saved-login/workspace IDs. Codex does not
publish launcher hints as account IDs or quota scope: a read-only active-reference match must first verify the
registered binding. Its `account.native.login_ref` is nonsecret native evidence; unknown values remain unknown.
All Codex endpoints expose `_account.list`/`_account.bind` metadata commands, independent of cutover consent.
Codex publishes its own input inventory as `data.agent._codex.input_ledger`:
`{v:0, source:"vqro-ledger", epoch, complete:true, pending, unknown}`. This is not native queue evidence:
`queue` remains null. Inputs are reserved before native dispatch and remain pending until a confirmed rejection,
or an admitted run is seen started/terminal; an unknown start without run correlation cannot be guessed clear.
Unknown steers with an exact expected run wait for that run's terminal event, not its already-known start.
Notifications preceding the native reply are correlated by exact session/epoch/run. The inventory is bounded
at256 unresolved inputs; overflow refuses new dispatch rather than dropping inventory. Receipt-history eviction
never clears it. AUTO and OFFER require a complete, epoch-matching, empty inventory on every affected endpoint;
there is no ledger-loss override. Native all-host quiescence also checks it after fencing.

A Codex host with an explicitly declared setup exposes native saved-login cutover through ordinary advertised
`agent.command` names `_account.list`, `_account.fence`, `_account.status`, `_account.prepare_switch`, `_account.switch`, `_account.inspect`, `_account.resume`,
`_account.restore`, `_account.release`, and `_account.abort`. These native mechanism commands fence all endpoints of that app-server,
confirm a selected saved login/workspace and resume the exact old thread IDs without `turn/start`. Unknown
commands/sources/setup facts are not synthesized by other adapters. The fence freezes one to three unique native
references in the common-authorized order. `_account.prepare_switch` completes native blocking login/workspace
discovery and returns an ephemeral native-owned `prepared_ticket`. Only then does the callback obtain the final
protected common projection and refresh private consent/owner authority. `_account.switch` consumes that exact
ticket once, checks local auth revision and quiescence, and performs no further blocking discovery before the
credential IPC. Tickets are not another journal, survive no restart, and never authorize replay. Each selected target is inspected through native rate-limit reads under
authentication and quota-revision fences. Only explicit false permission permits advancing to the next reference;
positive percentages or elapsed reset times never authorize model input. Unknown/failed permission reads restore
and release exact conversations on the independently confirmed current login, with zero automatic continuation.
All blocked targets similarly restore/release and notify; only explicit true permission may produce `ready`.
A positive native inspection also enables optional `caps.agent.send.native_included_usage:true`.
Its existing `caps_rev` is a conditional-admission witness, not a new guard or timing mode. The witness is
bound to native auth/quota revisions and exact resumed conversation/configuration, expires30seconds after
inspection, and is invalidated by a newer auth/quota observation or any admitted owned input. Expiry removes
the capability and changes the effective revision before validation. Normal human input remains supported.
Confirmed release exports each session/epoch's positive revision and expiry; callback affected members carry
`admission_caps_rev` and `admission_expires_at_ms`. AUTO must use THAT revision with the existing epoch/session
guards, never substitute a later unconditional capability snapshot. Missing/stale permission restores/releases
known conversations and offers instead; definite no-input guard rejection is not an uncertain admission retry.
The callback reports the actual `attempted_targets` prefix, `inspected_blocked` observations, final account,
`disposition: ready|offer|all_blocked`, exact resumed membership and `fenced:false` only after confirmed release.
An unknown credential effect stays fenced and is never replayed. Common's live claim projection supplies
`max_switches` and `known_blocked_targets`; raw persistent blocked facts do not override its reset/hour policy.
Cross-host membership, explicit shared-login
consent, protected policy claims and the one new labelled AUTO continuation are accounts-extension policy, not
core transaction state or a bridge replay queue. Notify never switches; offer requires human click authority.
A visible system notice says `continued on account B` only after confirmed native resume. Revoked consent stops
further credential selection, not lifecycle cleanup: `_account.restore` reads the current original/target login
without changing credentials, resumes exact conversations and permits fence release. It never replays an
uncertain effect. A callback result with `restored_only:true, continuation_allowed:false` reports actual restored
accounts and suppresses all continuation intents/sends; failed restoration remains uncertain. Actual cross-account
Codex0.170 resume acceptance remains unverified by fake tests. See [Codex account cutover](../research/codex-account-cutover.md).

Pi's Rust bridge publishes the known controlled-launch working directory as `session.cwd` unless native state
reports another directory. Its coalesced read-only `get_session_stats` observations supply the native
`contextUsage` window/nullable occupancy and input/output/cache token totals, fenced by session/observation epoch
and metadata revision. Pi1.5.2's aggregate cost is a bare number without retained currency or reported/estimated
basis; the bridge omits `usage.cost` and marks `usage.cost` incomplete rather than guessing billing semantics or
publishing a private cost mirror. Valid native message timestamps (including assistant replies) become `at_ms`; uncorrelated native messages
still have no inferred core origin/delivery. Pi echoes no input id, so a user message the bridge sent carries its
core-bound `origin` and `delivery` only under evidence: Pi's `prompt` ACK said `started` and it is that run's starting
message with exactly the bridge's text and images, or Pi said `queued` and it is the oldest bridge entry of the queue
Pi just delivered from, with exact text and no identical text from anyone else in that queue. Anything else (text Pi
rewrote, a batch delivered together, `handled`, a cleared queue, a new session, a bridge restart) has no origin and
shows as plain user input; receipts are unaffected. A newly evidenced empty native session starts `all_retained`; a
loaded/unknown history starts `tail`, and pruning, omissions or protocol gaps downgrade coverage to `tail`.
A new observation epoch or native command ACK alone never proves complete native history.

### 2.4 Capabilities, versioning, common arguments

- The provider declares `agent {v: 0, modules}` and each op at `provider.register`: the upper bound. Each resource
  publishes its restriction in `data.agent.caps` with a `rev`, republished whenever a runtime setting changes what a
  declaration means (a queue mode, say). A declaration covers only input the runtime has not yet accepted; where the
  runtime applies its current setting at consumption (Pi), the declaration says so (`batch_at: consume`).
- **`modules`** is an object map from module name to its descriptor, never a list. Names are those of §6: `queue`,
  `sessions`, `config`, `history`, `children`, `terminals`, `stop`, and `_`-prefixed names for implementation-specific
  modules. Each value is at least `{"v": <module version>}`; an absent name means not supported. A module's ops
  (`agent.queue`, `agent.stop`, …) are still declared individually.

  ```jsonc
  "agent": {"v": 0, "modules": {"queue": {"v": 0}, "sessions": {"v": 0}, "config": {"v": 0}, "stop": {"v": 0}}}
  ```
- **Provider bound vs resource caps.** The provider's declaration has the same structure as resource caps but is a
  superset descriptor: every enumerated field holds the **set** of values any of its resources may publish, every
  numeric limit the **maximum**, every boolean `true` if any resource may be true. A resource's caps give **one**
  value per field and are valid iff, field by field, the value is in the provider's set, a number is at most the
  provider's maximum, `true` only where the provider says `true`, and every op, mode and sub-object is present at
  provider level. Moving between allowed values (Pi's batch `one` ↔ `all`) is a `caps.rev` republish, never a
  re-registration. `"agent.send": {}` at provider level means the op exists with no sub-features (no modes, so
  unusable), never "unrestricted"; an absent field means not supported.

  ```jsonc
  // provider.register:  "agent.send": {"modes": {"settle": {"batch": ["one", "all"], "idle": ["start"]}}}
  // data.agent.caps:    "agent.send": {"modes": {"settle": {"batch": "one", "idle": "start"}}}
  ```
- `caps.host {kind: terminal | process | server, endpoints: "one" | "many"}` declares whether the adapter's host can
  serve several endpoints (an app-server) or exactly one (a bridge that owns its runtime child).
  Automatic stop may kill a terminal using an agent's `endpoints: "one"` declaration only when its provider has
  `role: "runtime"` and its core-published `provider.host` exactly equals both the agent's top-level `host` and
  the terminal resource id being killed. That provider binding comes from the authenticated bridge token minted
  by vqro for a launcher-owned terminal, not an adapter-supplied claim. The immutable terminal resource id binds
  its incarnation: replacement terminals get different ids; kill targets that exact id, never a nearby replacement.
  `data.agent.host` identifies a native child/server and is not this terminal binding. Missing or mismatched bindings,
  missing/`many` endpoint capacity, or another observed agent on that terminal refuse automatic host kill; the
  explicit Stop action remains available. Uncertain effects are reported as stop not confirmed, never replayed.
- `data.agent.caps.agent.tool_principal: "env"` declares that **each tool-running process** receives
  `VQRO_PRINCIPAL` for its
  own endpoint's launcher-tagged agent principal and `VQRO_SOCKET` for the workspace; absent means this route is
  not provided. The principal is a launcher-assigned id independent of `rN`, never derived from that address.
  A single-endpoint host passes its own launcher-given principal/socket to its runtime child. An owner's
  principal inherited from a human shell does not satisfy this declaration. Headless adapters (Pi RPC, Codex
  app-server) claiming it must set the environment explicitly. The provider registration upper bound is
  `agent: {tool_principal: ["env"]}`; the field stays inside the object-shaped agent descriptor.
  A many-endpoint
  host must use native per-endpoint/per-thread environment support or a runtime child per endpoint; one shared
  process-wide principal is not per-endpoint attribution. If the runtime cannot provide that, omit the capability
  and report the host-attribution gap (conformance G11), never guess, emulate or assert a reserved principal at hello.
  The opt-in verified host-token route (`coordination-v0.md` §3) can bind provider-launched tools to `host:<rid>`;
  it is a shared-host attribution route, not this per-endpoint `env` capability, and never enters human shells.
- Every `agent.*` op takes `args {v, caps_rev?, epoch?, guard?, cause?, …}`. The core checks only that the op is
  declared. **The adapter rejects** before any native write (`unsupported`, `stale` or `invalid`): an unknown action,
  args outside its `caps`, a stale `caps_rev` or `epoch`, a precondition it cannot check as strongly as declared, and
  undeclared content types. It never drops, flattens or weakens.
- Adapters declare only native behaviour; compositions belong to the coordination layer, labelled with their steps.
- Enums are open and shown generically when unknown; `_` names are implementation-specific. Additive changes keep
  `v: 0`; breaking ones bump it; a module may carry its own `v`.

### 2.5 Causality

Optional links: `cause {kind, id, endpoint?, epoch?, boot?, provenance}` (what directly led to this: a delivery, a
request, an entity, an effect) and `correlation` (a caller-chosen thread through many operations). References are
qualified: entity and request ids by `endpoint` and `epoch`, effect ids by the core's `boot` epoch; delivery ids are
global. `provenance` says who stands behind the link: `asserted` (supplied by a caller), `adapter` (the adapter
proved it, e.g. it inserted this delivery) or `native` (runtime evidence). Callers may pass them on `agent.*` ops;
adapters echo them on receipts and on the items they can prove the op produced; the core carries them on effects,
effect events and audits. Nothing is inferred from timing or text; absent means unknown.

**Generic wire pin** `(C2 core-causality; core-protocol.md, Resources)`. `resource.invoke` accepts explicit `cause`
and `correlation` in its root params or in `args`. If a field is present in both, the JSON values must match;
otherwise reject `invalid` before dispatch. The core lifts them into effect metadata/audits while leaving `args`
unchanged. It preserves provenance exactly, never upgrades it, and never invents a link.

`cause` is an object requiring string `kind`, `id` and `provenance`. For kind `entity` or `request`, string
`endpoint` and `epoch` are also required; kind `effect` requires string `boot`. These are presence/type checks,
not proof that the referenced object exists or that the caller has authority. Unknown enum values and extra
bounded fields pass unchanged. The whole cause is at most 4 KiB encoded, known string fields at most 256 bytes,
and depth at most 64. `correlation` is a non-empty string of at most 256 bytes. These generic wire bounds do not
relax the referenced entity's own id contract.

## 3. Interaction

### 3.1 Modes

A mode says when the runtime takes input relative to current work. Every declared mode states both edges.

| Mode | Agent busy | Agent idle |
|---|---|---|
| `start` | `busy: reject` | starts work |
| `boundary` | joins current work at the declared `point`, `batch: one \| all` per point | `idle: start \| reject \| park` |
| `settle` | waits until current work would stop (`point: settled` after final settlement, or `would_stop`, which may precede it); `batch: one \| all` | `idle: start \| reject \| park` |
| `admit` | runtime admits it in its own order; when it is read is unspecified | starts or admits |
| `preempt` | stops current work, then continues the same conversation with this input | as `start` |

- `admit` is the weakest mode. No mode falls back to another. `park` means the runtime holds idle input until a later
  start; it is not a start.
- `point` names the boundary (`after_tool_calls`: current tool calls finish, before the next model request) or a
  documented `_` point. A native op with an unspecified point must not claim a precise one.
- `preempt` is declared only if native. It never implies rollback.

```jsonc
// Pi (Rust bridge): every mode is Pi's `prompt`; boundary/settle add `streamingBehavior` steer/followUp, so an idle Pi
// starts a run and a busy one queues, decided by Pi in one write. Pi's queue-only `steer`/`follow_up` park idle input
// (as measured in P4, proto/pi-semantics de2a7db), which a user cannot tell from loss, so the bridge does not use them.
"agent.send": {"modes": {"start": {"busy": "reject", "preflight": "serialized"}, "admit": {},
                         "boundary": {"point": "after_tool_calls", "batch": "one", "batch_at": "consume", "idle": "start"},
                         "settle": {"point": "would_stop", "batch": "one", "batch_at": "consume", "idle": "start"}},
               "content": {"types": ["text", "image"], "shape": "text_then_media"}, "correlation": "none", "handled": "none", "literal": "controlled_launch",
               "origin": [{"as": "user", "role": "user"},
                          {"as": "attributed_user", "role": "user", "frame": "sender_header"}],
               "keys": null, "guards": {"session": "adapter", "run": "none"}, "receipts": {"retain": 256}},
"agent.interrupt": {"pending": "unknown", "scope": "foreground", "waits": "idle"}
```

### 3.2 `agent.send`

`args {v, caps_rev?, mode, content, delivery, origin, quoted?, render?, key?, guard?, cause?, correlation?}`; result
`{receipt:
{delivery, stage, native?, run?}}`. `content` is **always an array of typed blocks**, each with a `type` field, e.g.
`"content": [{"type": "text", "text": "go"}]`; never a bare string or a single object. Block types: `text {text,
format?: "plain" | "markdown"}` (per block; default `plain`, unknown or unsupported formats render as plain text),
`image {mime, data}`, `audio {mime, data}`, `resource_link {uri, name?, mime?}`, `resource {uri, mime?, text | data}`.
The adapter declares `content {types: [...], shape: "ordered" | "text_then_media"}`: `ordered` accepts any sequence
of the declared types; `text_then_media` (Pi) accepts only zero or one text block followed by zero or more media
blocks. Anything else is rejected `unsupported` before any native write; blocks are never reordered, flattened or
concatenated.

- **Origin.** `origin {principal, actor, initiator?, sender?, agent?, kind: owner | unknown | human | agent | tool | _, claimed?}` separates core identity
  from caller claims (`coordination-v0.md` §3). `principal` is the core's **effective principal**; `actor` is the
  recorded transport actor (for example `extension:coord`), not the original invoker. `initiator` carries the
  original invoker separately, exactly from the core's attribution. Missing core identity is `undeclared`, never
  guessed from request text, ids, prefixes or the workspace owner. The adapter binds these identity fields to the
  core-supplied effect attribution: any supplied value that differs is rejected **`forbidden` before any native
  write**. Caller-classified `kind` and `agent` are retained only as claims with **asserted provenance** (`claimed`
  lists those present classification fields), retained in receipt/message metadata and available under collapsed
  **Sender details**, never promoted to a native sender name or certified from a principal's spelling. Such a classification alone never
  proves an owner rendering is authorized. The agents extension classifies only bound identity: a unique agent
  binding takes precedence, then the configured owner principal, otherwise `unknown`; hello client names are not
  evidence. `owner` denotes that principal, not personhood. For inbox dispatch, `sender` contains the record's unchanged
  admission-time `from` fields plus `provenance: "inbox-record"`: an assertion by the coordination extension from
  its protected record, **not a core attestation**. Keep that assertion distinct from the current transport
  identity in receipt/message metadata; the native header says **unknown sender (unverified)** rather than
  presenting an assertion as a bound agent name. Asynchronous dispatch has no end-to-end core proof of
  the original sender in v0; never invent retained callback proofs or implicit delegation to conceal that gap.
  `quoted? {label, principal?, kind?}` is separately asserted provenance (a forwarded message's original author),
  retained in metadata, never as core identity. Non-owner native input with a quote says **Forwarded attribution
  is unverified.**, not an asserted author name.
  Pi and Codex retain the core-bound origin in receipt metadata, never as serialized JSON metadata in model input.
  For a core-recorded current owner with kind `owner` (or legacy `human`), its native content is exactly the typed content
  (including on the default attributed route: no sender or quoted-provenance metadata block). Ownership requires
  the current valid public owner entry to match the recorded principal; unknown/unprovable ownership stays framed.
  Unknown and future kind names never by themselves refuse a send: use attributed user framing. This includes
  `OWNER_UNSET` (`owner-unset`): sends still reach the native user role with framing, retain kind `unknown`, and the
  transcript labels them `Message from unknown sender`, never `You` or human. No implicit owner bootstrap or identity is invented.
  Every other sender uses the short plain-text **Message from `<display name>` [`<resource id>`]** header, resolved only by
  matching the core-recorded effective principal to exactly one launcher-bound agent in public resource facts
  (`resource.principal`, then `data.agent.principal`, then `data.agent.tool_principal` only when
  `data.agent.caps.agent.tool_principal` is `"env"`). The last is Pi's evidenced logical tool-work binding,
  not an authentication token or an owner grant. Terminal aliases do
  not create agent ambiguity; multiple matching agents do. Source names must be nonblank text of at most
  256 UTF-8 bytes; escaping makes the displayed label single-line. Sender names and Sender details visibly escape the pinned Unicode16
  Cc/Cf profile plus Zl/Zp, identically in Python and Rust (`\\uXXXX`, or `\\UXXXXXXXX` for supplementary characters);
  canonical names and metadata remain unchanged. Missing/ambiguous/unavailable bindings or invalid names
  produce **Message from unknown sender (unverified)**, never a hello label or a claimed `kind`, `agent` or `sender`.
  A supplied inbox `sender` always remains unverified. Name lookup is read-only and bounded by the existing
  effect deadline; failure does not invent a binding or resend input. Every bound label includes its stable
  resource id, so duplicate names, look-alikes and later name collisions remain distinguishable to the receiving
  model. The name itself is only a display observation, never authority. Full principal/actor/initiator and claim fields remain in receipt/message
  metadata; the pane exposes them in collapsed **Sender details**. Native role and owner prompt rendering are unchanged.
  This applies to Pi, Codex and the shared Claude framing path. Native history predating this change retains
  its old wording; renderers never infer a former frame from look-alike user text. The agents producer may move
  an exact unknown-sender `sender_header` preface into collapsed Sender details only with the same delivery ID,
  matching receipt/origin, declared `attributed_user`/`sender_header` framing and a non-owner/human frame-producing
  origin. The sender line remains visible, original source/copy and canonical native text stay unchanged, and the
  preface the agent actually received remains inspectable. Missing proof or unknown framing preserves the body.
  Frame metadata is single-line text: principal/actor, claimed kind/agent, sender or sender.principal, and quoted
  label/principal/kind reject Unicode Cc, Cf, Zl and Zp characters as `invalid` before any native write. This
  validation never filters or rewrites the literal content body.
- **Rendering** is declared per runtime, each with its native role and resulting authority:
  `"origin": [{"as": "user", "role": "user"}, {"as": "attributed_user", "role": "user", "frame": "sender_header"},
  {"as": "participant", "role": "<native>"}, {"as": "context", "role": "system_reminder", "authority":
  "above_user"}]`. Plain `user` is only for content whose effective sender is the configured workspace owner.
  Anything else is framed with its sender (`attributed_user`, `participant`) or, only if the call's `render` list
  names it, `context`; it is never placed in a system or developer role. The adapter uses the first rendering in
  `render` (default `[participant, attributed_user]`) that it declares, and rejects (`unsupported`) if none fits. The
  inserted message carries `origin`, `quoted` and the rendering used. Framing is declared **per native path**
  when it differs, with that path's role/frame/authority; pull paths use `pull.framing` keyed by safe point
  (`coordination-v0.md` §7). Renderers preserve/show fixed native wrappers (for example, a rewake labelled
  `NOT USER INPUT`) rather than silently relabel them as plain user input or upgrade authority. Such a wrapper
  never changes the recorded sender. This is provenance at the model-request envelope, not prompt-injection immunity.
- Busy rejects with `error.kind: "busy"`, a failed guard with `"stale"`: both before any native write, as `rejected`,
  never as an error the core would report `indeterminate`.
- An adapter never injects Enter, runs a slash command found in literal text, or changes mode, model or queue
  settings as a side effect. It declares `literal`: `always`, `controlled_launch` (literal only when the runtime is
  launched without template expanders or input interceptors; Pi, whose per-call `expandPromptTemplates: false` is
  ignored) or `none`, and rejects text it cannot send literally; it never escapes or rewrites it. Explicit commands
  use `agent.command` (§6.3). `none` is declared while the runtime runs code that may change input (for example Pi
  with its extensions loaded): the adapter still refuses what the runtime itself would expand or run (below), and
  reports possible transforms through `input_transform` and each receipt's `may_transform` instead of refusing them.
- **Text the runtime would expand** (a skill or prompt-template invocation such as Pi's `/skill:x` or `/<template>`,
  by the runtime's own rule against its advertised names) is refused by `agent.send` as non-literal (`unsupported`,
  naming `agent.command`). `agent.command` runs it explicitly; the user message the runtime then emits carries
  `invoked {kind: skill | template | command, name}` when the adapter can tie it to that command, so viewers show
  "ran skill X" rather than the expanded text as typed input.
  Pi checks the current complete observed inventory, including when extensions are loaded: an undeclared
  leading `/word` or `/home/…` is sent unchanged. Unknown/incomplete inventory refuses before native dispatch.
  This is best effort: commands registered after that snapshot can still be handled/expanded by Pi itself.
  `literal:none` and receipt `may_transform:"unknown"` remain; no automatic prefix/escape is added.
- **Input that may be transformed.** While the agent's `input_transform.state` is `may` (§7, customization), each
  receipt carries `may_transform`: an array of the transforming items' names only when the runtime gives complete native
  evidence for that delivery (`input_transform.names_complete` is `true` and `names` is non-empty), otherwise
  `"unknown"` (partially known names stay in the
  agent fact and its UI, never as a receipt list that could read as complete). It is fixed at native dispatch, never
  recomputed at a later acknowledgement, and never `[]` or "not changed" from an absent or later state. It reports a
  possibility, never that the input "was not changed". The bundled agent pane discloses named native input-hook
  evidence once in its title ("Extensions can rewrite your messages before the model sees them: <names>"), not
  under every message. Unknown hooks do not produce a title claim. Pi's command-bearing extension inventory shows
  loaded extensions only, not inferred `transforms` or `input_transform.names`: its RPC does not report their hooks.
  `may_transform` is not evidence that a particular message was changed; v0 has no actual-change receipt field.
- A native acknowledgement maps to `admitted` unless the runtime evidences more; never to `inserted`, a run start or
  completion. `handled` needs an explicit witness; `handled: none` (Pi) means it is never reported.
- **Start preflight.** An unresolved native start preflight counts as busy; an idle-looking snapshot is not a start
  guard. Without an atomic native start guard the adapter serializes starts, one preflight in flight per endpoint
  (`preflight: serialized`; Pi: two concurrent preflights both acknowledged while only one input arrived). Interrupt
  does not cancel an unresolved preflight, and a native "settled" seen under such interleaving is no completion.
- **Long native admission.** Native sends are admission-bounded, not native-acknowledgement/deadline-bounded.
  After validation and acceptance into the bridge's bounded native writer/admission queue, the adapter may
  immediately reply `dispatched` with receipt stage `recorded`: queued locally, **not yet written** and no runtime
  acknowledgement. `dispatched` here means handed over to that lower transport, not accepted/inserted by the
  runtime. Full admission/backpressure refuses immediately without a write. The bridge retains the one native
  write, correlation, session/start guards and its original pre-write expiry independently of the provider reply.
  Codex validates the caller's full `caps_rev` before local admission. Its queued-write fence then compares the
  published `agent.send` declaration, not unrelated endpoint-wide capability revisions (e.g. newly observed
  read-only extension inventory). Authentication/account generation, model intent, lifecycle, epoch,
  session/run guards and the original pre-write expiry remain fenced; a changed send declaration still refuses
  before writing. This is not a stale-caller bypass or a retry.
  Subsequent evidence arrives asynchronously through receipt items/lookup: `rejected` if the input expired or
  was refused before its write began; `unknown` for a started uncertain write; `admitted`/`queued` only from
  runtime acknowledgement and `inserted` only from insertion evidence. A `rejected` receipt may carry
  `error: {kind, message, source: "adapter"}` for a bounded adapter-generated pre-write diagnostic (never
  native stderr). Unknown kinds degrade to the message/ordinary failed presentation. Pi's `starting` means
  its initial positive session check did not arrive within one second before writer admission (or its
  earlier original deadline); no input was written. Pi bounds this adapter-owned pre-admission FIFO to 32
  UNSENT requests; metadata/abort bypass it, and cancelling its future removes the waiter/token without
  a deferred dispatch. FIFO ownership is retained through shared writer admission. Final binding, ready
  and fresh-file checks still apply at the actual write cut. The composer retains this reason and offers only an explicit user retry, never automatic replay. `unknown`
  or already-started work must not be described as "not sent". Guard serialization lasts until its
  existing evidenced release, not until the early provider reply. Nothing fabricates `accepted`, waits for slow
  runtime work in the compose callback, or writes the input again. Explicit command operations likewise may
  return their operation ID at local admission and publish their later native control result. A pre-write
  command expiry is rejected without claiming an uncertain write. Failed post-ACK state readback still
  publishes an operation-correlated, qualified result: acknowledgement alone does not prove a session change.
  Pi command control items (`_control`, keyed by that operation) carry `command` and the captured
  `source_epoch`; `phase: dispatched` is local request admission, not evidence of native work. A positively
  observed native compaction start advances it to `running`, and native compaction end to `finishing` while
  the command response settles. Its terminal `native_success` and bounded `error.message?` report the actual
  response. Missing/malformed result evidence stays unconfirmed; no receipt is reconstructed or replayed.
  A matching retained result may settle a reporting row despite unrelated incomplete control inventory;
  it never authorizes an input or a control. Wrong source epochs cannot report progress for the current row.
  A synchronously `observed` explicit command without an operation ID (for example Pi's native status read)
  settles its existing composer row immediately; acceptance alone still does not prove completion.
  The existing caller deadline also bounds command **reporting**: if no native answer arrives after a
  possibly started write, the correlated item reports `outcome: unknown, reporting_deadline: true`.
  The composer shows one “no answer from Pi yet” line and a next step to check the conversation, not resend.
  This does not release a mutation/start fence, cancel a started effect, or retry anything. The same
  native request remains awaited and its actual late result may settle the same row. If the request can
  still be cancelled before writing, it is instead rejected without an uncertain-effect claim. Later
  progress cannot replace deadline uncertainty; only a native result settles it.

### 3.3 `agent.interrupt`

Stops current foreground work; sends no content. Declared: `pending` (runtime-held input afterwards:
`kept_continues | kept_parked | cleared | unknown`; Pi is `unknown`: a steer can enter the session during a tool
abort without reaching a model, while follow-ups stay parked), `scope` (`foreground | all_work`), `waits`
(`idle | none`). Outcome `accepted` (`observed` with `waits: idle`); completion reason `cancelled`. It withdraws only
the requests the runtime stops waiting on. Interrupting an idle endpoint is a no-op.

### 3.4 Correlation, keys, guards, receipts

- `correlation` (capability): `insertion` (the inserted message carries the delivery id), `acceptance` (only the
  reply identifies it) or `none`. With `none`, an observed user message has no `delivery`; consumers must not guess.
- `keys`: `{scope, retention}` of native insertion keys, or `null`: scope is the session, retention the runtime's own
  retained-message lifetime including its restarts; an adapter's recent-effect cache is not that. A key never
  authorises a resend and never deduplicates downstream tool effects; a lookup that finds nothing is `unknown`. Safe
  automatic retry is possible only where such native idempotency is declared and proven.
- `guards`: `session` and `run` (`expectedTurnId`-style) preconditions with strength `runtime` (atomic) | `adapter`
  (serialized in the bridge) | `none`. A stale guard rejects; it never applies to new work.
- `agent.receipt {v, delivery}` → `{stage}` or `{stage: "unknown"}`. Adapters keep at least `receipts.retain`
  receipts per endpoint through journal pruning; absence is `unknown`, never "not delivered".
  At the bundled extension command layer, `agents.delivery_status {resource,delivery}` reads the existing
  bounded live submission ledger, including literal `agents.send` calls, without another native send.
  The command and retained-entry actions are scoped to the core-authenticated submitting principal or the
  current workspace owner; a different/unknown principal receives the same unknown error as a missing id.
  Retained positive admission includes asynchronously observed native receipts, not just invocation replies.
  Repeating `agents.send`/`agents.compose` with that `delivery` is a status lookup, not a resend; unknown or
  expired ids never admit input. Explicit Retry or an Edit-popup submission replaces the visible queue row
  but always mints a fresh native delivery id; the previous retained attempt is retired, not claimed cancelled.
  An earlier attempt may still arrive. A stale replacement id never becomes a fresh send.
  The extension's reporting ledger is bounded **per agent** (32 retained rows), with a shared 256 KiB safety
  bound. Oldest finished or uncertain reports (including ACKed-but-unmatched sends) may be evicted, with a
  per-agent counted gap: “N older messages no longer tracked — they may have arrived”. Eligible history of
  gone agents leaves first. Eviction changes no native queue, attribution, Clear permission or delivery
  authority, never replays/resends, and a retired delivery lookup remains unknown/indeterminate, not “not sent”.
  Reporting history must never refuse new work. Local `recorded`, `dispatched`, `running` and unresolved
  `choosing` rows are protected: only 32 protected live rows for the selected agent, or solely protected live
  payloads exhausting the shared byte bound after every eligible report has left, may refuse a new admission.
  Such refusal says that nothing was sent and identifies the live-work bound; the existing client-local
  submitted-text recovery is unchanged. The gap is a hint inside an existing combined Queue, never an item,
  Queue count, five-item fold member or a reason to create a Queue by itself; full retained-history details
  also expose the count. No new ledger or persistence is introduced.
  This is not an adapter-wide exactly-once guarantee or new persistence.
  Post-send UI notification/publication failures are separate reporting failures, never grounds to report
  an acknowledged native send as “not sent” (see core protocol, Composer).

## 4. Observation: item stream

A per-viewer credited stream of JSON records (core addition §9.1). P3 confirmed it at 200 agents × 3 viewers (§8).

- **Attach:** `resource.attach {resource, items: {after?: {epoch, seq}}}` → `{stream, epoch, initial: "continue" |
  "reset"}`. `continue` only if `after.epoch` is the current epoch and `after.seq + 1` is still retained; records
  then start at `after.seq + 1`. Otherwise `reset`: a snapshot at a cut, then only records after it. The provider
  gets `stream.open {…, channel: "items", after?}` with terminal-stream credit, window and `slow_consumer` rules and
  no dimensions. UTF-8 JSON Lines, ≤ 64 KiB per whole record; a line may span frames. A viewer opening many streams
  (first paint, reattach after a restart) windows its attaches under the core's limit of 128 in-flight requests per
  connection rather than sending them all at once.
- **Records:** `put {seq, kind, id, rev, value}` (whole entity); `append {seq, kind, id, base, rev, field, text}`
  (applies only if the current `rev` is `base`; `field` is a JSON Pointer to an existing string) or, for a bytes field,
  `append {seq, kind, id, base, rev, field, bytes}`: `bytes` is one base64 chunk that the consumer decodes and appends
  to the field's byte buffer. String append never applies to a bytes field, and base64 text is never concatenated (the
  chunks `/w==` and `AA==` are the bytes `ff 00`, not the string `/w==AA==`); a `put` carries a bytes field as one
  base64 encoding of the whole buffer; `remove {seq, kind,
  id, rev}`; `notice {value}` (live only, no `seq`; never retained or replayed: a viewer drops live notices from an
  earlier epoch once it installs a new epoch, however the records were chunked); `snapshot {phase: begin, epoch, coverage, session?}` …
  `snapshot {phase: end, seq, session?}`. A native first chunk with no prior entity arrives as a `put` of a typed
  base, then `append`s. Every record names its kind in `"op"` and carries exactly these fields; there is no other
  record shape and no dual acceptance (the P3 prototype's `reset`/`snapshot_end`, `remove` without `rev` and string
  values do not carry over):

  ```jsonc
  {"op": "put", "seq": 812, "kind": "message", "id": "m41", "rev": 3, "value": {"position": 40, "role": "assistant", "content": [{"type": "text", "text": "Runn"}], "final": false}}
  {"op": "append", "seq": 813, "kind": "message", "id": "m41", "base": 3, "rev": 4, "field": "/content/0/text", "text": "ing…"}
  {"op": "append", "seq": 815, "kind": "terminal", "id": "x2", "base": 7, "rev": 8, "field": "/output", "bytes": "/w=="}
  {"op": "remove", "seq": 814, "kind": "tool", "id": "t9", "rev": 5}
  {"op": "notice", "value": {"severity": "warn", "text": "rate limited"}}
  {"op": "snapshot", "phase": "begin", "epoch": "e8", "coverage": "all_retained"}
  {"op": "snapshot", "phase": "end", "seq": 951}
  ```
- **Snapshot cut.** The adapter takes **one serialized cut**, sends `snapshot begin`, a `put` per retained entity as
  of that cut (no `seq`), `snapshot end` with the cut's `seq`, then every later change in order. Changes during the
  snapshot are buffered within the declared bound; past it the stream closes with a gap and the viewer installs
  nothing. The viewer installs the snapshot only at `end`, and never continues from an unfinished one.
- **Replay.** A runtime's replacement replay (resume, child load) is fenced like a snapshot, with its own begin and
  end per replayed session; a truncated replay is never installed as authoritative.
- **Epoch.** `seq` is contiguous within an epoch; records carry no epoch. The epoch changes when the adapter loses its
  journal and on every session switch; an open stream then gets a new `snapshot begin` before any new-epoch record, or
  is closed. Entity identity is `(epoch, kind, id)`.
- **Order.** Timeline entities carry `position` (fixed at first publication); snapshots and viewers order by it.
  Revisions increase per entity; an `append` with the wrong `base` is a gap (reattach). Records at or below the
  applied `seq` are ignored.
- **Slow viewers** close `slow_consumer` and reattach from their last applied `{epoch, seq}`; others and native event
  draining never wait. Closure follows the per-stream rule within one stream budget shared by the connection, so it
  may end all of a viewer's streams at once. A viewer discards a partial line when a stream ends. Falling out of
  retention while attached ends the stream with gap reason `retention`; an unknown gap reason is a protocol error that
  still ends the stream. Adapters declare `items.retain_bytes` in facts. Optional `items.snapshot_buffer_bytes`
  is declared beside `retain_bytes`, `entities` and `entity_bytes`; absent means not declared, never zero.
- **Incompatible stream.** A viewer rejecting a malformed record or unknown op (`bad_record`), or data beyond its
  declared bounds (`over_bound`) must not reattach in a tight loop. The rejected record repeats on `continue`,
  and an over-bound entity can repeat inside a reset snapshot too. Back off and report **incompatible stream**,
  retaining the rejection detail: the viewer's limits may be below the producer's declared `items` facts, or
  an unknown op may come from a newer producer. Do not automatically relax bounds, skip the record, advance
  the last-good cursor or install a partial snapshot to appear recovered. Repeated unchanged rejections are
  not progress; retry must wait through backoff or a compatibility change.
- **Bounded display windows.** The bundled Agents pane is a display consumer, not a complete inventory replica.
  Its declared-bound clamp remains 4096 entities / 4 MiB (or the producer's smaller declaration). Instead of
  rejecting `over_bound`, it drops oldest timeline positions until the retained window fits, keeps following
  contiguous live records, and shows one short informational `Earlier messages not shown` notice for actual loss,
  deduplicated with typed producer/pane/publication gaps. Unknown `tail` coverage alone does not create that notice.
  A single entity larger than the byte bound loses its body with a display-only oversized-part
  note; a declaration too small even for that note retains no entity. Appends/removes for omitted history advance
  only the display cursor after structural/sequence validation, without retaining an unbounded omitted-id ledger.
  Snapshot windows install only at a valid `end`; partial cuts never replace the installed display. Window loss is
  `tail` coverage. Non-timeline state has an independent half-count/half-byte ceiling; it cannot evict the last
  timeline entity. State loss is separately counted as omitted control details and revokes native inventory
  readiness, never live following; the old per-loss counter labels are not separate presentation rows.
  A clean, current, epoch-matching attachment can still witness positive
  receipt or exact delivery-linked final message evidence without exhaustive control inventory. Stale, broken,
  unfinished or mismatched reconstructions cannot supply that witness. The pane distinguishes unconfirmed
  updates from omitted controls, offers a read-only **Refresh history** snapshot request, and retains the current
  displayed rows until a valid replacement cut. Refresh never sends native input or recreates producer-pruned history;
  an empty unknown tail shows available-content state without claiming either completeness or a proven gap.
  An actual timeline/body/envelope omission joins the one short gap notice without an invented count. Scope,
  position and attribution survive body clipping; tool-body omissions are visible outside collapsed details.
  Live age indices and running totals make head eviction amortised O(1); out-of-order snapshots use a bounded
  positional heap and sort the retained index once at a completed cut. Malformed records/unknown operations still report incompatible stream
  and stop after the existing bounded attempts. The strict SDK `ItemView` default is unchanged: protocol consumers
  that need full reconstruction still reject overflow without advancing their last-good cursor.
- **Coverage.** Adapters declare each snapshot's coverage: `all_retained` (every retained entity), `tail` (only
  recent history, including when native history is missing) or `state_only` (current state and pending requests,
  no timeline). `tail`/`state_only` is never shown as complete; current state and pending requests survive pruning.
  The shared Rust producer uses `Coverage::{AllRetained, Tail, StateOnly}` and `set_coverage`; adapters must choose
  honestly rather than rely on its `AllRetained` default after a new epoch.
- **Private Pi UI retention.** Native status/widget updates replace their natural key; title/editor updates
  replace their singleton state. The complete entity ID fits the journal's 128-byte limit; long native keys
  use fixed-size SHA-256 identifiers in a separate namespace from literal short keys, retaining the canonical
  key unchanged in the value. Noninteractive `_ui` mirrors have an independent 64-entity / 64-KiB ceiling
  inside the unchanged shared journal bounds. They may evict only each other, never conversation/tool history;
  incoming conversation or native controls reclaim private UI space first. Their publication IDs are not keys
  for new history entries. The legacy Python bridge does not retain these methods as dialog requests.
- **Producer bounds.** An append must fit both its encoded record and the resulting entity's whole snapshot `put`.
  The shared producer's `append_text` / `append_bytes` return `too_large` before changing the entity, revision or
  sequence if either exceeds the record bound. Adapters must handle that refusal explicitly, never silently lose
  content or emit a snapshot that cannot fit the declared bound.

**Pi RPC updates.** Pi's delta-only `message_update` envelope omits a full message/partial snapshot. The adapter
normalizes its typed text/thinking/tool updates and usage onto the most recently **started** assistant entity,
only while that exact current start is still open and retained. It never falls back to an older open row after
current completion, nor adopts an unmatched legacy full update as a start. A legacy identity overwrite makes
an identity-free update unknown, not permission to guess another target. Full-message updates retain their normal identity path. An update without a retained open
assistant (or with an unsupported/invalid delta) is ignored and marks item coverage incomplete; the optional
`data.agent.diagnostics.ignored_message_updates` is a saturating bridge-lifetime refusal count, absent when zero.
Native partial JSON argument fragments remain unknown argument objects until the final toolcall event. The
current assistant's native working draft is independently bounded to 512 KiB encoded /4096 native slots; large
text/argument sources retain prefixes plus byte counts, never generated display notes. Thus live minimum-form
overflow does not change subsequent native indices or cumulative omission counts. Capacity refusal freezes the
draft with an explicit plain note; end, observed terminal settlement/abort, a new assistant start, epoch change
or process exit clears it. A late typed delta after terminal settlement is dropped and reported once visibly.
A core-link reconnect intentionally keeps the draft: Pi and its native stream have not restarted. The journal
bounds are unchanged. These are observed-output normalization/diagnostics, not model input or sender evidence.

**Pi display previews.** An oversized message keeps one message entity and its content order. Supplied thinking
uses the shared backing-fragment projection below before this fitter runs. Tool calls and ordinary text reserve
space before remaining inline thinking; shortened inline parts carry a grapheme-safe beginning (at most 48 KiB)
and a plain note. Whole-group capacity refusal retains only a small labelled preview, not an invented full copy.
Thinking loss says `This thinking is no longer retained here: N of M bytes kept`, using exact original/shown
UTF-8 bytes, never rounded sizes or an unverified promise of a full native copy. Removing only metadata produces
no text-cut note or preview counters, and does not switch a complete working prefix to count-only delta updates.
A tool-argument preview has `arguments: null`, never invented parsed arguments. Adapter-derived optional
`_preview_bytes` and `_preview_shown` count original/prefix UTF-8 bytes, not native token usage; a real cut note is
also in `text` for viewers unaware of these fields. The bundled transcript puts actual thinking loss only inside
its Thinking row, including when zero text bytes survived; no thinking-cut notice is emitted in the conversation.
Other ordinary preview notes remain outside bounded folds exactly once (stripping suffixes only in render-time copies),
and tools still render only from their separate Activity entities. Native record-cap omissions are more specific:
a tool's optional `native.record_bytes` is a witnessed **record** size, not an exact output-body size. The bundled
Tool Use Output cell shows only the short size with `warn` style; the tool row's expanded Details carry the
native-output location. The column is auto-sized (minimum 6 cells, priority 4), not fixed-width; the always-retained
Time column also sizes to its content (minimum 5 cells) rather than reserving 15. At 80 columns Output stays ahead
of secondary Status/Duration columns; at 40 it may still be omitted, with the pane's counted chip and
the row's Details providing the indication and location instead. Show mode keeps one dim size/location indication
inside the tool's own output block in both presentation profiles. Generated display notes never become native
tool output, a copied output suffix, or a separate conversation row. An oversized assistant record retains one short
dim `_display_note` **inside its reply at the text cut**, including an empty prefix. A complete small text body
within the bounded display window is retained without that marker when only later metadata is oversized.
Other roles do not receive a
fabricated record-cut text block. The repaired wire prefix itself contains no generated prose. An oversized
recognized `agent_end` repeats the run: it creates no display note and does not increment the collapsed size chip; relay-114
activity/settlement and bounded metadata recovery remain unchanged. Non-aggregate omissions keep one collapsed
`display_hint: "status"` notice counting **large records**, not distinct missing view items; repeated native
observations may therefore increase this record count without duplicating a tool or message. Hundreds of compact calls can
share a message; if even minimum representations cannot fit, a visible counted note identifies the excess calls.
Custom/notify text and restored messages use the same fitter. Entity/journal/history limits and explicit tail
coverage remain in force; no full native-history retention is claimed. See `../research/pi-content-previews.md`.

**Retained thinking fragments (Pi, Codex, Claude).** This is an adapter projection using existing items, not a
new core operation, native capability, persistence promise or increased limit. Only plaintext reasoning/thinking
actually supplied by a supported native observation/history source qualifies; Codex summaries are not unreported
reasoning, and Claude's transcript reader retains its existing explicit source/version/session qualification.

A thinking content part can carry `text_ref: {id, generation, epoch, part, chunks, bytes, kept, complete}` plus a
small readable `text` preview. `id` and `generation` are opaque strings; `part` is the original content index;
`bytes`/`kept` are exact original/retained UTF-8 byte counts. For zero-based index `i`, the backing entity key is
`(_content_chunk, "<id>:<generation>:<i>")`. Its value is `{group, generation, epoch, owner:{kind,id,part}, offset, text}`;
`group` equals the manifest's `id`. Optional `child` matches the owner. There is no top-level `id`, `part`, `index`
or `end` field in that value: index comes from the lookup key and byte length from UTF-8 encoding `text`.
Consumers validate value ownership, not just the record id. Unknown viewers retain the readable preview and
ignore private records. These are source text fragments, not extra conversation messages or native tools.

Each encoded backing value is at most 32 KiB, below the existing 64 KiB record limit. The existing 512 KiB
aggregate/count/control reserves and each adapter's smaller normal-data budget still apply to the whole group.
Adapters preflight the owner, complete group and larger old/new staging header, including whether admission
could succeed after reclaiming every eligible ordinary owner while preserving protected data. An intrinsically
unadmittable group falls back before any unrelated conversation is evicted. They publish backing records before
the manifest and remove whole owned groups on owner eviction/reset/replacement. Replanning an owned retained
reference preserves its verified backing data; its preview is not newly supplied complete text. A capacity refusal becomes a
truthful preview with original/retained counts, never a missing middle presented as complete. Opaque metadata
and duplicated native text mirrors are not retained at the expense of disclosed text. Streaming appends keep
a generation only when they extend the retained prefix; authoritative replacement changes it. Restores rebuild
from the already-qualified native history source; no native read is added on detail open.

The bundled Thinking row is closed/lazy by default. Explicit open resolves the current canonical group, checking
owner, scope, epoch, generation, lookup indices, count, consecutive byte offsets and total bytes before offering a
full copy. During append staging, the existing last fragment may already contain extra bytes: consume only the
UTF-8-boundary prefix needed to reach the old manifest's `kept` count. Extra bytes are allowed only in that last
referenced fragment; an overlong earlier fragment or a short total refuses assembly. Records beyond `chunks`
are not part of that manifest.
Complete copy has no former 16 KiB Thinking-prefix limit; detail rendering stays in bounded pages (at most 16 KiB
per page). Missing, stale, foreign, reordered offsets or inconsistent fragments refuse full copy and show an
unavailability notice only inside Thinking. Arrival order alone is not text order. Collapse removes detail/copy
publication when its last tracked invoking connection explicitly collapses. Identity is the core callback's
`caller` / `author` alias (Python SDK `ext.caller()["author"]`), never an argument or `context.client`; menu-to-popup
navigation keeps that identity. Current native TUI and OpenTUI entry points create one connection per window;
this is connection interest, not a general per-window identity contract. Metadata has a 32-entry / 32 KiB charged
LRU and at most eight connection interests per detail; an over-cap opener is refused. Missing collapse or reconnect
can leave bounded interest until LRU eviction/epoch reset, not an unbounded body cache or a disconnect acknowledgement.
The extension caches open/page metadata, not text bodies. The existing Thinking popup/menu provides the
non-lazy-client fallback. These commands never send native input.
Source loss still uses the exact-byte Thinking-only notice above; metadata loss is not text loss. See
`../research/whole-thinking.md` for implementation, bounds and qualification evidence.

**Partial publication.** An entity, including a message, may carry optional `incomplete: true` when the adapter
cut or refused part of its content to honor publication bounds. This is an explicit public indication that the
entity's published content is partial, not a claim about what the native runtime generated. Viewers should show
an incomplete/omitted indication; `final: true` does not make partial content complete. A fresh such flag on the
affected entity satisfies explicit refusal handling without an additional textual marker. A stale flag or a flag
on another entity does not witness this refusal. Publishing the flag is a separate successful record; it never
changes the failed append's atomic refusal. Facts' `incomplete` field list (§2) and requests' approval restrictions
(§5) retain their existing meanings.

**Entity kinds** (unknown kinds preserved and shown generically; `native` holds lossless extras; `thought` is only
reasoning the runtime exposes for display):
- `state` (id `current`): `state`, `run?`, `completion?`, `background?`.
- `message`: `position`, `role: user|assistant|thought|coordination|system`, `content`, `final`, `delivery?`, `origin?`,
  `at_ms?`, `cause?`, `participants? {sender_session, recipient_session, sender_message?, recipient_message?}` (native
  inter-session messages: observation only). `system` is for runtime/vqro notices, distinct from `coordination`;
  this observation role never authorizes a sender to inject system-role input (§3.2). A native `thought` message
  may carry optional `usage` in the same shape as `data.agent.usage`, only when reported by the runtime; absent is
  unknown, never apportioned or inferred from other usage.
- `tool`: `position`, `title`, `status: pending|running|completed|failed|cancelled`, `input?`, `content?`,
  `locations?`, `diff?`, `terminal?` (a display-terminal id, §6.6), `started_ms?`, `ended_ms?`, `duration_ms?` (the
  runtime's own elapsed time for the tool, a non-negative integer; only when reported, never computed by vqro).
  Optional `seen_ms` is a **bridge observation clock**, Unix epoch milliseconds when that bridge first observed
  the live tool-call start (an announced call, not proof execution began). It is set once, preserved on updates and
  snapshots, omitted on restored history and completion-only observations, and never recomputed/replayed after
  reconnect. It is not a runtime fact, start/end clock or duration; never copy it into `started_ms`, `ended_ms` or
  message `at_ms`. Missing/invalid local clocks stay unknown. A viewer labels this clock `seen` and draws it dim;
  a native start clock, when available, takes precedence. Pi tool items may carry `at_ms` from a native toolResult
  message's timestamp, with its exact `native.toolCallId` and `native.timestamp` witness retained. The bridge joins
  only one exact retained native call ID/name, live or restored; missing/ambiguous IDs stay unknown. This is the
  result message's runtime completion clock, not execution start/end or a measured duration. A viewer labels it
  `finished`; display precedence is native start (unmarked), native completion (`finished`), then observation (`seen`).
- `run`: id is the run referenced by `state.run`; `started_ms?`, `ended_ms?`, optional runtime-reported `usage`
  (same shape as `data.agent.usage`; absent means unknown). Native run/tool times and message `at_ms`
  are optional, evidenced timestamps; absence is unknown, never inferred from arrival time or completion order.
- `terminal` (display terminal): `output` (a bytes field: base64 in a `put`, decoded-byte `append` with `bytes`),
  `exit? {code?, reason?}`,
  `cols?`, `rows?`.
- `receipt` (id = its `delivery`): `delivery`, `stage`, `native?`, `run?`, `cause?`, `error?`; one entity per delivery, whose
  later stages are revisions of it.
- `compaction`, `request` (§5), `session` (id `current`), `association` (§6.5).
- **Children, tasks and plans** (beyond the main conversation; native evidence only; every field optional unless
  noted; absent is not reported):
  - `child` (id: the adapter's stable id for one native child run or thread), kept in the parent's stream:
    `parent` (a child id, or `null` for the main conversation), `depth?`, `name?`, `role?` (agent type), `status:
    pending|running|waiting|completed|failed|cancelled|unknown` (an unknown native value is `unknown`, kept in
    `native.status`), `model?`, `usage?` (as `data.agent.usage`), `started_ms?`, `ended_ms?`, `items: scoped |
    endpoint | none`, `endpoint?` (a resource id when the child is its own attachable agent endpoint), `native`
    (the runtime's own ids: thread, agent, task, tool-use, run ids and its status). `scoped`: the child's
    `message`, `tool` and `request` entities are in the parent's stream with `child: <child id>`; `endpoint`: they
    are in that endpoint's stream; `none`: only this entity.
  - `task` (background work the runtime runs: shell, monitor, workflow, async agent …): `kind?` (the runtime's
    word), `title?`, `owner?` (child id or `null`), `parent_task?`, `child?` (when the task is a child agent),
    `status: running|completed|failed|stopped|unknown`, `progress? {summary?, at_ms?}`, `started_ms?`,
    `ended_ms?`, `usage?`, `generation?` (the runtime's revision or sequence), `native` (task, run, tool-use ids).
  - `plan` (a todo or plan list; id per list, e.g. `current` or a native list id): `owner?` (child id or `null`),
    `items: [{id?, text, description?, status: pending|in_progress|completed|cancelled|unknown, active_form?,
    owner?, blocked_by?: [item ids], native?}]`, `update: whole | items` (each report replaces the list, or the
    runtime reports per-item changes), `explanation?`, `source: native | tool` (a runtime event, or a model tool
    call/result that carried it, with `tool?` naming that entity). The entity value is always the whole current list
    as the adapter knows it (each `put` replaces it, so snapshots are complete); `update` only names the runtime's
    granularity. For `items`, the adapter applies each native change to the item with that native `id`; a change it
    cannot attribute (no id, or an unknown one) makes the plan `incomplete`, never a guessed edit.
  - `goal` (a runtime's stated objective for a conversation or child; id per owner, e.g. `current` or the child id):
    `owner?` (child id or `null`), `objective?`, `status: active|paused|blocked|completed|unknown` (the native value is
    always kept in `native.status`; for example Codex `usageLimited`/`budgetLimited` are `blocked`, `complete` is
    `completed`; an unknown value is `unknown`), `budget? {tokens?}`, `used? {tokens?, seconds?}`,
    `updated_ms?`, `native`. A goal is not a plan: no plan items are derived from it.
  - Control is declared, never emulated (§6.5): caps `agent.child {actions: [interrupt | send | close …], items:
    [scoped | endpoint | none]}` with `agent.child {v, epoch, child, action, …}` for a child without its own
    endpoint. `send` is an `agent.send` to that child: its full argument set and every §3.2 and §3.4 rule apply
    (origin and attribution, render and framing, the literal rule, delivery, correlation, keys, guards and receipts),
    with `child` added. Cancelling a declared
    task or child uses `agent.object {action: cancel, kind: task | child, id}` (§6.5). Observing needs no action.
  - Coordination adds no inbox: a child's request is an ordinary `request` with `child`; inbox and coordination
    messages address agent endpoints only (a child with `endpoint` is one); child, task and plan activity is
    observation, never authority.
- `notice`: `position?`, `text`, `severity?: info|warn|error`, `native?`: a human-facing runtime notice that viewers
  show (with `position`, on the timeline). `severity` only when the runtime reports one; absent is unspecified, never
  inferred. Unlike the live `notice` record it is retained, with the normal entity and epoch lifecycle: a new epoch's
  snapshot replaces it like any other entity. Produced by the Pi bridge for native `notify`. For both the entity and
  the live record, an unknown or non-string `severity` is treated as absent.
  Both forms may carry the optional presentation marker `display_hint: "conversation_gap"` only when earlier
  conversation was actually omitted or could not be loaded. Viewers may replace it with one short informational
  "Earlier messages not shown" row, deduplicated with their own evidenced omissions; it is not required pre-submit
  context. Do not emit it for loading, complete history, or unknown completeness alone. Remove a retained gap notice
  when a complete replacement is confirmed. Unknown/non-string hint values are ignored (ordinary notice rendering
  remains). Native diagnostics can remain in `native`, separate from the short displayed notice.
- `startup` (id `current`, at most one per epoch): what the runtime natively reports about itself at start-up, for a
  viewer's start-up card. Every field is optional; absent means not reported, never guessed, and no terminal output is
  scraped. Fields:
  - `runtime {name, version?, version_source?}`; `model?` (string); `cwd?` (string);
  - `instructions?: [{path}]` (instruction/context files the runtime says it loaded);
  - `skills?: [{name, description?, path?}]` with `skills_scope?: available | loaded`: `available` is the runtime's
    catalog of skills it can invoke (a skill's body loads only when used); `loaded` only when the runtime reports the
    skills' content already in the agent's context. Pi's `get_commands` and Codex's `skills/list` are `available`;
  - `prompts?: [{name, description?, path?}]`; `commands?: [{name, description?, path?, kind?}]`;
  - `plugins?: [{name, enabled?, version?, path?}]`; `mcp?: [{name, status}]` (`status` the runtime's own word);
  - `extensions?: [{name, kind?: extension | plugin | mod | hook, path?, description?, scope?: user | project | session,
    state?: available | installed | loaded | enabled | active, transforms?: [input | tool_calls | system_prompt]}]`: code
    that runs inside the runtime (Pi extensions, Codex hooks/plugins, Claude hooks/mods), only as the runtime reports
    it; `description` (≤1024 bytes) may describe an admitted integration's own declared behavior, never guessed
    from another extension's name or path. Pi identifies vqro's own testing plugin only through its validated installed
    path plus native command/skill load evidence, then describes its setup-policy instruction notes; other extensions
    remain loaded without inferred behavior. `transforms` is what that kind of item can change by the runtime's own documentation, absent = unknown. An
    adapter that sees only part of them (Pi lists only extensions that register commands) says so in `incomplete`;
  - `sources?: {<field>: <source>}`: provenance per top-level field, e.g. `"rpc:get_commands"`, `"cli:--version"`,
    `"vqro:launch"` (a fact vqro itself recorded, such as the launch folder), `"rpc:initialize"`. A field that the
    runtime did not report itself (any `vqro:` fact, such as a launch `cwd`) is published only with its `sources`
    entry, so it never reads as runtime-reported;
  - `incomplete?: [<field>]`: a list cut to the bounds, or an inventory that errored (then the field is absent);
  - `native?`: bounded extras.
  Bounds: each list ≤ 256 entries; `name` ≤ 128 bytes, `description` ≤ 1 KiB, `path` ≤ 4 KiB, `status`/`kind` ≤ 64
  bytes; the whole entity within the entity bound. Strings are never shortened: an over-bound `path` or `description`
  is omitted from its entry, an entry whose `name` is over-bound is omitted, and a list longer than its bound loses
  entries from its end; each such field is named in `incomplete`. A viewer's own clipped display label is never an
  open or copy target. Inventories that arrive late update the entity in place (a new `rev`); a new epoch's snapshot
  replaces it. Paths are as the runtime reports them (absolute or as given), on the runtime's own host; they carry
  no evidence of which machine that is. Viewers copy them, and offer to open one only through a route positively known
  to reach that host (never by assuming the viewer's or the core's machine is the runtime's).
- Kinds starting with `_` are implementation-private state (for example the Pi bridge's `_ui`): retained in the
  stream, which viewers need not show (a debug view may), and not part of this contract.

## 5. Requests

A request is an entity plus a summary in facts: `{request, revision, method, title, params, choices?, schema?, scope,
status: pending|answered|cancelled|expired, expires_at_ms?, incomplete}`. `scope` is exactly one of `{session, run?,
subject?}` or `{operation}` (e.g. authentication before any session); it is independent of foreground state.

| `method` | Response (every method also accepts `{action: "cancel"}`) |
|---|---|
| `permission` | `{choice}`; each choice has `effect: allow_once\|allow_always\|reject_once\|reject_always` |
| `choice` / `confirm` / `text` | `{choice}` / `{value: bool}` / `{value: string}` (`multiline?`) |
| `form` | `{action: accept\|decline, content?}`; `schema` is a JSON Schema object |
| `url` | `{action: accept\|decline}`; accept is consent to navigate, not completion |

- Declared: `agent.respond {methods: [...], scopes: [session | run | operation ...], background_requests: true |
  false}`; `background_requests: true` means requests outside the foreground run can be pending at the same time.
- Optional `agent.respond.native_timeout` describes the native request-expiry capability:
  - `"none"`: the runtime does not expire these requests natively (Codex). Scope/lifecycle invalidation still
    applies; this is not a promise that a request survives its session or run.
  - `"unrepresentable_positive"`: positive native timeouts exist, but their deadline cannot be represented
    faithfully as `expires_at_ms` (Pi's relative UI timers below). Such timed requests are cancelled once and
    reported unrepresentable, never assigned an invented deadline; untimed requests remain answerable.
  - An absent or unknown value means unknown, not `"none"`; clients must degrade gracefully.
- `agent.respond {v, epoch, request, revision, response}`. The adapter validates epoch, revision, `pending` status,
  expiry, that the scope is still live and that the response itself is valid (choice, schema, enum, range), and only
  then claims the revision: the **first valid answer wins**; anything else is `rejected` (`stale` or `invalid`) before
  any native write. A reused native request id never reuses a standard `request` identity within an epoch. Cancel is
  distinct from denial, `false` and empty text.
- `accepted` only with a native acknowledgement, else `dispatched` (Pi UI responses today).
- After reconnect the adapter verifies, reissues or cancels pending requests; an unknown native outcome is never
  assumed resolved. Unrepresentable and unknown methods are cancelled once and reported, never auto-approved. An
  `incomplete` request is never approved; if its full entity exceeds the entity bound it is cancelled as
  unrepresentable. Who may answer is the coordination layer's concern.

**Pi example (A1).** Native UI dialogs carry no evidenced session, run or parent operation. Each gets its own
adapter-minted dialog operation and `scope: {operation}`; declare `agent.respond.scopes: ["operation"]` and
`background_requests: false`, not a foreground association inferred from arrival time. Answers stay `dispatched`:
the native UI response has no acknowledgement. A dialog with a **positive native relative timeout** is cancelled
once and reported unrepresentable: its timer starts before emission and Pi exposes neither the absolute deadline
nor silent timeout cancellation, so the adapter cannot faithfully set `expires_at_ms` from receive time. Untimed
dialogs remain answerable; nothing is auto-approved.

## 6. Modules (declared per resource in `caps`)

1. **Native queue.** `agent.queue {v, epoch, action: list|clear|withdraw|replace, id?, content?}`; facts `queue:
   [{id?, mode, preview}]`. `clear` returns removed content once; null ids allow list and clear only. Native ids are
   distinct from delivery ids; an emptied queue never proves insertion.
2. **Sessions.** `agent.session {v, action, …}`; each action is declared separately. Results are published in facts
   before the reply. A switch keeps `rN` and starts a new epoch.

   | Action | Args | Result |
   |---|---|---|
   | `new` | `cwd?`, `roots?`, `config?` | `{session}` |
   | `resume` | `session` (never sends a prompt) | `{session}` |
   | `fork` | `session?`, `at?` (an advertised position) | `{session}`; invalid position rejects |
   | `list` | `page?` | `{sessions: [{id, title?, cwd?, updated_ms?}], next?}` |
   | `close` / `delete` | `session` | ends the conversation's work / discards retained data |

   Session connection descriptors (MCP servers) are not part of v0.
3. **Config and commands.** Facts `data.agent.config` and `data.agent.commands`, republished on change, cut with
   `incomplete` over the facts bound.
   - Config options: `{id, label, description?, category?, type: select|boolean|string|number, value, choices?:
     [{value, label, description?, group?, status?}], choice_status?, value_label?, omitted_choices?, rev}`; `category` is open (`model | mode | thought_level | _…`).
     Optional choice `group` is a presentation label: consumers may group choices while preserving the same
     option id, values and revision. `choice_status:"switchable_now"` explicitly reports current native
     availability by default, not a promise of credentials, billing or future availability. A choice's optional
     `status` overrides that default. `not_usable_with_account` reports a known named-account input restriction:
     native selection can exist while new input would be refused, so the adapter refuses that setting with an
     explicit account/action explanation. Missing or unknown statuses are not inferred. `value_label?` names the current read-only value even when absent from
     selectable choices (including catalogue cuts); it never inserts that value into choices. These optional
     presentation hints are ignored by older consumers. `omitted_choices?` counts undisplayed native models;
     the adapter also retains a plain-text exact omission notice when bounding the complete published facts.
     `agent.configure {v, id, value, rev?}`: a stale `rev` or a value outside `choices` rejects before any native
     write; `observed` only once the runtime reports the new value, else `accepted` or `dispatched`. A change that
     alters what a declaration means bumps `caps.rev` (§2.4). A native future-turn override may report
     `pending: true, applies_from: "next_turn"`: `value` is the accepted future intent, not proof of an applied
     native setting. Keep actual `session.model` separate; clear pending only on matching native readback,
     reporting mismatch/unknown rather than inferring from the request or acknowledgement. Declare the
     readback's scope (for example current configured model, not per-turn execution telemetry). Unknown
     `applies_from` values remain unknown, never an immediate-application promise.
   - Advertised commands: `{name, description?, input?: {hint}}`. `agent.command {v, name, args?}` runs only an
     advertised name; `args` is a string. Slash text inside a send is never executed (§3.2).
     Pi 1.5.2 manual compaction reports `compaction_start/end` with `reason: manual`, followed by the
     `compact` RPC response; older `auto_compaction_start/end` remain recognized. Positive compaction
     activity is working, not unknown configuration activity. The command remains interlocked through
     its native result/readback; a failed or lost readback does not invent idle or success. The composer
     updates one bounded existing row from requested to Compacting…/Finishing… and one retained done or
     failed result with its native reason and collapsed Details. Exact Pi no-op reasons (`Already compacted`
     and `Nothing to compact (session too small)`) remain native failures internally but display a dim
     `No change` / `/compact: nothing new to compact`, without a retry or unnecessary next step.
     Command Details describe command stages, never message delivery or editing. A live stream break
     revokes a previously reported in-progress row; only fresh evidence can restore it.
     Standalone compaction uses ordinary `notice` text plus bounded typed `content` for actual collapsed
     Details; the visible headline includes its native failure reason. `display_hint: status` alone never
     means an oversized record: that special case also requires `native.kind: oversized_record`.
     Transport loss remains explicitly
     unconfirmed with a next step; it is never silently retried or presented as completed.
4. **History.** `agent.history {v, page?}`: retained native history as snapshot records from one frozen history cut,
   in bounded pages, with coverage and gaps; the last page gives the live `{epoch, seq}` at that cut. Separate from
   `resume`; supported only where the adapter can prove the cut.
5. **Children and background.** Every child is a `child` entity (§4) in its parent's stream. A child with `items:
   endpoint` is also exposed as an endpoint with its own `rN` and `caps`; an `association {child, relation,
   controls}` entity links them. A `scoped` or `none` child has no endpoint: its parent declares what it can do to it
   through `agent.child`, and its items carry `child`. Background work is a `task` entity. A child's native controls stand alone: nothing (prompt, resume,
   close, config) is inferred from the root, and a child may allow cancelling its own tool or terminal without
   allowing session cancel. Parentage does not prove that cancelling the parent cancels the child. `agent.object {v,
   epoch, action: cancel, kind, id}` cancels one declared item; an accepted cancel is not an observed end.
   Its generic cap metadata is `agent.object {actions: [string], kinds: [string]}`; for example
   `{actions: ["cancel"], kinds: ["task", "child"]}`. Clients ignore unknown list values; an absent cap means
   unsupported. A declaration does not itself require a per-item pane button.
6. **Display terminals and content.** Agent-owned terminals are `terminal` entities (§4); they are not backend
   terminals unless the adapter publishes one; `agent.object {action: cancel, kind: "terminal"}` stops one if
   declared. A `tool.diff` is a list of `{path, kind: add | modify | delete | rename, old_path?, before?, after?,
   patch?, binary?}`. ACP v1 client services (`fs.*` with an explicit host and buffer source, `terminal.*`) are
   reserved, separate from display entities.
7. **Stop.** `agent.stop {v, covers: [...]}` asks the runtime to end this endpoint; declared `covers`
   (`foreground`, `queued`, `background`, `children`) and `waits: exit | none` (§7). Reply data **must include
   `covers`** for what this call applied, equal to or narrower than the declaration, never wider. If the adapter
   cannot establish effective coverage from native evidence, include `covers_evidence: "requested"`: those covers
   describe the requested scope, not proof that the covered work stopped. Acceptance and coverage alone are never
   end evidence.
8. **Reserved names, no v0 semantics:** `agent.authenticate`, `agent.blob`, rewind/checkpoints.

### 6.9 Claude execution-host restart (provider-specific, provisional)

A route-1 Claude bridge may declare `claude.restart` for its one owned process. This is an
execution-host operation, not a native Claude account-switch API or a stable cross-runtime v0 module.
It uses `resource.invoke` on that endpoint with
`{v:0,epoch,session,account,episode,target:{account,ref,host,revision},allow_background_loss?:false}`.
`ref` is an opaque host-keychain handle, never a token. Credential `target.host` is the backend
provider name (one backend provider per execution host), NOT the per-agent runtime host resource ID.
Resolve authenticated runtime `provider.host` through exact `resource.list`: its immutable host
resource's `provider` is the backend execution domain. Never use `data.agent.host` or guess a machine
from paths. Routing/claim hosts remain the per-agent IDs. Named initial launch pins `resource.spawn.provider`
to the credential backend and checks the authenticated host mapping before helper lookup; legacy
per-agent credential-host registrations refuse with re-registration guidance, never automatic remapping.
Named helper-selected startup and each owned replacement publish nonsecret
`_claude.credential_binding:{account,host,ref,epoch}` for that process. This is the configured reference,
not authenticated native identity. It must match the current epoch/account; registry rebindings do not
reattribute the old child's limits or usage to a new reference. Cutover refuses a rebound/ambiguous source;
conversation charges, episode tombstones and existing exclusion clocks are not reset by relabeling.
Windows does not declare `claude.restart`; named credential startup refuses before bootstrap/helper work,
while the existing defensive restart refusal and shared-login launch remain.
The whole admitted authenticated-host lookup is bounded by the absolute effect deadline,
including SDK pre-send byte-budget waiting. Expiry refuses before helper/owned-stop effects and
releases admission so EOF/signal lifetime publication cannot be stranded behind that read-only RPC.
Common checks the current registry revision for singleton as well as multi-target claims, validates
the frozen source/target route before committing any source block, and keeps original evidence
clocks, existing unknown reservations and rejected tombstones on ambiguity.
Under admission fencing the
adapter compares the exact source epoch, observed session, configured account and latest native
limit episode; it stops only its child, observes exit, and invokes its configured private helper once
with `claude --resume <exact session>`. Unknown effects never authorize retry, fallback or replay.

`allow_background_loss` is a boolean, default false. False refuses with a reported reason such as
`background_work` if the complete fresh native background level is unknown/incomplete or contains
running tasks/subagents. True permits restarting despite that background work. The adapter interprets
only this execution flag, never account policy or protected claims. The accounts callback passes true
ONLY for an explicitly clicked OFFER with protected current-owner authority and
`claim.authorization.background_loss_disclosed:true` proving that the pane showed
**background work may be lost**. AUTO treats an absent protected disclosure field as false, refuses
true/malformed values, and always passes the execution flag false; no duplicate root/caller flag supplies authority. NOTIFY never restarts.

AUTO additionally requires native turn-over/idle with a retained positive latest subscription-limit
episode, an empty **vqro-owned input ledger**, and a complete fresh native background level with no
running work. The vqro witness is `data.agent._claude.input_ledger
{v:0,source:"vqro-ledger",epoch,complete:true,pending:0}` with an epoch matching the agent;
`pending` includes own input reservations not yet terminally correlated, including unresolved old epochs.
OFFER also requires this complete empty ledger: there is no accepted-input-loss override. Native
`background:[]` is published only after a complete actual native background level (`tasks:[]`), bound by
`_claude.background_level {v:0,source:"native:background_tasks_changed",process_incarnation,revision,complete:true}`
with positive revision and the current `data.agent.host.incarnation`. The producer generation-fences its
continuous observer and invalidates the process-scoped level on loss or replacement; missing, nonempty or
malformed levels stay unknown. Required `incomplete` cuts/malformed evidence cannot be treated
as complete. The native queue stays unknown when native APIs do not establish completeness; neither
idle, a user-send count nor a partial interrupt receipt is represented as native `queue:[]`. Unknown,
cut or malformed required evidence means no AUTO yet; coordination may reconsider the retained episode
at a later qualifying idle within its once-only and hourly budgets. The producer invalidates the
retained episode on any newer turn start/result, allowed-rate observation, new epoch/process, and
conservatively before reserving new valid input. No timer invents native recovery.

Reply data distinguishes `started:true` (successful native control initialization), `requested_session`,
`resume_confirmed`, optional native-observed `session`, configured target `account`, and new `epoch`.
The requested session is never substituted for native confirmation. A healthy initialized process
without session readback is labelled **resumed session <id> on account B (not confirmed)**; AUTO may
then submit its one new visible vqro-labelled continuation, never old input. The shared accounts layer
owns that protected intent and continuation; the native restart operation does neither.

## 7. Lifecycle evidence

| `lifecycle` | Evidence (only) |
|---|---|
| `live` | `available`, facts present |
| `stopping` | a stop was accepted, no end evidence yet; a refused stop returns to `live` |
| `disconnected` | `available: false, stale: true` (provider or bridge gone), no end evidence |
| `unknown` | the host is gone and does not declare `owns_lifecycle`: the endpoint may still run elsewhere |
| `ended` | the native runtime's own end report for this endpoint, or the end of a host that declares `owns_lifecycle` (terminal `finished` with `exit`, `resource.gone` `exited`/`killed`/`closed`) |

- Interrupt ends the current turn (§3.3); stop ends the endpoint (`agent.stop`, §6.7). An idle completion is never end
  evidence. A viewer, bridge or terminal closing proves only that object's lifecycle.
- At stop or end, runtime-held input is `dropped` only if the runtime reports it, else `unknown`. Nothing is resent.
  A reconnect never undoes `ended`.
- What vqro does with a disconnected or ended endpoint (retention, tombstones, retire, handover) is coordination
  (`coordination-v0.md` §6).

**Customization (input transforms and management).** Optional, from native evidence only:
- `data.agent.input_transform {state: none | may, names?: [<name>…], names_complete?: bool}`: `none` only when the
  runtime runs no code that can change input (for example Pi launched without extensions); `may` when it does.
  `names` are the transforming items as the runtime identifies them (its name, or its native key where it has no
  name); `names_complete: false` (or absent) means others may exist that the runtime does not name. Absent means
  unknown; `none` is never derived from a missing, partial or failed inventory.
  Freshness: `none` and `names_complete: true` must hold *now*, proven either by something that cannot change
  during the agent's life (for example the launch configuration: Pi started without extensions) or by an inventory
  the runtime invalidates when it changes. An inventory read once, with no change notification, is history: it may
  name items, but it never supports `none` or a complete list later; the state is then `may` (names incomplete) or
  absent. No per-send read or polling is required: an adapter that cannot prove freshness simply says less.
- Caps `agent.customize {<kind>: {ops: [list | enable | disable | install | remove | reload …], effective: now |
  next_turn | next_launch}}` for kinds `skill`, `template`, `extension`, `mcp_server`: what the runtime natively
  supports. A declaration is not an action; vqro never emulates an op the runtime lacks. An adapter declares only ops
  whose timing it knows (for example just `list` / `now`); ops with different timings may be declared separately
  later.

**Availability (live but blocked).** An optional fact next to `lifecycle`:
`availability {state: available | blocked, reason?, retry_after_ms?, native?}`, declared in caps as
`agent.availability {reasons: [...]}`. Absent means unknown; consumers never infer `blocked`.
- An adapter publishes `blocked` only from the runtime's own report, and only if the runtime also gives a native clear
  (an "available again" or end signal, or the end of the turn the block is in). A block that would clear only when the
  next prompt arrives is not published (a coordinator holding that prompt would wait forever); it may be displayed.
- `reason` maps the runtime's own class 1:1 (`rate_limited`, `quota`, `auth`, `overloaded`, or a `_`-prefixed
  runtime-specific class such as Pi's `_retrying`), never derived from error text. Unknown reasons still mean blocked.
  An unknown `state` is unknown, i.e. treated as absent.
- `retry_after_ms` (relative) only when the runtime gives one; it is shown and never clears the block.
- `blocked` clears on that native clear, a successful completion, or a new incarnation or epoch; never on a timer.
  `native` carries the runtime's own words, bounded.
- Coordination holds mail for a blocked agent (`agent_blocked`, `coordination-v0.md`) and resumes it when the fact
  changes; nothing is retried or replayed.

## 8. Bounds

Every read is bounded by count, bytes and work. Stream numbers are P3's measurements (200 agents × 3 viewers plus a
stalled and a slow viewer, at 400, 4,000 and 10,000 records/s, with a session switch on 50 agents and an adapter
SIGKILL: identical reconstruction, 0 errors; one run each on a shared 8-core set):

- retention 128 KiB per agent: the prototype's retained log plateaued at exactly 200 × 128 KiB = 26.2 MB (about
  580 records, 12–290 s depending on rate); this is a journal measurement, not the shared producer's full
  slow-viewer memory bound;
- while one viewer was slow or stalled, the other viewers' p99 latency stayed 3–11 ms;
- core RSS ≤ 62 MB with 600–678 streams; runtime RSS ≤ 98 MB; core CPU ≤ 44% of one core at 10,000 records/s;
- C3's `e2e-item-streams` gate (shared producer, 200 agents; receipt `7b4b3cf`) covers a stalled viewer holding
  all 200 streams and provider-side `retention` gaps while attached (40–44 per viewer, burst agents with 8 KiB
  retention). All viewers reconstruct 200/200 identically with zero reconstruction/protocol errors; healthy
  viewers' sampled p99 is 8–12 ms. The run also records 1200 `attach_errors` per viewer, not a zero-refusal claim.
  Evidence: `program/impl/c3-evidence/`.

| Item | Per entity / record | Aggregate |
|---|---|---|
| Ids | 128 B | — |
| Facts `data.agent` | 64 KiB | provider-v0 resource budget |
| Stream record / entity | 64 KiB / 64 KiB | per endpoint, declared in `items`: journal `retain_bytes` (default 128 KiB), optional `snapshot_buffer_bytes` (shared producer default 1 MiB), retained entities `entities` and `entity_bytes` in aggregate (defaults 512 and 512 KiB), receipts and request maps. During slow snapshots, journal payload is bounded by `max(retain_bytes + snapshot_buffer_bytes, max_record_bytes)` (one whole record is always retained), **plus old shared entity versions** held by snapshot cuts; also charge current entities, indexes, cursors and readers. P3's 26.2 MB is the journal alone, not this sum. Item streams ≥ agents × max viewers per provider (`limits.max_item_streams`, §9.2); per-viewer connection stream budget 1 MiB |
| Receipts | — | ≥ 256 per endpoint |
| Pages (history, session list) | ≤ 64 items, ≤ 256 KiB | — |

The shared producer's post-cut journal buffer is per endpoint (per agent), shared by snapshot cursors, not a
copy per viewer. While a cursor is mid-snapshot or catching up, the agent's journal is bounded by
`max(retain_bytes + snapshot_buffer_bytes, max_record_bytes)`: the newest whole record is always retained,
including when custom retention/buffer budgets sum to less than the record bound (64 KiB). At defaults this is
128 KiB + 1 MiB. Each mid-snapshot cursor also retains its cut's
old entity versions, at most `entity_bytes` (default 512 KiB) beyond the current entities. Thus one viewer stalled
during first paint can hold up to `agents × (snapshot_buffer_bytes + entity_bytes)` extra encoded payload:
**300 MiB (about 315 MB)** at 200 agents with defaults, not a measured RSS cap. Size the buffer with this sum in mind.

Those holds release when the streams close (`slow_consumer` or explicit close) or the cursor gets `retention`;
a lost post-cut record produces that gap before another snapshot piece is emitted. An epoch change immediately
releases old journal pins; old-cut versions release when the cursor next runs or closes. Account **journal
retention + post-cut buffer + old shared versions**, plus current entities and adapter/transport overhead; none
may grow beyond its declared entity, cursor, journal and connection bounds.

## 9. Core additions (generic)

1. **Item channel on streams** (§4), with gap reason `retention`; an unknown gap reason ends the stream as a protocol
   error instead of leaving it silently open (today `src/provider_client.rs:370`).
2. **Stream capacity sized to agents × viewers** (P3), per provider. Today the core caps a provider at 512 streams
   (`src/provider_wire.rs:193`), so 200 × 3 = 600 failed: 43–45 agents per extra viewer never attached. A provider
   declaring item streams accepts at least `agents × max_viewers` (target 200 × 4 = 800) through a separate
   item-stream budget, `limits.max_item_streams` (SDK default 1024, core cap 8192, the granted value reported back at
   registration), separate from terminal streams. **Stream opens do not count against the effect limit**: the Rust
   SDK's 64 in-flight requests (default, configurable, `src/provider_client.rs:106`; the core admits 128 provider
   calls, `src/provider_wire.rs:23`) turned first paint and every reattach after a restart into retry storms.
   `stream.open` gets its own concurrency budget.
3. **Caller attribution in `effect.invoke`**: `author` carries the recorded fields `author`, `actor`, `principal`,
   `initiator?` and `label?` as defined in `coordination-v0.md` §3 (P2: Rust `EffectRequest` and Python `Effect`
   expose them), so an adapter can record who acted; adapters treat them as data, not authority.
4. **Causality fields** (§2.5) on effects and effect events, passed through unchanged.

## 10. Out of scope (v0)

Inboxes, grants, names, teams, pause (`coordination-v0.md`); operation permissions and sandboxing; physical
suspension; exactly-once; rollback of files or tool effects; MCP.
