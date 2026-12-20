# Collections v3 policy decisions

## Layout organization is not coordination authority

The v3 policy intentionally drops parked v1's requirement for coordination `membership`
rights before arranging Helpers. Automatic landing is justified by the existing **protected
launch receipt** proving the exact initiating parent and observed child, plus normal workspace-
write admission. Manual **Add existing…** has only the ordinary workspace-write admission
required for moving an existing view.

Why: neither operation changes `reports_to`, grants, request routes, notice arming or native
execution. Requiring a separate coordination grant would prevent a permitted launcher from
seeing its new worker in Helpers without strengthening a layout-only operation. Helpers
membership grants no authority. Explicit done-by labels remain attributed to the actual caller.

Implementation reuses the existing one-shot `agent_notices_setup.finish_launch` registration
before landing. `collections_state.verified_launch` reads `coordination.notice.list`; it does
not trust ordinary restart documents, receipt arguments, names or focus as launch-parent proof.
It never registers a replacement receipt after a callback/restart or retries an unknown effect.
Failed placement returns the existing resource/recovery action and distinguishes known refusal
from an unconfirmed location. Exact native restore annotations join the existing restore CAS.

## Terminal workers: explicit release boundary

The shipped protected launch-receipt seam recognizes only managed Pi/Codex/Claude RPC launchers
and agent endpoints (`extensions/coordination_launch_notices.py`). Extending it to terminal
workers would be a new authority surface, not a cosmetic Helpers change.

For this release terminal (tier1) workers retain normal placement and say:
“terminal workers are not added to Helpers automatically; use Add existing”. Manual Add existing
and explicit Stack placement work for ordinary terminals without launching anything. A protected
terminal launch-receipt extension is a follow-up, not an ordinary-document fallback in v3.

## Identity and annotation lifetime review corrections

Nested managed launchers retain the actual extension actor and the original effective parent
principal/initiator. Collections verifies that forwarding connection against the core's
`client.list` supervision identity; treating actor as the parent would reject real launches.
Parent annotations capture the exact original view/occurrence and restore only through that
view's confirmed binding transaction. Existing Helpers still requires parent-occurrence
selection when the resource has repeated occurrences.

Organization annotations are not eternal retention roots: retention's existing grace/timer
reclaims orphan worker/Stack/profile documents in batches of at most 64 after 60 seconds,
with candidate-document, every observed reference-bearing layout/view/settings document,
and known-absent binding-target CAS guards. References returning within the grace cancel expiry.
Older layout Undo can outlive this organizational annotation grace; no unlimited historical roster
or execution recovery is promised.

The release does **not** add a generic prefix/key-set transaction precondition. Therefore an
unknown new reference key created in the commit gap can still lose post-grace organization
metadata (archive/done, Helpers owner/occurrence/restore association) and shared presentation
preferences. Cleanup never changes layout/views/resources/execution/authority. This residual
window is accepted for this release; a generic whole-reference-set precondition is a core
follow-up. Guarded existing-key and known-absent-target races abort; tests also explicitly
characterize the remaining new-key window rather than claiming it is atomic.

Worker annotations now record an opaque binding version mirrored on the ordinary view,
resource and native identity, plus action-time workspace entry CAS. A same-view-ID rebind to
another resource/version cannot inherit old work annotations. Display-only declaration edits
are not confused with a native worker rebind; confirmed restore updates both bindings in its
existing transaction. Helpers also writes its explicit shared default profile record in the
same creation transaction, independent of standalone agent preferences.

Regression evidence: `tests/test_stack_policy.py` covers protected parent/child mismatch,
layout edits without membership grants, concurrent parent ownership changes, manual terminal
addition, annotation/occurrence mismatch, archive confirmation, and exact restore CAS;
`tests/test_launch_placement.py` checks explicit placement and one-spawn recovery.
