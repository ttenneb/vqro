# Pi / pi1 identity-only observer (#244)

## Boundary

`extensions/vqro-session.ts` is a separate observer, not the tier-1 inbox plugin. An installer substitutes exactly
one `/* VQRO_SESSION_PROFILE */ null` with `{profile,profile_revision,activation_path}`. The unmodified source is
inert. Settings/install/remove and native-session selection are separate components.

Callbacks first require both explicit `VQRO_SOCKET` and `VQRO_OBSERVATION_CONTEXT`. Windows and existing full
launch contexts (`VQRO_AGENT` / `VQRO_TIER1_LAUNCH`) are inert. There is no default endpoint, principal fallback,
core autostart, configuration/store discovery, input, prompt/body, grant, command or workspace mutation.

Only the one supplied activation marker is read, asynchronously and at most 4097 bytes, after context presence.
A regular, private, owner-matching, single-link file must match v/id/revision/family/integration/enabled and have
bounded nonempty installed_asset_revision. A missing/disabled/mismatched marker is inert on the next callback;
the consumer must independently reject stale/in-flight facts. Source configuration is never written.

One unref'd socket/timer attempt is bounded at 200 ms; callbacks return without awaiting network. No reconnect,
resend or queue is introduced. Only a hello advertising `ability/vqro.terminal-observation@1` and returning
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

## Actual CLI gap — not ready for full lifecycle qualification

`tests/pi_session_cli.mjs` separately loads each real package's CLI in RPC mode, with a private HOME, distinct
agent/agent1 config root, empty project, offline mode and no tools. Only get_state/new_session are sent, never a
prompt/model request. Installed global-extension discovery, startup identity, idle state, native new-session
identity and previous-file linkage pass for both versions.

**Quit end was absent in both real CLI controls.** RPC shutdown calls process.exit after native disposal, before
the observer's asynchronous marker-read/connection attempt can finish. No shutdown wait was added. Receipts
therefore say qualified:false; neither profile may be promoted to fully installable lifecycle support based on
SDK/fake success. Keeping an idle verified connection or adding a shutdown wait changes the agreed mechanism and
requires the owner's decision. TUI quit and native macOS execution remain unqualified.

Observed overhead in isolated Node 22 type-stripping imports was approximately 22–23 ms. Real private RPC startup
with observer was approximately 374 ms (Pi) / 382 ms (Pi1); these include native application startup and are **not
incremental observer overhead or an SLA**. No zero-latency claim or timing/scale certification is made.

## Reproduction

`python3 -m unittest discover -s tests -p test_pi_session_observer.py` runs private API/wire fakes. Set explicit
`VQRO_OBSERVER_PI_PACKAGE` and `VQRO_OBSERVER_PI1_PACKAGE` to selected package roots to opt into the separate native
SDK tests; absence is a skip, not qualification. `node --experimental-strip-types tests/pi_session_cli.mjs
<selected-package-root> <pi|pi1>` emits a private real-CLI receipt including the quit gap. Use a scrubbed environment
and private HOME; these controls never install into or inspect the user's runtime configuration.
