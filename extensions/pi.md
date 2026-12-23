# Pi: launcher and settings

`pi` owns **New Pi agent** on the tab bar and prefix `a` (normally Ctrl-g then a). It launches the installed `python3 -m pi_bridge -- <configured argv>` through public `resource.spawn` with `bridge:true`; the backend, not this extension/core, owns execution.

`doc/settings/pi` defaults to:

```json
{"runtimes":[{"name":"pi","argv":["pi1","--mode","rpc"]}]}
```

The default bridge launcher is host-resolved `python3 -m pi_bridge`, never the core's interpreter path or an OS
choice inferred from the core. A runtime entry may configure `bridge_argv` (for example `["py","-3","-m","pi_bridge"]`
for its Windows host, or a host-installed wrapper) and `bridge_env` (for example a host-side `PYTHONPATH`). These
arguments/environment resolve on the terminal host. A configured launcher does not inherit the core's module path;
the unchanged local default still supplies the locally installed extension directory. Remote endpoint reachability
is a separate, unimplemented concern; these settings do not make remote bridges supported.

Configure it through Settings → Extensions → Configure Pi runtimes, or the `pi.settings` palette command. The input accepts the JSON list of `{name, argv}` entries. Argument vectors are literal, never shell strings. For scripts, use **`pi.new {model:"provider/id"}`**: exactly one profile with a matching literal `--provider` wins; only when none match, exactly one provider-neutral profile wins. Multiple matches at either tier refuse; differently pinned profiles are never eligible. `runtime` explicitly disambiguates; it cannot override a conflicting provider pin. Labels and configured default models never break ties. No profile is synthesized or settings changed. See the [one launch recipe](../docs/recipes/pi-launch-settings.md).

Without a qualified model, existing explicit-runtime/single-default rules remain; a no-model interactive invocation keeps the ordinary runtime picker. `vqro run` / `vqro call command.invoke` select script interaction regardless of TTY or `context.layout`; placement context cannot open a chooser. Pre-effect refusals say nothing launched and carry bounded choices plus one display-only `data.next` action/literal argv, rendered as one separate `next:` line. No compatible profile points to `pi.configure` help, never a different-provider launch. Invalid settings fail before execution. Bridge terminals get unique `pi-bridge-<suffix>` names; tabs/sidebar display `<agent name> <id> bridge` while the agent is observed.

Qualified intent is passed as explicit native `--provider` and `--model` arguments after compatibility checks. Provider pins are never silently changed; thinking remains independent. Legacy unqualified selectors keep native Pi resolution and the existing configured cross-provider check; vqro never infers a provider from a model name. Configured argv is not a model catalogue or authentication promise. Every post-spawn reply (including starting, partial setup and later finish) carries `launch_selection:{runtime,source,provider?}`. Notices show the selected name plainly, e.g. `r2 started · Pi (Opus 5.5)` or `r2 started · setup unconfirmed · fake`. Scripts match structured `launch_selection` / `setup_confirmed` or the leading `<id> started` completion state, never the display label. A separate loud warning reports unavailable/unconfirmed/paused finish notices without changing that completion-state text. This is intent, separate from actual `configuration.observed`.

For a qualified model, named-account candidates must declare the same base provider before automatic ranking/rotation or the account picker. Omitted account retains existing ask/capacity/round-robin policy. With no registered Pi accounts and the default ask policy, it keeps the existing shared-login default; this is not evidence of authentication. A nonempty Pi registry with no compatible account instead asks/refuses, never silently choosing shared login. `account:"normal"` explicitly chooses shared native login. Script-required account choices refuse without a popup and preserve model/thinking/placement in the explicit next action; UI callers retain the account chooser. Conflicts and bounded argv validation precede any round-robin cursor write. A later failed/unknown admitted launch still consumes its choice; nothing is replayed or rolled back automatically.

Use the base `provider/id` and separate named account ID, never an account alias as launch syntax. The native plugin later selects the same model ID on that account's alias provider. `configuration.observed.provider` honestly retains the alias, so the existing literal `comparison.model` can say `differs` from the requested base provider even with a correct binding; inspect actual model/account facts. No alias normalization or authentication probe is added. Missing native authentication remains native failure/unknown evidence, never permission to try another runtime or account.

From an existing protected Pi RPC agent, use `pi.new` with `notify_parent:true` to require notice readiness before creating a child. Pure model/runtime/account compatibility runs first; required notice preparation then runs in the existing read-only account admission hook, before any AUTO cursor write or spawn. Both `launch_selection` and `finish_notice` survive partial, cached and outward error results (`data.result`); neither replaces the other. Configuration/testing display failures after shared setup return the observed child as a partial result with `post_launch_observation.state:unconfirmed` instead of raising or replaying launch; the underlying observation/error disposition stays separate. Recovery launch argv retains required notice intent. Cached budget/read/non-live replies retain the prior warning explicitly as a launch-time observation, not a current delivery-gate claim. An unbound/ambiguous caller or unavailable notifier refuses before spawning; the flag is forwarded through runtime/account choices and rechecked before spawn. Omitted/false keeps best effort, not an implicit grant or parent claim. Check `finish_notice.state`, `recipient` and the independent `delivery_gate`, or read `agent-notices.status` once. New agents default closed. `notify_parent:true` also requests only this child's canonical typed RPC finish notice, reported independently in `finish_notice.notice_permission`; an eligible pair may pass while the general inbox remains paused and ordinary messages stay held. It never opens general delivery, overrides owner pause or guarantees arrival. A blocked/unavailable pair keeps the loud paused result and exact parent scope-inspection command; ask the owner to inspect/resume that scope. Required mode still checks ARM readiness, not a reservation. See the [explicit owner resume steps](../docs/recipes/automatic-parent-notices.md#owner-controlled-delivery-resume). A missing `VQRO_AGENT` is normal for RPC tools; `agents.context.notice_binding` reports the same protected evidence notices use. Native-TUI parents are not qualified. A later race can still leave an observed child with `notice_incomplete` and its result retained; never repeat the launch to repair it. Explicit missing-registration repair is available only as `vqro run pi.repair_launch_notices '{"host":"r10"}'` using the actual observed original host. Finish the original host first. The original initiator or owner must still have the same manager/core's retained private prepared parent, observed physical spawn and first unique child/native witness. Lost/evicted/restarted/uncertain/changed provenance refuses; callers cannot supply parent/origin claims or rebuild authority from saved hints. Never-attempted or exactly proven refused registration can restore the original relation/current baseline once; unknown writes are inspected, never replayed. This never recreates A2 permission, resumes general delivery, launches or sends input. Repaired notices use the ordinary gate and explicit owner resume. Relation/ARM failures retain independent known and unknown evidence; see [notice repair](agent-notices.md#explicit-missing-registration-repair).

After a finish notice is armed, end your turn: the settled observation wakes you ([automatic parent notices](../docs/recipes/automatic-parent-notices.md)); do not poll.

Once the hosted agent appears, Pi invokes public `agents.show`: one launch opens one agent tab, not a separate bridge tab. The agent panel's **Bridge terminal** action opens the diagnostic terminal explicitly; it redraws a bounded screen rather than appending repeated state dumps. Status is readable, with queue counts only when nonzero. Explicit controls wake status publication without waiting for the transcript sampling timer. If agents is disabled/unavailable, it opens the real backend terminal through `tabs.show` instead. Disabling pi only removes its launcher/settings; existing bridges and agents continue running. Native provider output and bounded terminal fallback remain in the pi_bridge package.

Closing a known bridge terminal's tab or pane only hides that diagnostic view; it does not stop Pi, even if the agent pane is not placed. Use **Stop agent…** to end the agent. For an older installation with a stuck close dialog, see the [agent-ID keep-only workaround](../docs/research/relay-111-bridge-tab-close.md).

On first activation, existing `doc/settings/agents.runtimes` is copied to `doc/settings/pi` only if the destination is absent. The source is preserved and existing destination settings are never overwritten. No process starts during migration/configuration.

Use the separate runtime-neutral agents extension for declared native controls, request answers and panels. No prompt is sent automatically by the launcher. Spawn/registration/tab failures report what happened without automatically repeating effects. Existing agents are unaffected by later settings changes.

## Optional testing (off by default under D31)

The current test-unit extension enabled declaration is read fresh at launch. Off means no managed testing
plugin argv or selectors on new agents or Restart/restore/Reopen, including a saved true selection. Details
says “Testing is off; hooks not restored”; saved records are not rewritten. When on, new launches opt in,
and exact resumes use the original true/false/unknown selection. Enable test-unit in Settings → Extensions;
this does not hot-load hooks into running agents or turn the independent Unit completion rule on.

Account resume never injects hooks. With global testing on and saved true, Details says “Testing hooks are
not restored on an account switch”. An approved native profile with sealed testing admission refuses before
spawn while global testing is off, rather than silently changing approved bytes. Open profile settings to
re-approve it without testing, or turn testing on. Detection, Open in Pi and the native restart guard remain
independent of these optional hooks.

## Running-agent models

Agent settings lists Pi's native `get_available_models` snapshot grouped by provider. Shared-login choices
are marked **switchable now**. With a named account, other-provider choices stay visible but say **not usable
with this account (new input would be refused)**; the setter refuses them and names **New Pi agent…** with
another runtime. This uses the launcher's own binding metadata, not credential inspection. Both bridges allow up to **4096 choices / 53,248 bytes** of compact UTF-8 choice JSON,
whichever is reached first, instead of the old first-64 cutoff. The 457-model recorded catalogue fits whole;
the final projection also measures **all** published data against the actual 64 KiB SDK/core envelope,
including commands, native summaries, Unicode/escaping and the notice itself. Under pressure it shrinks the
list and says **N more models not shown**, retaining that notice rather than dropping all settings or
disconnecting. Native observations omitted for space are explicitly unknown, never empty/answered. Choices
return when pressure falls. No omitted or current-only model is selectable; a current-only model remains
named in a read-only row.
Choice values are opaque; use the exact declaration, never construct a provider/model path.

A missing model's requirements are unknown, not inferred from its name. Accounts → Sign in… opens native
sign-in; **New Pi agent…** lets you choose another configured runtime. **Restart agent…** reloads startup
configuration, preserving the current runtime/model/account rather than selecting a missing one. There is no emulated switch or
automatic restart, login, input replay or model call. See `docs/research/pi-model-settings.md` for evidence.

## Confirmed in-place session restart

A single native-guarded idle Pi preview returns `account_choices` / `account_revision`. An explicit
`target_account` plus exact `_account_revision` prepares only a distinct registered subscription alias of the
current base provider, never a model/API/thinking change, shared-login/API-key target or fallback. Manual policy
is in `accounts_manual`; it never classifies an error or authorizes AUTO. Source binding checks run first and
cannot be overridden. The target remains a preview until the live owner claims it through normal authorization.
Protected source A and expected B readback are separate; Finish/future restore keep the validated B references.
The shipped bridge's account metadata carries id/base provider; its native alias is positively observed in the
model. Source eligibility uses the already-verified opaque source alias reference, not a required extra account
field. B readback requires its positive id/base, exact model alias/API/effort and current opaque references;
contradictory optional account alias data still refuses. Ordinary same-account equality remains unchanged.

The runtime-neutral `agents.restart` / `agents.restart_all` UI owns confirmation, waiting/cancellation and reports.
`pi.restart.prepare {resource,view,allow_older?,allow_legacy?,target_account?,_account_revision?}` validates exact native/restore/configuration/account evidence and
returns a process-local ticket with an exclusive source reservation. The current `allow_older` / `older_confirmed`
field spellings select the explicitly risk-confirmed **missing-native-guard** fallback; they never infer runtime age.
`pi.restart.authorize {ticket}` first CAS-claims Pi's protected physical-source journal, then records notice intent
in the live owner callback, before dispatching any waiting worker; direct owner `pi.restart` authorizes there too.
The journal stores scoped expectations, not a reusable caller callback. Dispatch separately consumes the acknowledged
claim once; a lost claim/consumption reply sends nothing and never licenses a retry after launcher loss. Existing
Pi error-account cutover/resume shares this source key. Verified Pi later reserves that source's exact current
incoming/outgoing protected notice set immediately before stop. Owner/settings/catalogue/source checks repeat
AFTER reservation and protected stop admission, before any native effect; a known refusal cancels that exact hold
and rejects its physical claim. An unknown claim/dispatch receipt is not treated as a known refusal.
After old exit/inventory, context is checked again at the shared helper's actual pre-spawn boundary. A changed
owner/runtime/reference prevents the replacement; it does not release a fence for a stop that already happened.
`pi.restart.inspect {ticket}` rechecks the pinned identity and configuration;
`pi.restart.cancel {ticket}` cancels an unstarted ticket/intent. `pi.restart {ticket,older_confirmed?}` consumes one
attempt, observes old native exit, invokes the shared launch path once, checks the new session/account/model/
thinking/principal/epoch and CAS-binds the original view and restore record together. It reuses reboot resume
argv/account validation and selects the current installed optional testing plugin; configured model/thinking
flags cannot override the observed values. No new tab or input is created. `pi.restart.finish {host}` uses the
existing launch-wait finish after delayed registration and repeats only readback/binding, never spawn.
`pi.restart.finish {reservation}` instead reads protected Pi expectations and the already recorded immediate
spawn witness; after launcher loss it can repeat readback/lineage/original-view CAS, never stop/spawn or a missing
witness. A newer human view binding wins. Known no-effect cleanup can also be observed without native replay.

The shipped `vqro-restart-quiesce` native command does not need a prior error. It checks native idle and pending
messages plus session/file/provider/model/thinking, then closes native input admission before ordinary shutdown.
The bridge keeps its existing prompt/session gate and configuration fence through owned native exit, including
after caller timeout. The managed execution-host wrapper loads this module for normal and named-account launches
and all resumes, independent of optional testing hooks. Explicit configured launchers are qualified by actual
command advertisement, never by an assumed version. A custom `bridge_argv` must load the restart guard itself
to get the safe path; it is never refused at launch merely for being custom. See `docs/recipes/agent-restart.md`.

A missing native guard requires explicit external-check risk acceptance and ownership-scoped local UI admission
closure/drain. It then invokes the bridge's declared read-only `get_state` command on the same ordered native
channel as earlier admitted input. An observed reply carries `source:"native.get_state"`, epoch/session,
`idle`, `queue_empty`, and bounded model/provider/API/thinking fields; raw native model headers are never exposed.
An optional `busy:true` is present only when native `isStreaming`/`isCompacting` is true or its pending count is
positive. An absent/unknown field is not busy evidence; false `idle`/`queue_empty` alone also includes unknown.
The explicit per-agent human confirmation may override an unavailable idle proof, but never positive `busy:true`.
Old bridges without `busy` remain compatible: the human click is authority, not inferred native idle.
An unresolved start preflight refuses this read. For ordinary external-check restarts, only that direct post-drain
observation, not cached resource publication, authorizes native `agent.stop`; missing capability or exact current
idle/empty evidence refuses. The explicit per-agent human-confirmed exception instead uses the live owner's
revocable idle confirmation, still refusing positive native `busy:true` but allowing an unknown, unsupported or
failed idle read. Every observed activity-field change or observation gap revokes that click; usage-only updates
do not. Another route can still race the final read/stop gap, as disclosed.
The Pi bridge's fixed-stop `data.exit` projects the owned native wait's `code`, `observed`, and `signal` flag.
`signal:true` means a positively observed status without a numeric code; a failed/lost wait has `observed:false`
and `signal:false`. Existing exit semantics are unchanged. Human-only non-clean continuation requires positive
native code/signal evidence after our observed stop, plus exact exit identity; absent old-bridge signal proof or
a failed wait never authorizes a successor. Signal numbers may remain unavailable and are reported as such.
The report identifies the capability-qualified path. Guarded shutdown requires successful exit; the explicit
external path reports its observed termination status. A missing shutdown ACK is reported separately;
only an exact positive native-exit observation can authorize the next spawn, even if retention then removes the
ended resource. Removal alone is not exit evidence. Another observed native session writer prevents replacement.
Unknown exit/spawn/readback is never replayed. The SDK's typed `data.outcome:"rejected"` is positive no-effect
evidence: report **Not restarted**, release only this attempt's admission, and require a new explicit confirmation
for any later attempt. Direct owner `pi.restart` calls use the same ownership-scoped cleanup as UI jobs:
`agents.restart.admission {action:"release",resource,reservation}` releases only that exact reservation, including
native-status refusal, stale evidence and rejected stops. The external finalizer also releases after positively
observed old exit. An unconfirmed cleanup is reported, never silently assumed or retried. Missing/uncertain stop
acknowledgements do not receive release; local admission stays closed with a plain inspection/no-retry report.

Restart changes the physical endpoint/host/provider/epoch while retaining the native session and logical
principal. The shared launch hook records the function-local observed spawn reply as a protected witness and
suppresses a fresh launch receipt: it does not pretend the clicking owner was the original launcher. Exact native
readback then activates source-scoped successor lineage for the reserved original receipt/role slots. Original
receipts are never rewritten. Only never-attempted fixed typed notices can migrate through this lineage in the
existing inbox, retaining content/event/attribution/expiry; Off/pause and explicit rearm win. Concurrent parent and
child restarts work in either activation order. Ordinary/claimed/unknown input gets no new authority. Notice
continuity and native/view outcomes are separate; unknown witnesses/effects remain held for inspection.
Ordinary inbox handover is separate owner-authorized policy, including an explicit finish action when the
restart completed outside that owner's callback. This path does not use account-cutover claims or submit the
account policy's optional NEW continuation turn. Attempt fences use Pi's protected `pi-restart` operational
domain (bounded by the ordinary domain quotas); unavailable/full storage refuses before stop.

### Direct-launcher restart permission (policy B)

The workspace owner or the configured principal in a current protected direct-launch receipt may prepare and
confirm an exact-session Pi restart. Coordination owns this predicate; ordinary restore/membership hints do not
grant permission. Original receipt descriptors establish the relationship; current native pins begin at preparation,
not retroactively at launch. Both parent and child need nonempty endpoint/host incarnations and current observations;
protected successor links must retain their recorded native pins. Notice Off/no arm does not remove a valid relation.

Launcher authority is checked LAST in protected `stop_admitted`. That ONE attempt is not revocable afterwards:
the parent may depart/restart/be held/change lineage before the later physical child stop write. B accepts this
window intentionally; no parent-liveness guarantee is claimed by the child's independent native/session/account/
settings/admission/exit guards. Before admission, changed parent evidence refuses. New attempts require new current
authority. Actor/principal/initiator are AS6 cooperative attribution, not process authentication; another configured
client sharing a principal is outside the uniqueness guarantee.

Unknown-state personal idle confirmation/forced-stop recovery, account choices, inbox/configuration continuation,
names/routes/membership and reopening gates remain owner-only. A launcher callback cannot implicitly perform them.
For human recovery, cancel its waiting job and prepare a fresh owner request; never upgrade a launcher ticket.
Protected read-only finish may observe an already-witnessed successor under its original admitted scope; it never
reconstructs native dispatch or requires the departed parent to grant a new attempt.

### Capability-routed legacy authorization

With `allow_legacy:true`, a bridge missing both guarded restart and fresh native read prepares a waiting ticket,
not a cached-idle stop. `pi.restart.arm {ticket}` requires the scoped live owner/launching requester and baselines the managed agents
admission watch using the current-core source observation plus its cache high-water mark. Only ONE later live
bridge resource publication with consecutive `settled.seq`, idle/not starting and empty queue/requests, with no
owned in-flight send, can become `bridge_publication` authority. It means **the agent's bridge reported its turn
finished with nothing queued**. The producer coalesces native changes; queue and settlement are NOT bound to one
native edge. Managed Pi reads this owned observation; callers cannot submit a replacement. Snapshots, gaps,
reconnect, identity changes or new activity disarm; missing declared capability is never inferred from fields.
Arming refuses during the entire SDK cache replacement (including reentrant callbacks), then uses its replaced
baseline. Unreported expired sends block arming until an actual holder report or a new matching live settlement;
snapshot baselines alone never resolve their uncertainty.

`pi.restart.confirm_idle {ticket}` is a separate live-owner action for one agent whose idle state cannot be
confirmed, including the native-guarded path with unknown activity. A bridge-proven working agent is not offered
this override. The click replaces only the idle precondition: it records `human_confirmation`
principal/time/resource/core epoch/exact identity and freezes state/status/queue/requests/settlement across owned
send drain and the physical stop cut. Any later activity change revokes it. No cached idle state is required and
no native idle proof is claimed. Bulk only arms event waiting; `agents.restart.confirm_idle {job,resource}` is the per-agent
button. A worker cannot fabricate the human authorization. `authorization` is persisted in the existing protected
Pi attempt fence before stop; publication records include the retained settled reference and the coalesced
queue/requests/provider generation, labelled `source:coalesced_bridge_publication`, never native proof.
Publication and human routes delegate their ONE fixed `agent.stop` to the Pi-only `agents.restart.admission`
stop action; a human-confirmed native-path restart never tries quiesce and then falls back.
Its local watch/identity/provider-generation guard covers the SDK physical write, not the reply wait; consumed
human/publication authority still revokes before that write. Native actor is **extension:agents**, with the actual
live effective principal/original initiator forwarded by core, never a fabricated Pi/human actor. Pi journals this
stop actor before dispatch and keeps exit observation, spawn, readback and binding. Once the write begins,
uncertainty retains admission; no duplicate stop is permitted. Positive old exit and no replay remain required. No
quiet interval or artificial model turn is introduced. Guard/read paths remain preferred where actually advertised.
Coordination, composer and agents CLI share actual-caller-bound admission leases (at most 30 seconds). Expiry is
not a drained reply: the restart disarms and retains the unreturned-send fact for future arm attempts. Absolute
expiry is checked on leave as well as by cleanup. Both owned producer paths apply an absolute physical-write
budget, and a human close holding admission cannot be reopened by overlap draining. An unstarted failed close
reopens/disarms and clears its temporary marker on every exit. Active plus retained unreported records share
256 total/32-per-holder admission capacity; full capacity refuses new leases plainly, never drops uncertainty. Each producer retains its own effect
identity. **sends made directly through resource.invoke are not held**; it remains the raw recovery bypass.

## Reboot restore

`pi.restore {view, record}` is separate from the protected account-cutover `pi.resume` command.
It requires an exact match with `doc/agent-restore/views/<view>` and starts the recorded configuration
on the recorded backend, cwd, principal and account reference (null means shared login), with literal
`--session <native.file>` and recorded model/effort. Startup argv must pass the existing inert-launch
validator. It sends no prompt and never opens a coordination gate. Fresh endpoint ids have no admission
permit; only an explicit coordination resume can grant one. The generic restore pass owns de-duplication,
bounded concurrency and final binding into the existing view. Restore suppresses ordinary new-tab UI.

The result is `resumed` only after the exact native session id and idle state match and a native
history-file reference is published. If Pi relocates that file, the shared observer persists its published
reference rather than retaining the old path;
otherwise it is `could_not_resume` with a reason and any observed resource/host for recovery. A local
session-attempt fence also prevents concurrent or uncertain launch replay during this extension lifetime.
The account-cutover claim admission is unchanged and cannot authorize this path.

On native resume, the bridge reads Pi's published `sessionFile` read-only on the execution host:
a header of at most4KiB and a tail of at most512KiB, retaining at most4096 entries and128 historical
message/tool items (`historical:true`). Session-v3 header/id validation and parent-id traversal exclude
abandoned branches within the window; projection stops at a compaction boundary. It never opens an
unbounded `get_messages` RPC (Pi provides no paging/limit), so large history cannot overflow and close
the native transport. Missing history uses one short informational notice, “Earlier messages not shown”,
with `display_hint: "conversation_gap"`; the publisher deduplicates it with local gap evidence. Omitted
standard-message counts and limit explanations stay under `native.reason`, not in the displayed label.
Counts are known only when the bounded window contains the complete parent chain. Native `messageCount`
is not compatible because it includes custom records: skipped custom records alone never produce an
earlier-messages notice. Ancestors before compaction are counted, never projected. An unreadable/unknown
format or an unrepresentable tail uses the same short notice. Omissions mark `incomplete:history`; coverage stays
`tail`, not a claim of complete reconstruction. Historical items never create an input receipt or a
live turn; the runtime remains running and its delivery gate stays closed.

Tests use fake Pi, an independent non-Pi provider, and private real core/backend/TUI services. Real provider-backed prompts, multiline editor UI, Windows and remote relay are not claimed.
