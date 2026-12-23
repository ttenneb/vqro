# Automatic parent runtime notices

**On by default**, per the human's 18 December decision (relay-81): an agent receives
settlement observations from an agent it started, without a grant or an Allow click.
An owner launch uses `ui.notify`, **visible in every open window, not private**.
These are extension observations, not the child's work report or proof of completion.
Continue requiring the [explicit report and parent ACK](../docs/recipes/assigned-work-report.md).

**The notifier may report a child's settled notice only to the launcher named by its protected receipt, or that exact relation's protected, freshly attested restart successor. It creates no general messaging permission.**

## Launching from an agent's tools

Use one explicit path from a currently protected **Pi RPC parent**:

```sh
vqro run pi.new '{"runtime":"<configured runtime>","account":"normal","notify_parent":true}'
```

`notify_parent:true` requires a unique live parent binding and current notifier readiness before spawning. A missing/ambiguous/unsupported binding, exact protected restart hold, disabled/degraded notifier or exhausted known capacity refuses before creating a child. The caller comes from core-bound hello identity and current protected launch evidence, never a supplied parent or `VQRO_AGENT` claim. Pi RPC tools normally inherit `VQRO_SOCKET` and `VQRO_PRINCIPAL`; they do not need the native-TUI plugin marker. Native-TUI/Tier-1 parents are not qualified by this path.

Inspect `agents.context`'s **notice_binding** for this exact evidence; its older generic `binding` still describes snapshot associations and may differ. `agent-notices.prepare {}` is the read-only readiness observation used by the launcher, not a grant or reservation. It does not require the parent to be idle while launching from a tool. End the parent turn before the child settles.

Omitted/false `notify_parent` preserves best effort. Every observed child reply carries `notices` and `finish_notice` (`state: armed|not_armed|unknown`, `recipient: caller|workspace|none`, and launch-time `observation`). Other `setup_confirmed` facts never imply notice success. A partial route setup can coexist with an armed notice. `finish_notice.delivery_gate` independently reports `open|paused|workspace|unknown`; a closed parent without effective requested typed-notice permission says **finish notice armed but delivery is paused — next: ask the owner to resume agent:<parent>** with an exact read-only scope-inspection command. New agents default closed even after an earlier workspace resume. Required mode still means ARM readiness: it does not refuse solely for a closed gate and does not open it. See the [owner inspect/resume steps](../docs/recipes/automatic-parent-notices.md#owner-controlled-delivery-resume). The one-line result says **no finish notice will reach you**, **finish notice unconfirmed**, or **setup incomplete; finish notice armed**, as evidenced, and gives a next action. Required notice failure after an already observed spawn raises a structured `notice_incomplete` with the child/host/result retained: never repeat `pi.new` to repair it. Unknown remains unknown, including a lost acknowledgement from the notifier's inner arm operation. Other late setup errors also retain the observed launch and notice evidence in `data.result`; their original error kind is not hidden. Status exposes arms and per-agent relationship details only to the owner or protected original receipt initiator. Both collections include a fresh read-only `delivery_gate`; reading status never re-arms, advances a watermark, clears an offer, resumes delivery or sends input. Gate changes do not change arm consent. A fenced coordinator or lost volatile admission permission reports unknown, not a stored open bit. The cached live view deliberately omits current-gate data; read status for that projection. Public receipt-list gate fields are limited to the owner, original receipt initiator or verified internal notifier; unrelated callers do not receive them.

### Requested finish permission without opening the inbox

From a supported Pi RPC parent, `notify_parent:true` also requests **only this child's canonical typed settlement notice**. Its original observed-spawn callback privately retains the already prepared parent witness; the protected coordination owner checks exact receipt, child/parent identities, native pins and current default-closed provenance. No supplied parent, ordinary document, cached success, deferred finish or restored arm can mint this permission. It is bounded, volatile and not reconstructed after a manager/core/control change. The general inbox stays **paused** and ordinary messages stay held; no grant or automatic resume is written.

`finish_notice.notice_permission` and fresh authorized status report this permission independently from `delivery_gate`. `eligible` means the current exact typed pair may pass the RPC gate, not that input arrived or will arrive. `blocked`/`unavailable`/historical `requested` must not be treated as open. An eligible pair's message explicitly keeps the general inbox paused; otherwise the existing loud warning and owner inspection/resume guidance remain. Cached views omit current permission/gate details.

Explicit owner pause wins before or after consent creation (the reason text cannot impersonate default pause). Every close/uncertainty cut denies affected pair authority; identity/provider/native-pin replacement, endpoint/host loss, Off or changed preference, missed inventory, dependency/epoch loss and uncertain outcomes cannot revive through cache recovery or rearm. Existing exact notifier/current-arm/fresh observation/content/recipient checks, parent busy handling, expiry and same-lane FIFO still apply. A held ordinary predecessor in the same lane is not skipped. Normal native turn settlement is not endpoint departure.

Pause before final admission prevents submission. Pause after claim discloses outstanding attempts; once native invocation has begun a later effect/ack may still occur. This is not physical cancellation, exactly-once delivery or work completion, and unknown attempts are never replayed. This exception is **RPC push only**; it does not open pull/take or authorize restart-continuity/reconstitution. Missing-registration repair is separate and never recreates this permission.

## Explicit missing-registration repair

For an observed partial **Pi** launch, first finish the original host; never repeat `pi.new`. If the original registration was never attempted (for example, the existing bounded deferred-launch path), or was definitively refused, the original initiator or owner may explicitly run:

```sh
vqro run pi.repair_launch_notices '{"host":"r10"}'
```

Use the actual observed host. Only that locator is accepted: parent/initiator/effect/origin claims are rejected. The managed launcher must still retain its private original prepared parent, physical spawn effect/host and first unique child/native witness in the same bounded manager/core lifetime. It seals the first ready child **before** a registered-but-deferred reply and tracks intervening physical/native identity observations, including provider generation. A bounded fixed-fact/liveness/removal journal starts at reservation, before the spawn reply/origin attachment. Parent and parent-host facts are positively baselined before spawn. A single whitelist proof requires BOTH endpoints and their hosts to remain present/live with identical identity facts through the local submission cut; only the new spawn host/child's first observed creation is allowed. The complete watched ID set is determined before folding history, so removal before the first child fact, known-live unavailability, a host move and return, overflow or unknown prefixes cannot be forgotten. All current facts must still match; successful observation or an identical-pin revival cannot reconstruct a broken certificate. The sole birth initialization exception is the actual Core terminal publication `principal:null` to its managed spawn-reply principal, once before the correlated Core `effect` completion marker for that `resource.spawn`, all other facts unchanged—not a later/reverse stamp or another endpoint's principal change. That existing notification follows Core's stamp publications and carries the global Core epoch/sequence. The SDK may wake a spawn reply before consuming queued resource notes, so reply arrival/callback serial is NOT the boundary. Pi waits for normal note processing through the matching marker using its existing condition/current command deadline. Deferred finish waits BEFORE claiming setup or invoking a callback too. A marker-only timeout stays starting/finishable and unarchived; it is not a partial setup attempt. Once the marker arrives, finishing invokes the callback for the first time, never replays an already attempted partial callback. Missing/mismatched markers refuse; it never polls, resnapshots to reconstruct authority or repeats spawn. This uses an existing event, not a new Core protocol field. Both active and completed/archived origins fence disappearance/replacement: identical-pin revival is not reconstruction authority, and finish cannot adopt a successor. A pre-spawn private generation is fenced synchronously by the actual SDK snapshot-replacement hook, not only by delivered missed events. Current degraded/replacing state refuses; a later successful reload cannot restore lost origin. The hook takes no launch condition lock while holding the SDK cache lock. Eviction, restart, snapshot/journal gaps, ambiguity or changed pins refuse; ordinary saved launch hints, environment and transcripts are never authority. The protected coordinator independently validates the current canonical pair and, for an attempted original operation, its exact original-principal protected fingerprint and definite refusal. Missing/unknown/evicted/mismatched/I/O/durability-unconfirmed evidence does not permit a retry. A lost original acknowledgement is inspection-only unless its exact protected receipt already exists.

The repair is consumed before dispatch, with no second operation after an uncertain result. The complete witness is rechecked at the actual guarded transport write, with local locks released before receipt waiting. Loss before that write refuses without sending; loss after an admitted write is not cancellation. Authority is **valid at submission + the coordinator's current-cut validation**, not continuity through commit or cancellation. A loss after send may occur before coordinator processing; same-pin revival can pass its current-resource check and a relation can still be recorded. A known relation remains observed, and a lost/unknown write remains unknown, never rejected-before-effects. Origin is rechecked after status and at any later baseline's own guarded write; no further baseline is submitted after observed continuity loss. It restores the **original agent parent**, not the repairing owner's workspace. It uses existing setup for a current baseline only, never historical offers; Off stays Off and an already armed child is not rebaselined. Relation write and ARM are separate: a known receipt survives a later status/setup failure in `data.result`; an unknown write is reported unknown, never as absent. Inspect status rather than repeating launch or uncertain setup.

**No A2 typed-pair permission is created or reconstructed.** Original A2 request intent may be checked as part of a refused operation fingerprint but cannot activate a pair. No general grant/resume or native input is sent by repair. An armed repaired notice follows the general gate; the owner explicitly inspects/resumes the original parent scope using the existing recipe. Generic `agent-notices.setup` still cannot create a missing protected relation, and generic finish-launch gains no replay/adoption authority.

Preflight cannot make backend spawn and later coordinator/notifier writes atomic or guarantee eventual delivery. A late identity/service failure leaves an explicitly reported existing child; later failure of an already admitted account choice retains the consumed rotation choice. Off, gaps, busy parents, scope gates and expiry still win. Strict CLI errors use the existing bounded diagnostic plus the separate `next:` stderr line (or JSON `data.next`); no new formatter or popup is involved.

## Use

Launch through a supported bundled launcher. **Notify parent when idle** is on in
the agent pane menu and Agent settings; switch it off there to persist Off. The
settings popup also shows armed / not set up: reason / off / skipped: gap or parent
busy. “Idle” is the label for convenience: the observation explicitly says
**settled**, includes the observed state/reason, and says **work completion not asserted**.
Unknown native state stays unknown; no queue/background-work completion is implied.

For read-only inspection:

```sh
vqro run agent-notices.status '{"agent":"r2"}'
```

Use an observed resource id. No manually entered parent/incarnation/session ids
are needed. Explicit `agent-notices.arm` can only re-baseline the recipient in an
existing protected receipt, never choose another parent. `disarm` persists Off.
A missing receipt, unsupported runtime, exhausted bound or uncertain setup is
plainly **not set up** (with uncertain attempts projected as `finish_notice.state:unknown`), never silently substituted with typing, a grant or owner
identity. Launch still proceeds once; preserve the returned original operation
reference and inspect instead of retrying an uncertain launch/registration.

## What authorizes an observation

The common `agent_launch.launch` path passes its **function-local observed
resource.spawn result**, including host id and effect id, to registration in that
same authenticated command. Parent/author/spawn overrides are not accepted from
launch arguments or restore documents. Coordination joins the core-stamped actual
connection to authenticated `client.list` supervision metadata, checks its managed
launcher actor (`pi`, `codex`, `claude-code`), and selects the launcher solely from
the original **core-stamped initiator**. Forwarding retains the managed actor;
effective principal and original initiator are not confused.

The managed launcher's code attests its own local spawn reply. Coordination checks
the fresh child's host matches that reply. This is not a nonexistent independent
core effect-history query. It is a trusted managed-launcher boundary, within vqro's
ordinary public-API/same-user cooperative trust model.

The immutable receipt lives in the **existing protected coordination domain**.
Ordinary `doc/agent-restore/*`, membership, titles, cwd, focus and editable parent
hints confer **no notice authority**. Children/third parties cannot create/edit the
protected receipt through public commands or workspace writes. Only the verified
notifier can request a typed observation. Coordination constructs its bounded text
from the Pi seam; no free content, sender or destination is accepted. Generic
messaging grants/operations gain no permission from this rule.

The receipt binds both physical endpoint incarnations, provider instances,
owned hosts and evidenced principals. A separate arm binds current observation
core/provider generations, epochs and sessions of BOTH endpoints. Same-incarnation
session/epoch changes get a new baseline tied to the same immutable receipt. A new
child incarnation normally requires a **new trusted launch receipt**. Confirmed Pi restart has one narrow
exception: live owner intent, exact pre-stop incident-relation reservation and the shared launch callback's immediate
observed spawn witness permit appended source-scoped successor lineage after exact native resume readback.
Original receipts remain immutable; both parent and child roles can continue, including concurrent replacement.
No mutable restore view, copied initiator, late guessed spawn id or generic handover establishes this authority.
An unrelated replacement still reclaims the old relation and fences stale registration.

### Restore qualification

Real new spawns through the shared path qualify: ordinary `pi.new`, `codex.new`,
`claude-code.new`, and owner/agent-initiated `pi.restore`, Pi same-conversation
resume/recovery, and `codex.restore` that actually spawn a new bridge in that
callback. The authenticated initiator must still identify an agent or the owner.
No receipt is fabricated by merely rebinding a view or loading a restore document.
An autonomous restore initiated as `extension:agent-restore`, with no evidenced
agent/owner initiator, does **not** borrow the old parent or owner: notice setup is
not set up. Claude's separate reboot `resource.spawn` path and native-TUI tier-1
paths do not currently register these receipts; their settled seam is unsupported
anyway. A native runtime staying alive across core/extension restart is re-armed
normally from its existing receipt, not relaunched.

## Recovery, attempts and bounds

Only Pi RPC currently declares `agent.settled {v:0}`. Claude/Codex settlement
observations remain **not supported**, not inferred from their text/completion.
The same once-consumed Pi `agent_settled`/`run.take()` seam supplies notices and the
flight recorder. There is no second idle detector.

Restart, recovered event gap and same-incarnation epoch/session/provider changes
explicitly log a new baseline and discard missed transitions. While SDK continuity
is degraded, no offer is sent. Snapshot metadata cannot become a new live notice.
Off persists across restart, anchored to the protected source's existing preference key even before its pane is
rebound. A protected successor continuation uses a fresh observation baseline while retaining only already
accepted fixed intent; it does not replay a historical transition. A new explicit arm, event-gap baseline or Off
revokes old still-held observations;
accepted native input is not recalled or replayed.

One offer per new live transition, at most **one native attempt**. Observed busy,
unknown or pending parent state skips rather than queues another observation. An exact protected parent restart
hold is the exception: a genuinely live typed transition can stay in the existing inbox until successor activation,
without a native attempt. Only fixed, never-attempted notice records follow lineage; delivery/event/content/origin
and the original 60-second expiry stay unchanged. Source/target pin chains must remain exact across each hop;
an unrelated session/epoch/provider change cannot inherit a notice. Current Off, explicit rearm, expiry and pause
still win. Ordinary messages and claimed/unknown/already-attempted notices never migrate on this authority.
A refused native busy/pending attempt is terminal: **notice skipped: parent busy**,
reported once, never the generic inbox busy retry. Ordinary parent scope gates
still apply; a gate-held first attempt has a 60-second expiry. Notices never
interrupt, reopen gates, fall back to a different mode, or resend after uncertainty.

Bounds: 32 local offers/active arms; 128 current protected receipts/compact
non-transfer fences total, at most 32 per authenticated launcher; 2 KiB constructed
notice content. Protected restart reserves its bounded witness/lineage and at most two fixed-notice allowances
before stop (128 KiB /16 record future-growth charge per initial reservation); capacity and a prospective
128-step traversal limit refuse before native effects. The exact incident set is bounded at128 receipt/role slots.
Uncertain reservations stay held; elapsed time never releases them. Proven departure/replacement of either
unprotected effective endpoint removes its receipt and arm; a reserved source is retained for inspection. A compact fence survives only while the old child could still return
from an explicit cache-forget; native retirement/replacement reclaims it. Unreported
startup inventory or disconnection alone is **unknown**, not proof of departure.
No timer infers an end or evicts authority. Capacity refusal is explicit.

## Default migration and safe mode

New declarations default to on. Existing declarations migrate once when Settings
normally starts: a marker transaction commits **before** a separate enable CAS.
Later user Off (including Undo of enable) is never overwritten. Removed declarations
are not recreated; custom argv/settings survive. A conflict/unknown result is
reported without replay. Settings-disabled setups migrate when Settings is normally
activated. Safe mode skips this policy and remains usable without the notifier.
Unix/Windows installers print a plain non-interactive notice of this change.
