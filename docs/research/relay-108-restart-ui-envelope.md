# Relay108: restart failed before native admission on a UI envelope

Read-only evidence from the human's existing r276 attempt: Full diagnostics reported
“restart command has unexpected or missing semantic fields”. Initial exact-session, native guard/get_state,
pane, runtime/backend and recorded-reference checks passed. Current Sol/high/OpenAI model selection differed
from the saved Opus/medium/Anthropic preset, intentionally allowed by relay106; no account-picker remedy was
indicated. Null queue was unknown, not an empty-queue witness. No investigator acted on the live agent.

## Exact failing boundary

The TUI supplies context.layout. `vqro_ext.Vqro._call` carries it into nested command.invoke calls. Agents
forwards the confirmation to Pi; Pi strips nonsemantic context for its own strict handler but its SDK still
retains the window layout. PiRestartContinuity then sends notice.restart.prepare, and the SDK adds context
again. Coordination previously forwarded this envelope into the protected semantic validator. Its required
keys are op/source/attempt/launcher, optional guard; context is not a semantic field, so it correctly refused
before creating an intent or approaching native queue/stop/spawn.

The fix is the existing `command_payload` opt-in at Coordination's notice.* public-command boundary, not a
relaxed exact-key validator. The authenticated core callback, managed-client join, owner/launcher checks,
guard, operation-cache and protected writer remain unchanged. Other UI metadata shapes must still be objects;
unknown semantic fields and spoofed UI identity remain rejected. The audit found the same envelope exposure
on strict notice.launch/list/arm/settled and accounts.continuation.confirm; those receive the same boundary
normalization. Fresh review found tier1.restore on the real UI restore chain has the same omission; both its
full-plugin and identity-only exact shapes now opt in through the existing helper, after the unchanged
platform guard. Its record/identity/session/no-replay checks remain unchanged. Pi restart/restore/resume and
existing Accounts claim handlers already opt in. The optional agent-notices.arm has a latent mismatch but no
established UI caller; it is explicitly a follow-up, not changed here.

## Why prior evidence did not catch it

Composed unit fixtures called FakeCore.invoke/CoordinationService directly, bypassing the SDK envelope.
The relay106 private owner-confirmation harness sent context.view, but no context.layout on confirmation.
It proved owner→worker and native evidence, not the actual TUI-layout path. Claims that it proved the full
human click path were too broad.

`test_restart_ui_context.py` now drives the actual SDK encoder/injection and protected service with a sanitized
r276-shaped current model/old preset, stable session, shared recorded references, guard/get_state and null
queue. Popup→confirm reproduces the exact pre-fix refusal. A bare-RPC control passes; malformed/unknown
semantic and spoofed-authority controls stay refused. Sibling strict notice and continuation boundaries are
covered. Native/private qualification must send TUI-shaped context.layout through actual public commands,
so installed SDKs inject it rather than the harness fabricating a semantic payload.

Known refusal classes now produce plain reason headlines; genuinely unknown reasons keep the generic
fallback. Confirmation Details use short safety/placement text, preserve unplaced/alias/custom-launcher
and missing-safe-check disclosures, and omit protocol-internal paragraphs. A nested Full diagnostics action
uses the existing report job so original technical reasons remain discoverable even for unknown prepare
refusals. Full diagnostics retain technical evidence. No input replay, new stop authority, retry policy, native probe or account switch is introduced.
