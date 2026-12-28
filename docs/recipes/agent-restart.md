# Restart agents without replaying a turn

Use **Restart agent…** in an agent pane menu or the command palette. Use **Restart all agents…** in the palette or
**Settings → Agents** for the current core's observed agents across workspaces. The workspace owner can confirm;
an agent's configured launching principal can also request restart of its **directly launched Pi child**, using
its protected launch receipt (not editable `reports_to` or restore metadata). Bulk checks every target independently;
unauthorized targets are skipped without native effects. The confirmation freezes the list; newly launched agents
are not silently added.

Launcher permission is checked last at **stop admission**. That one exact attempt stays authorized if its parent
then departs, restarts, becomes held or changes lineage—even before the physical stop write. Normal child/native,
session/account/settings, admission, once-only and exit guards still apply. This accepted window is not a promise
of current parent authority through dispatch. A new attempt needs current launch evidence again. Notice Off does
not remove a valid relationship; absent/ambiguous/old-core evidence cannot be backfilled from mutable records.
Principals are **AS6 cooperative attribution, not process authentication**: multiple observed endpoint associations
refuse, but a second client configured with the same principal cannot be distinguished by this feature.

**Owner-only:** unknown-state personal idle confirmation, forced-stop recovery, account/configuration changes,
inbox handover, names/routes/membership and reopening gates. A launcher-created waiting unknown job must be
cancelled and replaced by a fresh owner request for personal idle confirmation; it is never upgraded in place.
A launcher callback finishing a restart does not implicitly move inbox messages or continue configuration.

The confirmation and report are popups with one short status headline, one visible primary action at most, and
**Details** collapsed by default. General copy rule: minimal option/action labels; explanations behind an optional
[hint chip or Details toggle](../spec/core-protocol.md#live-view-content-and-popups), with minimal words even in hints (about six).
Required risk/confirmation subjects stay visible. Current model/thinking choices are named before confirmation. Raw evidence,
per-agent controls and cancellation/recovery alternatives remain in Details; they are not appended below an
agent's response. If the current account cannot be confirmed, the popup says so honestly with no primary action;
Details explains that you can keep using the agent, or switch back to its launch account before trying Restart again.
That retry still needs positive account evidence; it is never a promise of safety or an inferred credential binding.
For **one idle, native-guarded Pi**, the Account selector offers distinct registered subscription aliases for its
**current base provider**. Select B, then explicitly choose **Restart with account B**. Selection only replaces an
unstarted preview; the old button becomes stale. Current model ID/API/thinking are preserved, while the selected
native account alias changes only after owner confirmation. **Keep current account** is the ordinary same-account
restart, not a shared-login target or fallback. API-key/shared-login targets, other runtimes, cross-provider/model
changes and bulk account selection are not offered. Manual choice is independent of error/AUTO overflow policy;
credential restrictions and the unverified-source refusal above remain. No error episode or new turn is fabricated.
Missing-guard confirmations keep the concurrent-input risk in their headline, including mixed bulk selections.

Pi resumes the same native conversation/history, configured account context, observed model and thinking level in
all layout-placed agent panes, including aliases and repeated occurrences in other tabs/workspaces. An unplaced
view is not a binding target, even if its saved configuration was selected; pruning it after native exit cannot
block the restart. For that selection, the report offers the verified running successor in its normal pane. The replacement
bindings, saved records and affected ended/gone tab hints commit together with version checks: if any pinned pane
or record changed, none are rebound. Explicit publication holds stay held. A brief ended hint while the old process
has exited and the replacement is registering remains honest; failed/aborted restarts keep the usual ended/gone hints.
Alias membership is rescanned before stop and before binding; observed additions/removals refuse cleanly. These are
per-key checks, not an atomic binding-set lock: a new alias created concurrently after the final scan can still miss
the cut. A post-write scan reports any panes still pointing at the old agent as incomplete binding, with a count
in the result and a compact pane status; their view names are in Details. Protected recovery repeats that scan
even when the replacement is busy. Unresolved warning reports are retained within the existing eight-report limit;
if all reports are still needed, a new preview refuses rather than silently dropping a live warning. The pane status
tracks current bindings and clears when those stale views are removed or explicitly rebound. This observation is
not a lock against still later edits. No session-name matching or automatic repair/replay hides that limitation.

Idle agents start independently, up to eight replacements at once. Busy/queued/unknown agents
wait until fresh idle evidence is available; cancel waiting work in the report. Cancellation cannot recall an
already-dispatched native stop or spawn. Codex/Claude, missing restore metadata and unsupported execution routes
say why they are skipped. No previous input is resent.

A model, provider or thinking-level change within the same conversation does not make it a different session.
Restart freezes the **current observed** values at confirmation, not the launch-time model. The native UUID,
exact history file, cwd, tool principal and original pane remain pinned. Configured launch flags cannot override
that current selection. A current named account is accepted only through the existing positive native account
reference and current catalog/credential checks; an unverified account change is reported without guessing
credentials or offering an account action that requires an unrelated error episode. The launch record is not rewritten merely by preparing a restart. The protected
attempt journal retains the verified effective account's public binding references (never credentials), so
launcher-loss Finish cannot revert to the old launch account. An explicit account restart stores source A and
expected successor B separately, with B's alias/model and opaque reference expectations protected before dispatch.
Ordinary restart still demands the same account. Finish revalidates the saved binding against the current
catalog without replaying launch setup. Successful readback saves a native-parameter interpretation hint for
future restore; it changes argv selection only, never skips account revision/reference or session checks.

An idle status with an unknown queue is not proof of an empty queue. If the bridge declares native `get_state`,
inspection makes one bounded read per ticket and waits for the runtime to positively publish the current empty
queue. Busy, missing, stale or unconfirmed readback never earns idle authority, and vqro never writes `queue:[]`
itself. The native shutdown guard and positive-exit/no-replay fences still apply.

Ordinary, manual-account and Pi error-account cutover/resume share one protected **physical source** journal.
The live owner claims before notice authorization; a worker must separately receive the once-only dispatch CAS
acknowledgement. Lost claim/dispatch replies send nothing and remain fenced across launcher loss, not released by
a timeout or a fresh click. The existing error guard/policy remains independent. Its explicit post-stop recovery
still requires positive old exit and an unused protected launch slot; it never repeats the stop.
Pi endpoints and their owned native child have an opaque, nonempty identity per native launch, stable across
reconnect/session changes and independent of a configured provider label. Empty legacy pins are not migrated.
An error-account endpoint can retire before exit polling sees it. The authenticated live final-resource event may
append its exact source/core epoch and successful native exit to that **same** attempted physical journal. The
managed `pi.resume.exit` callback reads only this committed observation; absence, a snapshot-only row, a different
source/incarnation, an unauthenticated/late event or missing proof never implies exit. Resume uses the same admitted
observation without fabricating a resource, restoring dispatch-ACK authority or minting another launch slot.
Pi source admission refreshes its public provider snapshot before the unchanged host/capability checks; provider
cache events alone do not authorize dispatch or retry.
Healthy manual account choice and error-driven `accounts.continuation` / `pi.resume` both use the all-pane
binding transaction above. Account resume pins the old incarnation's panes at its physical claim, rechecks before
dispatch and launch, and creates no fresh canonical pane. Account authorization and the native once guards remain
separate from presentation. A lost presentation acknowledgement keeps its fence; account-origin **Details** only
reads back the protected whole-set proofs, never repeats a pane write, stop, spawn or continuation. Its stale-pane
status uses the same wording and tracks current old-resource bindings, including after launcher loss.

## Owner recovery of a paused saved Pi

**Restart this paused saved Pi as owner…** (`agents.restart_paused`) is a separate, explicit human-owner
choice for a saved Pi left held after restore. Place its **existing view** in the intended workspace first;
then invoke the command with that view focused. It uses the existing protected runtime restart, not old
Unpause/Reopen authority. Ordinary Restart still refuses a publication-held source, and a launching agent
cannot request this owner recovery. Account changes are separate; this action keeps the verified account.

The preview pins the current native session/file, host/incarnation, principal, observed model/thinking,
account/testing/profile and exact saved view/record. Another or unavailable matching managed writer blocks,
including a different session ID naming the same reported file or an unavailable declared terminal. These
are managed observations, **not a universal outside-session lease**: quit any outside copy and freeze other
launch/restart operations first. Unknown inventory is not proof that a writer ended.

Confirmation authorizes one guarded stop, positive old exit, one same-conversation resume and one guarded
presentation transaction. Only the selected primary hold is released; other explicit alias holds remain.
The old agent-restore attempt stays historical, including an old epoch or missing binding version. It is
never rewritten as not_started or promoted to a fresh Unpause receipt. This is a new owner restart, not a
retry of its old native attempt. Preview/cancel sends no input and stops nothing.

This recovery **does not transfer old ordinary inbox rows OR typed launch-notice routing/messages**.
Their old reservation/routing remains held; the result says so. Reconnect inbox is not offered for this
recovery. Native local conversation usability is not a claim that old cooperative gates/roles/routing were
reopened. A separate current-owner coordination decision is needed for that scope; do not poke a gate or
resend old messages as a shortcut.

A definite primary binding ACK is retained in the same protected physical journal. If its claim/write ACK
is missing, the native replacement may be running while reconnection is unconfirmed: inspect/report,
never repeat Stop, spawn or binding. Host and reservation Finish retain the owner-only purpose and do not
promote matching readback into a missing ACK. Once its own new conversation is visibly usable, choose a
**fresh** input and verify its acknowledgement; no earlier input is replayed.

## If restart is not finished

The original pane keeps **Finish restart** and **Details** instead of telling you to close it. Finish uses only the
already-spawned replacement: no new spawn, stop, prompt or shared-launch setup replay. A separately adopted panel
for that replacement is harmless. Same-session/account/model/thinking readback and the original pane's CAS still
apply. A busy replacement leaves this recovery available for a later click; a changed/closed pane is never recreated
over your decision, and failed pane binding never moves names or inbox messages. You can keep using an already-working
replacement without finishing the old pane.

If the presentation claim or pane-write reply is lost, the restarted agent can be running while reconnection of
this pane is unconfirmed. The final card says so and offers **Open running agent**; claim/attempt evidence is in
**Details**. This is a manual reconnection boundary: a lost claim reply cannot be distinguished from a sent write,
so neither host Finish nor reservation Finish dispatches the binding again. Fresh readback can still report
**Restarted** when the entire recorded binding transaction is read back, including its tab-hint cleanup.
Protected recovery stores binding versions and readback digests, not copied pane/record contents or credentials.
Opening the running agent uses the existing generic action,
not another stop, spawn, prompt or automatic binding retry.

Restart does not initialize a new-launch default request route under a waiting worker's identity. Existing route,
names, membership and positively pending messages use the clicking owner's normal **Reconnect inbox** continuation;
no past owner callback is borrowed. If shared startup setup already ended partially, Finish may reattach the observed,
matching agent without replaying that setup; **Details** keeps its unconfirmed status. The short report puts internal
paths, raw exit evidence, pane identifiers and diagnostics under Details; older-runtime safety disclosures stay beside
any active human confirmation.

## Which check will run?

- **Native guarded:** the running agent advertises `vqro-restart-quiesce`. Its native guard checks idle, empty
  pending messages and exact session/file/model/thinking before ordinary shutdown. The bridge keeps its admission
  fence through observed native exit. The default managed host launcher loads this guard for both normal and
  named-account launches/resumes, without requiring optional testing hooks.
- **External idle check:** the running agent is **missing the safe restart check**; this is capability evidence,
  not an age/version guess. It needs its separately disclosed risk confirmation. vqro closes and drains its local
  input/queue admission, then performs a synchronous native `get_state` round trip on the same ordered bridge
  channel as earlier admitted sends. Cached idle publications never authorize this stop. If the bridge cannot
  provide that causal read, or current idle/empty-queue/session/model evidence does not match, it refuses.
  An older/custom bridge missing both the native guard and fresh-read capability instead says that waiting
  until idle will not add those capabilities; nothing restarted. A supported fresh read that cannot establish
  current idle says: “This agent cannot prove it is idle right now; restart it after it finishes, or stop it yourself.”
  Another route can still send input between the read and stop, as the confirmation explains.

- **Bridge publication wait (missing guard and fresh-read capability):** bulk arms ONE later live resource
  publication with `settled.seq` exactly previous + 1, idle (not starting/running), empty queue/requests and no
  owned in-flight send. It means **the agent's bridge reported its turn finished with nothing queued**. The old
  publisher coalesces native changes: this is NOT native-event-bound queue evidence or atomic quiescence.
  Snapshots never qualify. At that callback vqro holds its owned sends. If an earlier send overlaps, its reported
  reply reopens sends and the watch stays armed for a later publication; repeated old sequence values cannot
  qualify. A sequence/SDK snapshot gap, reconnect, identity change or new activity disarms plainly. A missing
  declared settled capability cannot be invented from matching-looking fields. Arming refuses while SDK cache
  replacement is pending, then baselines only from the fully replaced cache (cache → admission lock order).
- **Per-agent human confirmation:** when idle is not proven and the bridge does not positively report working,
  including an unknown native-guarded agent, the waiting report says **vqro can't confirm r292 is idle.**
  (with the selected ID). **Cancel waiting restart** is the first selectable/default action;
  **Restart now (I can see it is idle)** is second. Only the live workspace owner can press
  it for that exact agent. The click is human authority, not vqro/native idle proof; it does not require a cached
  idle state. vqro freezes state/status/queue/requests/settlement, blocks/drains owned sends, and stops once through
  the existing Pi-only stop service—no native quiesce is attempted after this click. Every observed publication
  is checked: changed state/status/queue/requests/settled/lifecycle/session/incarnation revokes, even if a later
  publication returns to the clicked snapshot. Usage/caps/config/items/metadata-only updates do not revoke: **r292 changed after your confirmation; nothing stopped. Confirm again.** Identity, session,
  account/model, owner, observation continuity and the physical pre-stop cut remain fenced. A bridge-proven
  working agent keeps waiting with Cancel; bulk confirmation never presses human buttons.

A snapshot reload, missed-events gap or degraded observation after the click always revokes, even before the
first arm: **vqro lost track of r292 after your confirmation; nothing stopped. Confirm again.** The clicking
frontend freezes the observer's instance/generation on the existing owner RPC; arm, drain and the physical cut
require it unchanged. A direct Pi invocation cannot read that foreign generation at entry and instead freezes
a same-host monotonic cut; observer startup and every continuity break are recorded against it. No backend or
native-runtime clock is used.

The external-check human route still makes its read-only `get_state` check: a positively reported busy native
refuses **r292 is busy; nothing stopped.** A failed, unsupported or unknown answer does not override the human click.
Only for a human-confirmed fixed stop that vqro dispatched and observed, exact old-process death may include the
forced signal exit only with positive native code/signal evidence. An unknown or failed native wait is not death:
**vqro could not confirm r292 stopped; nothing started. Check it before trying again.** The report says **r292 was stopped forcibly; its saved session was kept.** Details report the
native exit (including an unavailable signal number honestly). The proven-idle native route still requires its
graceful quiesce exit. Publication and human routes preserve exact exit identity, one-spawn/readback/binding and
no-input-replay rules. Inbox handover metadata is captured before arming; its existing CAS checks still reject staleness.
Another route can start activity between observation/confirmation and stop; no native atomic-idle claim is made.
Cancellation releases only known unstarted work; uncertain effects stay fenced.

The publication/human stop is delegated by managed Pi to a **Pi-only** agents admission action. Its fixed `agent.stop`
payload comes from the exact reservation/current identity and provider generation, never caller-selected input.
The watch remains revocable after admission, including human confirmation, until the same local lock guards the
physical SDK `sendall`; the lock is released before waiting for its reply. Native effect actor is honestly
**`extension:agents`**. The core forwards the live effective principal and original initiator; a human consent
record does not lend the worker a human identity or retain a callback proof. Pi keeps the protected attempt
journal, positive old-exit observation, one spawn, readback and binding. A begun write failure remains fenced
and is never retried; a pre-write revocation reports no stop and reopens sends.

Composer, supported agents CLI and coordination delivery use one public bounded admission lease, preserving
each producer's native effect identity. The cap is 30 seconds, not a quiet-time test. Disconnect/expiry releases
that counter so other sends are not held forever, but retains **send outcome unknown** for restart purposes:
**a send to this agent did not report back**. A later watch cannot arm until the sender actually reports or a new
matching live idle/empty bridge settlement resolves that uncertainty. Snapshots only raise the future baseline;
they never resolve it. An expired leave is checked against its absolute deadline even before cleanup runs: its
late report may clear future uncertainty, but never counts as the old close's drained reply. Each owned producer
also has an absolute SDK write budget, so a suspended sender cannot dispatch after its deadline. A human close
already holding admission is not reopened by ordinary overlap-drain handling. If that human close times out or
fails before stop dispatch, it disarms/reopens plainly and always clears its temporary `closing` marker.
Active leases **and retained unreported records together** share the existing capacity: 256 total, 32 per actual
holder. At the bound, new admission is refused with a plain status; uncertainty is never silently evicted or
forgiven to free capacity. A holder report or qualifying new matching live settlement can free those records. **sends made directly through
resource.invoke are not held**: that raw core operation remains the explicit recovery bypass.

An explicitly configured **custom `bridge_argv` must load the restart guard itself to get the safe path**. When
it invokes the matching Rust bridge directly, pass its execution-host-local module with
`--account-extension <host extensions directory>/pi_accounts/index.mjs`. Do not substitute a core-host path for
a remote/execution-host path. vqro keeps custom launchers working and trusts only actual running command
advertisement: guarded if available, explicitly confirmed causal external check if supported, otherwise the disclosed
bridge-publication/human route when qualified or a plain refusal.
The confirmation includes this custom-launcher explanation for a weaker or refused route.

## Read the report

Each agent reports restarted, waiting, skipped or failed, the check used, native exit, resumed-session readback
and original-pane binding. A typed no-effect refusal says **Not restarted** and releases only that attempt's
admission. A missing/uncertain stop reply is not the same thing; it stays fenced and is never retried automatically.
One source cannot be reserved by overlapping single/bulk jobs: the other job says **already restarting**.

A single-pane action pins the selected layout-placed pane; if it changes, restart refuses rather than choosing another.
For several placed agent panes, bulk deterministically selects the first eligible saved pane in layout/tab order;
all placed aliases share the binding cut. Hidden declarations and unplaced saved records are not aliases to rewrite.
If no verified saved agent view is placed, the canonical saved view is preferred for native configuration only.
Confirmation explains that after restart **Open running agent** shows it in its usual pane. After exact resume/readback
the report offers that ordinary agent presenter. The same guarded binding transaction saves its verified canonical
restore configuration, testing selection and account references, accepting only an absent record, matching verified
metadata, or an exact-identity adopted placeholder with missing settings. Conflicting identity/settings refuse the
whole batch. The source key/version/value digest is protected before stop and rechecked on recovery; changed or
unproven source settings are never copied. Its source version also fences the same batch, and an unconfirmed fill
is reported as configuration not carried. Restart itself neither recreates the hidden old view nor dispatches an
automatic placement; an unknown record/write acknowledgement is read back from the protected proofs, never replayed
by Finish.
A newly placed old-source view after the binding cut is still a membership change, not permission to overwrite it.
Older protected attempts retain their recorded binding/placement expectations and never gain a retry.
An old view name legitimately rebound to its successor is not treated as corrupt identity. An absent saved view, differently owned visible panel and
missing matching resume record have distinct messages. An all-skipped selection has no restart action or
misleading waiting-cancellation footer.

**Protected launch-notice links can follow the attested successor, in both parent and child roles.** Live owner
confirmation authorizes the verified Pi launcher to reserve the source's exact then-current incident relations
before stop. Only the shared launch callback's immediate observed spawn reply can witness the replacement;
exact native history/session/account/model readback precedes activation. Original receipts stay immutable;
protected source lineage, not a restore view or copied initiator, supplies continuity. Concurrent parent/child
restarts can activate in either order. The report states notice continuity separately from native/pane success.
The same owner/reservation/witness/readback boundaries apply to both weaker legacy routes; their idle disclosure
stays visible. Native stop actor remains agents, Pi only writes metadata/witnesses. Disarmed/aborted work carries nothing.

Only genuinely observed, never-attempted, fixed settled notices can wait for a held parent and follow that
lineage in the existing inbox. Content, event identity, attribution, delivery id and expiry do not change. Ordinary,
claimed/unknown/already-attempted messages never gain this right. Off and pause still win; explicit re-arm revokes
old intent. A fresh continuation baseline never turns a snapshot or missed transition into a notice. Capacity
refuses before stop; unknown stop/spawn/witness results remain fenced for inspection, never retried.

Exact ordinary pending inbox messages move through existing `coord.handover` only in a live owner callback;
protected typed notices are excluded from that separate handover. If the native
restart finishes later, its pane/report offers **Move N pending messages to the restarted agent** under the
clicking owner's authority. Claimed, inserted and unknown messages never move or replay. Changed selections
refuse; a partial/uncertain move reports confirmed progress and plan references instead of retrying. A newer human
pause is not overridden. Delayed bridge registration has an explicit **Finish this observed restart** action,
which does not spawn another bridge. `pi.restart.finish {reservation}` can recover exact native readback,
protected lineage and original-pane CAS from the Pi journal and recorded immediate spawn witness after launcher
loss; it cannot fabricate a missing witness, replay a stop/spawn, or override a newer human pane binding.

Waiting jobs/reports are local to their extension lifetime; losing that state does not replay effects. Pi's
protected operational attempt fence survives launcher loss. The normal install report offers this bulk
confirmation when agent-loaded bridge/plugin bytes change; an offer never restarts agents automatically.
