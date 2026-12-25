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
  original. After acknowledged handoff, compatible unused canonical restart metadata may retire;
  richer saved configuration/testing observations are preserved. Placed aliases and protected
  unknown claims remain. Sessions, native processes and protected attempts are never deleted.
  Adoption does not recreate an unused canonical descriptor when an exact bound record exists.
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

Independent protected review, release gates and a fresh real N-session/N-original-view core plus
backend reboot regression are still required. No native reboot PASS is asserted here.
