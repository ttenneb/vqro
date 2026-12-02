# Identity-only native session observers

Implementation is opt-in metadata reporting, not the full tier1 inbox integration. Native hooks/config installation belongs to Settings and is not performed by this code.

## Reporter

`vqro-session-report claude|codex --profile ID --revision N --profile-state ABS_PATH` consumes only native SessionStart/SessionEnd metadata. It requires explicit `VQRO_SOCKET` and `VQRO_OBSERVATION_CONTEXT`; existing full-tier1 `VQRO_AGENT` suppresses it. Without context it returns before extra state/input IO, discovery or network. All paths return exit0/empty stdout/stderr; no error/input/context text is injected into a runtime.

The activation file is an explicit private `integrations/profiles/ID/activation.json`, opened through no-follow directory descriptors, regular, owner-only and matching profile/revision/family/integration. Revocation/mismatch is inert. Active IO has one200ms front-end budget (including stalled stdin/connect/read), with bounded input/reply frames; ordinary executable loading adds cost. No physical syscall cancellation/lifetime guarantee is claimed. The standalone process does not join its disposable worker after timeout. It never autostarts/discovers a core and never retries a launch.

The reporter deliberately bypasses generic `client::connect_with`, which adopts inherited VQRO_PRINCIPAL. Hello presents only observation_context; the explicit ability and complete `{verified:true,resource,provider,terminal_incarnation,context_id,epoch}` binding are mandatory. No caller-reported resource selects a pane. The subsequent terminal.observe payload is a whitelist of native ID/cwd/file/reason, profile, root classification, writer and optional wrapper-produced artifact receipt. Native input text/transcript contents/unknown fields are not copied. Malformed lifecycle input publishes a bounded unknown fact, withdrawing stale identity eligibility.

This is same-user cooperative reporting, not process-image/mode attestation or an assertion of OS foreground ownership. Credential publication/fencing is supplied by the separately reviewed core piece.

## Selection and durable metadata

`session_observer.py` consumes only core terminal.observation events and materializes `doc/agent-integrations/observations/<resource>` via transactions. It does not create pull declarations, grants, routes, model calls or runtime effects. `agent-integrations-status` is live per-profile content; inspect is read-only metadata access.

The reducer bounds candidates16, writers128, packet IDs128 and issue codes16. It never evicts a competing candidate to make one primary. A single qualified native root can be unique; independent nested/different native identities compete. Native child facts do not create a root. Only exact native predecessor relations retire a predecessor; fork/reload reason alone is not an end. End matches only its identity. Unsequenced reopen/change, malformed facts, missing continuity, capacity, profile drift and known observation gaps are ambiguous. Receipt order/clock/PID/title/argv never supplies native order or foreground proof.

`lifecycle_qualified` defaults false in the public profile. Start metadata is still recorded, but end_not_qualified prevents unique automatic selection. Installation/schema/trust, observed metadata and restoration eligibility are separate facts; no observed start promotes end qualification. Pi and pi1 share the native Pi dedup family but retain separate explicit profile/executable identity.

Consumer restart is conservatively treated as an observation gap; automatic selection for the old context is withdrawn, not guessed from persisted status. Same-core bounded event replay is a possible later improvement, not implemented or promised here. Workspace edits cannot become fresh proven observations: an in-process confirmed-value seal detects history drift; inspect downgrades after drift/failed writes/degraded cache. This is not a sandbox against an intentional same-user core/extension owner.

No hand-typed restore effect is implemented in this piece. Piece4 must reuse existing claims/coherent source guards, exact profile revision, current inspect result, safe bundles and fresh native/bundle confirmation. It must not trust a raw unique document alone or silently install the full inbox plugin. Known user-ended/gapped/unsupported histories remain shell fallback. Unknown dispatched effects remain fenced.

## Qualification boundary

Pure policy/consumer and private fake-wire tests cover identity-only behavior, wrong/partial/old hello, owner-env non-adoption, disabled/aliased marker, unknown data, child/parallel roots, lifecycle continuity, stale writers/origins, capacity, gaps and history edits. Exact native versions/modes/platforms require separate receipts; source/SDK fixture success is not native CLI delivery evidence.

Private network-isolated probes of Claude2.1.329 and Codex0.170.0 used fresh HOME/config roots, no login or model prompt, only control-C shutdown. No lifecycle packets were observed: Claude remained in onboarding/early exit; Codex presented sign-in. These runs do not qualify native start/end. Private homes were removed, receipts retained; no human config/auth/session stores were used. Native Codex trust was not bypassed or fabricated. Profiles remain liveness-unqualified pending permitted native qualification.

Pi/PI1 implementation and separate version/mode evidence are documented in pi-session-observer.md. RPC evidence cannot be silently promoted to TUI, and missing native mode evidence is not manufactured from a profile selector. Native macOS execution remains unqualified without a runner. Exact gate/review receipts, packaging bytes and catalogue rows are supplied separately; there is no real install claim in this implementation.
