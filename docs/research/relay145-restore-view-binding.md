# Relay145: reboot restore binding and duplicate presentation records

## Observed baseline, not a fix qualification

The c715155a3951301e99c700dea828a422e9e2fe06 baseline's real private Pi 1.5.2 recovery cases
failed: rescue Unpause was skipped for a changed/suspended binding; a separate rescue-menu Stop
case refused before dispatch. Both cleaned up. No input was sent after either refusal. A separate
optional new-view saved-session launch passed, but did not qualify rescue controls or reboot restore.
The recovery instruction remains to leave affected rescued sessions paused, keep all views/tabs,
and avoid restart/reboot until a reviewed and qualified fix. No bind/close workaround is offered.

Retained history showed rescue creation, then Agents' own paused-item publication advancing its
view version before the resumed attempt marker. `rescue_restored` had used the creation version
for `agents.bind`; no acknowledged presentation handoff was present. The precise internal wire
error was not captured. Native resume was observed; completed binding was not. Unpause and pane
control guards were correctly fail-closed, not candidates for bypass.

## Extension-only correction

- `binding_identity` separates authoritative kind/owner/resource/binding/hold/token/collection
  fields from derived card text/items. Full expected snapshots permit newer versions only when
  that identity is unchanged; integer-only callers retain their strict version fence.
- Definite presentation CAS conflicts have bounded retries after re-proving identity. No retry
  invokes native restore. Saved record and membership annotation cuts stay fixed; acknowledged
  bind versions are journaled for original and rescue views. Unknown replies are not success.
- Rescue view, restart descriptor and adjacent original-workspace placement commit in one normal
  validated workspace transaction. Layout CAS conflicts retry only that presentation transaction.
  Standard Tabs/Stack helpers preserve existing structure; active workspace selection is not used
  as an origin guess. If the original occurrence disappeared, the captured workspace is preferred;
  absent that workspace, the stable existing main/first layout is a fallback, without recreating a
  removed named workspace. With no layouts remaining, a recovery main layout is created.
- A laid-out original outranks an unused canonical `agents-<resource>` descriptor, even outside the
  active workspace. An unused canonical duplicate cannot reserve/launch ahead of its exact placed
  original. Before eligibility/dispatch, a partial placed original retains only compatible known
  canonical configuration/testing observations in a transaction fencing both source records. Positive
  conflicts are not merged. After acknowledged handoff, canonical descriptors are retained with an
  advisory `restore_via` preferred-source hint, never deleted from observed absence of layout references.
  An unplaced hint is honored only while its compatible preferred view is placed; a placed alias ignores
  it. Placed aliases and protected unknown claims remain. Sessions, native processes and protected
  attempts are never deleted. Adoption does not recreate an unused canonical descriptor when an exact
  bound record exists.
- Existing-owner Reopen is extended only for protected, matching, durably proven pre-dispatch
  supersede. It reuses the original paused pane, retains the previous proof inside its one-shot
  intent and durably marks dispatch before invoking native restore. Ambiguous historical markers,
  changed authority, post-dispatch/uncertain attempts and managed holders still refuse. This is
  not an outside-Pi file lease. See `../recipes/reopen-saved-pi.md`.

No core capability, backend lifetime guarantee, native retry, journal reset or input replay is added.

## Evidence boundaries

`tests/test_agent_restore_publication.py` exercises pre/post-native cosmetic publication, final
view CAS, rescue binding/Unpause and real retarget/token/collection negatives using offline fakes.
`tests/test_agent_restore_regressions.py` covers original-workspace adjacent/atomic placement,
layout conflict, phantom ordering/adoption/retirement, protected unknown claims, generated dispatch
proof, pre-invoke durable phase and one-shot existing-pane Reopen. Existing restore, alias and
Reopen suites remain controls. These are deterministic functional/policy tests, not actual native
or visual qualification. Initial RED logs and expanded immutable-c715 baseline replay inputs are
retained outside Git with the task evidence. Supplemental proof tests were added after implementation.

Protected review of the first pin `891060deee51552ccd9c2608c4fd3b1e4c3bd1f2` required two changes:
a partial placed original lost its compatible canonical launch metadata, and a new layout key could race
canonical descriptor deletion despite observed-key fences. Both independent negatives were copied and
recorded RED before the follow-up product edits. `tests/test_agent_restore_review.py` retains those
behavior assertions, adapting only the renamed non-destructive helper/note for the second test, and adds
positive-field conflict and canonical metadata-CAS controls. The initial deletion optimization is removed;
the advisory retention hint is neither proof of non-reference nor native authority. Unknown/missing
hint acknowledgements are reported without undoing the completed native handoff or retrying native.
Original RED inputs,
review verdict and prior pin remain preserved.

The original range through `3db0c31225a55a239ba840c4c94f89940752f589` subsequently received protected
re-review, current gates and a separately receipted N3 native qualification, with the explicit two-view-only
visual acceptance in its retained OFFER. That cold/backend-restarted case did not qualify migration of
legacy receipts while the old native Pis keep running across a new core epoch.

## Separate owner recovery of legacy rescued Pis

A new core epoch leaves the old rescued Pi receipt stale; a held rescue may also have no acknowledged
binding version. Installation does not backfill either. Legacy Reopen still lacks pre-dispatch proof.
The installed-receipt epoch gate can require a full install rather than an extension-only release; ordinary
auto-restore may then reconsider complete old saved sources. Outside copies must not be assumed excluded.

The bounded new path extends **existing** `agents.restart` → `pi.restart`, not the reboot restore authority.
`agents.restart_paused` requires a fresh human-owner intent, an already placed exact saved Pi view and known
profile/account/model/testing/session/file/host/principal. It carries its purpose and exact entry proof in
the existing protected physical journal. Ordinary held restart and launching-principal authority do not
widen. Managed unknown writers, file aliases (including declared terminals) and retained unknown session
identities refuse before Stop/resume; no outside-session lease is claimed.

Positive old native exit precedes exactly one saved-session resume. Only a definite acknowledged primary
binding releases that chosen hold; other held aliases remain held. The current owner version participates
in the same presentation CAS. Host and protected-reservation Finish recheck owner purpose before typed
attestation and never turn matching readback into a missing ACK. Old agent-restore claims remain history;
Unpause/Reopen guards and native once-only fences are unchanged.

Both ordinary `after_resume` inbox continuation AND typed notice `continuity.attest` migration are suppressed
for this recovery. Old routing/reservations/messages remain held, and retained recovery UI cannot later
move them. Local conversation usability does **not** claim that old cooperative routing is restored.
Existing owner current-resource scope resume/grants can permit a fresh cooperative send, but old names,
membership, routes and exact grants need explicit current configuration; old typed lineage has no existing
future-only activation independent of its pending-notice migration. That limit belongs in the human choice.

Tests use fake native/core facts, including actual coordination handlers for host/reservation recovery.
RED evidence retained outside Git covers held admission, inbox/typed migration, host-purpose omission,
unavailable/file-alias/declared-terminal writers, unknown retained identities, missing ACK, positive-exit
contradiction, owner CAS and placed-view admission. Supplemental controls cover token/collection/launcher
refusals and preservation of other held aliases. The first package iteration's manifest error/timeout is
retained rather than promoted to PASS. New source still needs protected review, current gates and the
separately authorized ONE warm-core legacy N3 actual Pi case; no new native PASS is asserted here.
