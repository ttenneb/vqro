# relay-43: a saved session reported by another resource

Part 1 returns presentation to the exact original live resource/session; it never resumes a runtime or changes admission. Part 2 is the different-resource case, including another endpoint on the same host.

## Existing mechanisms

- Pi, Claude, Codex and tier1 preflight report optional bounded `running_elsewhere` refusal data, explicitly before native dispatch. Text, timeout, unknown effect and previously attempted native launch do not become no-effect evidence.
- The restart card derives names, resource IDs, tab/view location, host and provider from workspace/resource facts. These are reported locations, not hardware or filesystem identity proof. Switch uses existing `tabs.show` or `agents.show`; it never launches or resumes a native session.
- Agent Stop opens the existing `agents.stop` confirmation. Its selected-resource and optional native identity guard survive that dialog. A terminal uses existing `panes.close`, honestly labelled **Stop it (closes that pane) and resume here**. This path forces the existing confirmation even for an otherwise plain shell, pins its other-pane context and native identity, and never invokes an unconfirmed kill. A terminal not shown in a pane can first be opened through existing `tabs.show`.
- Stop acceptance is not native end. Missing/disconnected writers do not prove end. A native reported lifecycle end for the saved session can qualify. A terminal writer needs its own finished/exit evidence. Host substitution requires an explicit `owns_lifecycle: true` declaration whose core resource, provider, instance, backend reference, incarnation and kind were bound together, followed by end evidence for that exact host. Omitted, malformed, false or unbound ownership is unknown, never a positive default; a finished endpoint alone does not prove native end. A present endpoint's omitted ownership or changed host tuple invalidates captured host authority even when that endpoint is unavailable. A genuinely missing endpoint can still use its unchanged, explicitly qualified captured host's positive end. Killing a viewer/bridge cannot stand in for native end.

## One explicit Unpause action

A protected known pre-dispatch refusal may be retried only by the human owner, with coordination ready, the same saved record/version, fresh protected claims and positive end evidence for every recorded writer. Every matching writer observed since the card was created is added to monotonic custody before any early refusal, including finished/unknown writers and background card observations. Disappearance never removes a writer, and an uncertain journal write retains pending local custody. Every retained writer needs its own positive end proof; an incomplete/overflowing inventory does not grant retry. Identity-only observers retain negative inbox/Unpause authority.

The owner click prepares a metadata-only reservation, rechecks a fresh proof cut, then consumes that reservation before a single existing native restore invocation. Only confirmed exact resume proceeds to the existing fenced Unpause path in the same human action. A changed or unknown cut, partial binding, native unknown/post-dispatch result or consumed retry never dispatches again automatically, including on a later core epoch. A metadata-only preparation ACK may be recovered by a new explicit click; it is not native dispatch evidence. Tier1 explicit retry never silently changes into a fresh-shell fallback.

Location/status updates use live content, not repeated workspace transactions. The protected operational domain owns effect/refusal state; public cards do not manufacture restore or grant authority. Workspace view changes still use transactions and existing handoff/binding mechanisms. No Core protocol, native argv/process implementation or client capability is added.

## Reconnected original

A protected known pre-dispatch/no-effect hold permits part 1's presentation-only hand-back. The original remains the agents extension's live panel author, with a bounded binding notice and a popup containing current locations and existing Switch/Stop controls. Every other retained writer must positively end before the owner's Unpause invokes existing fenced admission; this path makes zero native restore RPCs. Known admission completes the hold. Normal `/new` observations on the already-bound original detach the old session-specific hold using fresh original/record/claim proofs; they do not reuse its launch certificate or grant input. The binding notice changes only on hold installation/completion, not on every location/status update; current status is live popup content.

## Evidence scope

Fake-only tests cover typed refusal, bounds, unknown outcomes, location/open commands, existing confirmations and target changes, positive end vs missing/accepted stop, owner/identity-only guards, epoch/record/claim cuts, actual rich/tier1 presenter flows and no automatic retry. These do not qualify a live runtime/backend/version tuple or authorize installation. Exact quick and independent runtime/authority reviews remain separate release gates.
