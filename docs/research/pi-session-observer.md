# Pi / pi1 identity-only observer (#244)

## Boundary

`extensions/vqro-session.ts` is a separate observer, not the tier-1 inbox plugin. An installer substitutes exactly
one `/* VQRO_SESSION_PROFILE */ null` with `{profile,profile_revision,activation_path}`. The unmodified source is
inert. Settings/install/remove and native-session selection are separate components.

Callbacks first require both explicit `VQRO_SOCKET` and `VQRO_OBSERVATION_CONTEXT`. Windows and existing full
launch contexts (`VQRO_AGENT` / `VQRO_TIER1_LAUNCH`) are inert. There is no default endpoint, principal fallback,
core autostart, configuration/store discovery, input, prompt/body, grant, command or workspace mutation.

Only the one supplied activation marker is read, at most 4097 bytes, after context presence: asynchronously for
start, synchronously for shutdown. A regular, private, owner-matching, single-link file must match
v/id/revision/family/integration/enabled and have nonempty installed_asset_revision of at most 256 UTF-8 bytes. A missing/disabled/mismatched marker is inert on the next callback;
the consumer must independently reject stale/in-flight facts. Source configuration is never written.

A start publication has one unref'd 200 ms attempt; callbacks return without awaiting network. A verified,
publication-ACKed socket may remain idle and unref'd, with no idle timer or supervision. Shutdown rechecks the
marker synchronously and makes at most one small best-effort write on that same healthy idle socket, then closes
it. It creates no connection, timer, network await or retry. Dead/backpressured sockets and revoked markers yield
a real gap, never synthetic end. The marker read is byte-bounded, not a hard real-time filesystem guarantee.
No reconnect, resend or application queue is introduced. Stream is exactly `agent-session`. Only a hello advertising `ability/vqro.terminal-observation@1` and returning
`observation:{verified:true,resource,provider,terminal_incarnation,context_id,epoch}` permits publication.
Missing/partial/unverified binding is not success. Core binding fields are not native root/process evidence and
are never supplied as a pane assertion by the observer. Publication ACK is not native-restoration evidence.

## Native lifecycle facts

- `session_start`: exact `getSessionId()`, optional `getSessionFile()`, `ctx.cwd`, native reason. Only native
  new/resume/fork `previousSessionFile` supplies `previous.file`; no transcript/header search or filename guess.
- `session_shutdown`: native quit becomes end; reload/new/resume/fork becomes transition, not inferred end.
- An owning native AgentSession is a native-root, **not OS foreground/root process**. Independently started
  nested/parallel runtimes get independent writer identities and compete; no PID/ancestry inference is made.
- Missing/invalid/unsupported native data becomes unknown/session:null/source:invalid_native_payload. It never
  silently retains an older identity. Unknown payload/error text is not transmitted.
- Writer incarnation is random per observer instance; seq is local callback order, not native cross-writer order.
  Cancellation/loss can create gaps. Optional artifacts are only bounded wrapper evidence already supplied by
  the verifying restore wrapper, not installer intent.

## Separate source/API qualification

The explicitly selected packages were independently inspected and exercised: Pi **0.87.0** and Pi1 **1.5.2**.
They are not inferred compatible from branding. Relevant native sources (package-relative paths):

| Surface | Pi 0.87.0 | Pi1 1.5.2 |
|---|---|---|
| Native start/shutdown schema | dist/core/extensions/types.d.ts:417–423,479–484 | same file:595–601,657–662 |
| Owning runtime teardown/new/resume/fork | dist/core/agent-session-runtime.js:101–246 | same file:101–246 |
| Native reload | dist/core/agent-session.js:2603–2625 | same file:3094–3133 |
| Context getter ownership | dist/core/extensions/runner.js:551+ | same file:621+ |

`tests/pi_session_native.mjs` imports each actual package's SessionManager, ExtensionRunner, AgentSessionRuntime
and reload method. Private generated saved files and an inert model factory produce ten native lifecycle events:
startup; shutdown-new/start-new; shutdown-resume/start-resume; shutdown-fork/start-fork; shutdown-reload/start-reload;
shutdown-quit. Exact resume keeps its id, new/fork change it, previous file and cwd are preserved. Pi1's extra
credential-write-settlement service dependency is explicitly inert in this fixture. There are no models/logins or
real saved conversations. Receipts contain exact source hashes; SDK/controller success is **not CLI qualification**.

## Actual CLI qualification and repaired shutdown gap

`tests/pi_session_cli.mjs` separately loads each real package's CLI in RPC mode, with a private HOME, distinct
agent/agent1 config root, private generated saved fixture, empty project, offline mode and no tools. It uses
read-only state and native new/resume/fork controls plus a private native extension reload command. The reload
control is transported as a slash command, not conversation content; a before_agent_start audit proves no model
turn runs. No real saved conversations, credentials, login or model requests are used.

**Initial pin 24a71eca lost quit end in both real CLIs.** RPC shutdown calls process.exit before asynchronous
marker-read/connect completes. Those initial qualified:false receipts remain valid historical gap evidence.
The coordinator approved the narrow retained-socket/synchronous-marker repair, without network await or added
shutdown wait. Corrected real private controls observe startup, all four native transitions and matching new
starts, and quit end for both versions; receipts bind the exact observer source hash. Each actual CLI receipt
states the exact version/platform and `lifecycle_qualified`; it is true only when those actual start/end/transition
controls pass on Linux or macOS. SDK/controller receipts always state `lifecycle_qualified:false` and
`native_execution:"fixture-only"`, even when their own tests pass. Missing/false lifecycle qualification must not
be upgraded from source/API/fake evidence. The fixture lets a healthy
start ACK settle before issuing controls; this is not a delay in the observer or native shutdown path.

Dead/backpressured/pending-unverified connections, partial publication ACK and revoked marker controls remain
fail-closed with no new connection, timer, resend or synthetic end. A missing report still means unknown. TUI
execution, a real new-core/backend composition and native macOS execution remain separate/unqualified; native
RPC qualification does not override their gates or authorize installation.

Initial isolated Node 22 type-stripping imports measured approximately 22–23 ms; corrected-source receipts
measured 23.6 ms (Pi) / 23.2 ms (Pi1). Initial real private RPC startup
with observer measured approximately 374 ms (Pi) / 382 ms (Pi1); corrected saved-fixture runs measured approximately
349 / 357 ms. These include native application startup, use different fixtures, and are **not an incremental
observer overhead measurement or an SLA**. No zero-latency claim or timing/scale certification is made.

## Reproduction

`python3 -m unittest discover -s tests -p test_pi_session_observer.py` runs private API/wire fakes. Set explicit
`VQRO_OBSERVER_PI_PACKAGE` and `VQRO_OBSERVER_PI1_PACKAGE` to selected package roots to opt into the separate native
SDK and real private CLI tests; absence is a skip, not qualification. `node --experimental-strip-types tests/pi_session_cli.mjs
<selected-package-root> <pi|pi1>` emits a private real-CLI receipt including the quit gap. Use a scrubbed environment
and private HOME; these controls never install into or inspect the user's runtime configuration.
