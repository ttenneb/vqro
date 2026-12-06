# Pi / pi1 identity-only observer (#244)

## Boundary

`extensions/vqro-session.ts` is a separate observer, not the tier-1 inbox plugin. An installer substitutes exactly
one `/* VQRO_SESSION_PROFILE */ null` with `{profile,profile_revision,activation_path}`. The unmodified source is
inert. Settings/install/remove and native-session selection are separate components.

Callbacks first require both explicit `VQRO_SOCKET` and `VQRO_OBSERVATION_CONTEXT`. Windows and existing full
launch contexts (`VQRO_AGENT` / `VQRO_TIER1_LAUNCH`) are inert. There is no default endpoint, principal fallback,
core autostart, configuration/store discovery, input, prompt/body, grant, command or workspace mutation.

The observer performs NO filesystem operation on start or shutdown. Endpoint and pane credential come only
from inherited explicit environment; profile id/revision are installed literals, and session/mode are native
in-memory API facts. Legacy activation_path remains installer-ABI-compatible but is never accessed. All
activation/revocation authority belongs to the consumer, which must reject disabled/stale/in-flight facts and
old eligibility against its own current activation/revision records. Settings must commit public registry
withdrawal before filesystem cleanup; deleting a marker alone is not authoritative revocation. An already-running
revoked runtime may still send local metadata into the raw event stream; the consumer discards it for eligibility.
There is no stop-before-wire confidentiality claim. Source configuration is never written.

A start publication has one unref'd 200 ms attempt; callbacks return without awaiting network. A verified,
publication-ACKed socket may remain idle and unref'd, with no idle timer or supervision. Shutdown makes at most
one small best-effort write on that same healthy idle socket, then closes it. It creates no connection, timer,
filesystem request, network await or retry. Dead/backpressured sockets, including a pending write below the
high-water mark, yield a real gap, never synthetic end. No marker worker/request can linger after natural exit.
The deadline is checked again before hello/publication/ACK acceptance; late responses never become success.
No reconnect, resend or application queue is introduced. Stream is exactly `agent-session`. Only a hello advertising `ability/vqro.terminal-observation@1` and returning
`observation:{verified:true,resource,provider,terminal_incarnation,context_id,epoch}` permits publication.
Missing/partial/unverified binding is not success. Core binding fields are not native root/process evidence and
are never supplied as a pane assertion by the observer. Publication ACK is not native-restoration evidence.

## Native lifecycle facts

- `session_start`: exact `getSessionId()`, optional `getSessionFile()`, `ctx.cwd`, native reason. Only native
  new/resume/fork `previousSessionFile` supplies `previous.file`; no transcript/header search or filename guess.
- `session_shutdown`: native quit becomes end; reload/new/resume/fork becomes transition, not inferred end.
- `native_mode` is read once from actual native `ctx.mode`: tui/rpc/print, otherwise unknown (also on a missing
  or throwing getter). Profile configuration, argv, branding and hasUI never manufacture it. Mode-scoped
  qualification must match this field; missing/unknown mode cannot inherit an earlier eligible selection.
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
controls pass on the actual Linux or macOS runner in the receipt's explicit `native_mode` (`rpc` or `tui`).
RPC evidence never qualifies TUI mode. SDK/controller receipts always state `lifecycle_qualified:false` and
`native_execution:"fixture-only"`, even when their own tests pass. Missing/false lifecycle qualification must not
be upgraded from source/API/fake evidence. The fixture lets a healthy
start ACK settle before issuing controls; this is not a delay in the observer or native shutdown path.

Dead/backpressured/pending-unverified connections and partial publication ACK controls remain
fail-closed with no new connection, timer, resend or synthetic end. Revoked profile packets are consumer-rejected;
shutdown no longer accesses the activation file. A missing report still means unknown.
A real new-core/backend composition and native macOS execution remain separate/unqualified; native RPC
qualification does not override another mode/platform or authorize installation.

### Actual no-model-turn TUI controls

`tests/pi_session_tui.py` runs each selected real CLI without a mode override in a private stdlib PTY, HOME,
agent/agent1 config, empty cwd and custom private session directory. Global autoload is exercised, not explicit
`-e` loading. An independent private audit records native `ctx.mode == "tui"`, `ctx.hasUI` and idle state. Native
built-in model metadata may exist without supplied model/auth configuration; this is not a model call or login.
A before_agent_start audit must stay absent throughout.

Only native lifecycle commands/keys are sent: `/new`, `/resume` plus the private session picker, `/fork` plus its
private message picker, `/reload`, and empty-editor Ctrl-D. A fixture is generated by the selected version's
SessionManager in the private directory; no real session is read and no conversation prompt is submitted. The
fork's prefilled synthetic draft is cleared with one native clear key before another command. Native command
branches/key definitions are source checked separately in both installed versions, and identities/previous files
are asserted from actual received packets. Connection close is never counted as end.

Per-mode receipts keep tested_events explicit. TUI lifecycle_qualified becomes true only after start, all four
transitions and matching starts, and same-session normal quit with exit0; otherwise it stays not-qualifiable.
Both selected Linux versions pass these controls without a model turn. TUI control itself required no transport
change. The follow-up source adds actual-context `native_mode` and removes ALL observer filesystem work;
fresh RPC/TUI receipts bind its new source hash. Earlier source hashes and RPC-only receipts remain distinct historical evidence, not
qualification of the new bytes or another mode.

Initial isolated Node 22 type-stripping imports measured approximately 22–23 ms; corrected-source receipts
measured 23.6 ms (Pi) / 23.2 ms (Pi1). Initial real private RPC startup
with observer measured approximately 374 ms (Pi) / 382 ms (Pi1); corrected saved-fixture runs measured approximately
349 / 357 ms. These include native application startup, use different fixtures, and are **not an incremental
observer overhead measurement or an SLA**. No zero-latency claim or timing/scale certification is made.

### Exact-file idle saved-session TUI resume

`python3 tests/pi_session_tui.py <package-root> <pi|pi1> --exact-session` starts the real native CLI with
`--session <absolute generated file>`, no `-e`, `--no-extensions` or session-dir override. Only the globally
installed compiled observer is used; its compiled hash is recorded separately from canonical template5ee05ab3.
An ordinary independent extension sentinel must also autoload. The fixture is generated by the selected native
SessionManager, never read from real stores or submitted as a model prompt. Actual start and normal Ctrl-D end
must match its exact native id/file/cwd and tui mode, with idle UI, exit0 and zero model turns.

Both selected Linux versions pass. Receipts label `qualification_scope:saved-session-idle-resume` and
`saved_session_idle_resume_qualified:true`; lifecycle_qualified and transitions_qualified stay false in these
narrow receipts. Native initial source remains startup (not fabricated resume). This proves only native idle
saved-session startup/quit, not core/bundle/installer or arbitrary human/provider configuration. The unrelated
extension sentinel proves ordinary extension loading is not globally disabled, not real provider authentication.

Coordinator acceptance preserves the residual: **"first suite run 9/10 (1 unexplained Pi 0.87.0 zero-packet miss);
then 20/20 exact-session runs (10 per version); failure mode UNKNOWN".** The first suite mixed exact-session and
other controls; it is not a set of 10 exact-session attempts. Two isolated independent Pi positives also remain
separate. Cause is unproven; no retry/replay or producer budget change was added, and missing publication never
confirms a restored identity.

Failure receipts now always include the independent audit factory/session-start timestamps, ordinary extension
load marker, native PI_TIMING observer module-import/factory labels when emitted, and receiver connection,
hello/reply, publication/reply/close timestamps. Stages remain observations, not inferred native invocation
order or a guessed timeout cause. Native timing output is test-only instrumentation and may affect timing;
missing native labels mean unknown, not proof the observer did not load. Canonical observer bytes stay unchanged.

## Filesystem lifetime correction

Platform review found async marker IO retained natural Node exit past the logical budget and synchronous
shutdown verification blocked the callback. An unref Worker still measured 684 ms under a private 600 ms open
interposer; removing only shutdown filesystem work still left startup at 889.9 ms. Those are historical HOLDs,
not qualifying evidence. The coordinator then moved ALL activation/revocation enforcement to consumer records
and ruled out observer filesystem work entirely; no sidecar, timer supervision or lifetime exception was added.

The new no-filesystem source under the same interposer measured 104.8–110.1 ms total child at startup and
101.8–107.5 ms at shutdown (three each); callbacks were 1.15–1.22 / 0.046–0.060 ms. Start/end packets still arrived.
`test_no_filesystem_lifetime` compiles the Linux-only owned-path interposer privately, proves its 600 ms delay
actually works and emits an owned-path-open event, then requires no such events during startup/shutdown
and keeps the callback budget under 200 ms. Whole-process wall time is not an assertion: Node startup and
scheduler contention are outside that product budget (the 3 s subprocess timeout remains a hang guard).
Public-API spies also forbid all sync/async fs functions throughout start and shutdown. These are local
regressions, not macOS, core
composition, installation or timing/scale certification.

## Reproduction

`python3 -m unittest discover -s tests -p test_pi_session_observer.py` runs private API/wire fakes. Set explicit
`VQRO_OBSERVER_PI_PACKAGE` and `VQRO_OBSERVER_PI1_PACKAGE` to selected package roots to opt into the separate native
SDK and real private CLI tests; absence is a skip, not qualification. `node --experimental-strip-types tests/pi_session_cli.mjs
<selected-package-root> <pi|pi1>` emits a private real RPC CLI receipt. `python3 tests/pi_session_tui.py
<selected-package-root> <pi|pi1>` emits the separate private TUI receipt, including explicit partial coverage if
any native control cannot run model-free. Use a scrubbed environment and private HOME; these controls never
install into or inspect the user's runtime configuration.
