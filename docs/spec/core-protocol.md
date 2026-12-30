# vqro core protocol, v0

> **Status:** this is the living protocol of a **working prototype, and fluid**: it documents what the code does
> today and will change as we learn. Nothing here is frozen yet (`../roadmap.md`, step 5).

Status: implemented in slice 1 (`src/server.rs`), not frozen (D16). JSON-RPC 2.0, one message per line, over the
core's local endpoint (below). Both sides may send requests:
the core forwards `command.invoke` to the connection that registered the command. Errors carry a stable
`data.kind`: `invalid`, `conflict`, `not_found`, `unavailable`, `forbidden`, `backend`, `disconnected`, `io`,
`durability_unconfirmed`, `timeout`, `overloaded`, `unsupported`, `stale_generation`, `too_large`.

## Endpoint and transport (D12, D22 confirmed)

- The core listens on one **local endpoint**: a reliable, ordered byte stream per connection, reachable only by the
  user who started the core. `VQRO_SOCKET` names it. Clients, extensions, providers and bridges treat the value as
  **opaque within the local transport namespace**: they pass it unchanged to the transport helper, never build
  paths next to it or assume a file exists. The Windows helper validates the local namespace before opening. On Unix it is a Unix socket path (mode 0600; default `<state dir>/vqro.sock`). On Windows
  it is a named pipe name (`\\.\pipe\vqro-<state-dir id>`, a stable hash of the canonical per-user state directory)
  whose protected DACL admits only the starting user's SID and which rejects remote clients. Distinct scratch state
  directories select their default endpoints by that hash; `VQRO_SOCKET` overrides the default on either platform.
- Windows endpoints must be `\\.\pipe\<name>` (ASCII-case-insensitive prefix, non-empty name, no further backslash
  or embedded NUL). Remote UNC hosts, `\\?\`/device forms and file paths are refused before opening; accepted names
  retain their original spelling. Unix endpoint spelling and validation are unchanged.
- **Local trust boundary:** same-user processes are trusted, not a particular executable. Each server pipe instance
  explicitly sets its owner and protected DACL to the starting process's **TokenUser SID**, never its default/group
  owner. Before exposing a Windows connection to any protocol writer, clients check pipe type/client end and read
  the **connected object's owner** (`GetSecurityInfo`, `SE_KERNEL_OBJECT`, `OWNER_SECURITY_INFORMATION`); it must
  exactly equal their TokenUser SID. Group owners (including Administrators), other-user owners and every failed
  query are refused before hello, credentials or other bytes. No PID lookup is used as identity proof.
  SQOS remains identification-only. Auth-refused automatic-start probes report `unavailable` and stop, never count
  that endpoint as running/absent or select another name. Default endpoint resolution may first create/canonicalize
  the state directory; a refusal still prevents core startup and opening the workspace store.
  Privileged administrators/holders of `SeRestorePrivilege` or `SeTakeOwnershipPrivilege` are outside this boundary:
  restore privilege can assign an arbitrary valid owner SID; take-ownership privilege permits taking ownership only
  with legitimately assignable SIDs, not arbitrary reassignment by itself. This is not protection against such actors.
- Messages are UTF-8 JSON, one per line, separated by LF. Open the endpoint in binary mode: no newline translation.
  A method-bearing message with a missing or null `id` parses as a notification, not a request. In particular,
  `workspace.apply` with `id:null` is not dispatched as a mutation; stream/provider notifications retain their
  documented notification semantics.
- Where the native transport supports a request-input half-close (Unix sockets), clean request-input EOF is
  one-shot: the serving core finishes already-read valid requests under
  normal admission limits, locally flushes their replies, then closes the response half and runs connection cleanup.
  It cannot issue new callbacks after input EOF. Clients must keep reading if they want those replies; subscriptions,
  interactive streams and command owners keep a full-duplex connection instead. This is not remote-read/delivery
  acknowledgement: reset, write failure, protocol/queue failure or core shutdown can still make an admitted effect
  indeterminate. Inspect state/history, never replay it automatically. No admitted write is rolled back.
  Windows named pipes do not support this half-close: clients keep the full-duplex connection open until they have
  read their replies, then close it. Tokio's named-pipe write shutdown only flushes; it does not send request EOF.
- Stdlib CPython 3.11+ on Windows uses `extensions/vqro_transport.py`: synchronous SDK clients use overlapped
  named-pipe reads/writes through `_winapi`; asyncio providers use the Windows proactor loop's
  `loop.create_pipe_connection`. Neither uses synchronous `open()` of the pipe, whose handle serializes reads and
  writes. Endpoint names are passed through unchanged. Linux simulations cover both paths; native Windows smoke
  validation remains required (`tests/windows_pipe_smoke.py`; `../research/windows-python-transport.md`).
- The per-platform state directory holds the store and logs: `VQRO_STATE_DIR`; else on Unix
  `$XDG_STATE_HOME/vqro` or `~/.local/state/vqro`; on Windows `%LOCALAPPDATA%\vqro\state`.
- **Stopping the core** is a protocol request, not a pidfile and a signal: `core.shutdown` (below, Session). Platform
  signals (Ctrl-C, SIGTERM on Unix) remain extra ways in that run the same ordered stop.

## Session

| Method | Params | Result |
|---|---|---|
| `hello` | `client?` or `extension?` (name), `extension_token?` (supervised lifetime proof), `profiles?`, `features?` (rendering clients, D29; at most 256 names of 1-128 bytes each) | `server`, `version`, `protocol`, `you` (author id), `epoch`, `seq`, `build?:{sha256}`, `safe_mode` |
| `core.shutdown` | | `outcome: "accepted"` |

Hello may report `startup_notice: "caller_restart_unprotected"`: this launch lacks independent protection from
its caller's lifetime. `vqro status` displays a plain warning and next action. Null/absent or unknown notices do
**not** establish protection; clients ignore unknown values. This diagnostic never grants backend lifetime or
authority, changes explicit shutdown, or requests automatic restart. Platform launch mechanisms and their limits
are documented in [core caller detachment](../research/core-caller-detachment.md).

Hello and `workspace.snapshot` report `build:{sha256:"<64 lowercase hex>"}`: an executable-image SHA-256,
computed once by a background boot worker, never on the core startup/RPC critical path or under the core mutex,
and never a source commit. **Provenance limit:** Linux opens the actual running-image handle; non-Linux opens
the startup executable PATH, not an independent kernel image handle. Replacement before that open can hash a
different image; holding the opened descriptor protects only against later pathname replacement. The portable
field must not be treated as stronger kernel-image proof on those platforms. `build` can be briefly
ABSENT just after startup; read/worker failure leaves it absent and the core operational. Absent means UNKNOWN,
never a matching digest or authority. Older cores without the field are unknown too. Extension-only release
waits at most five seconds for known hello/snapshot build metadata on its same non-reconnecting connection,
then refuses with a plain unknown-image reason before staging or dispatch. Only metadata reads repeat; the
wait never resends a mutation or resets its absolute budget. Release qualification compares
this image identity with the qualified installed baseline and retains workspace compare-and-swap; a different
core epoch alone does not invalidate an identical qualified image. Epoch scopes event cursors and effect IDs
only, never authority. Restart during an already-running release still stops that operation; no mutation replay
or automatic recovery is implied by a matching image.

Hello and `workspace.snapshot` also report the core's own informational
`machine:{id:null|digest,os_family:"posix"|"windows"|"unknown",name?}`. The id is an
application-namespaced SHA-256 OS-source observation, never a raw OS id or shared-machine proof.
Providers may publish independent `machine` and epoch/connection-qualified `files_shared` resource
facts; absent facts are unknown. The generic Python helper `Extension.files_shared_posix(resource)`
checks fresh shared-state-path/POSIX evidence via one bounded authoritative snapshot read, never a
cached positive, machine-id equality or arbitrary installed paths. Required-artifact verification remains
mandatory; staging alone does not prove every artifact readable.
See [provider-v0 §9.6](provider-v0.md#96-runtime-bridges-g17) for privacy, bounds and qualifications.

Every change records its connection's author: `ext:<name>` only after verifying the existing managed-lifetime
`extension_token`; otherwise `client:<connection id>`. Unverified extension/client labels cannot reserve an `ext:`
author. Human-readable client labels remain in `client.list`, with each client's declared `profiles` and `features`
(null when not declared; older cores ignore them). A rendering client declares the profiles it implements (`base`,
which includes recovery; `terminal`; `keys`) and the optional UI feature ids it renders (bare names such as `items`
mean `vqro.items`). They are reported for diagnostics and dependency facts, never used to tailor shared content:
content carries its own fallback. D24 invocation proofs still carry original-invoker attribution; these labels remain
ownership/collision hygiene, not persistent principal identities (D8/D24).

### Connection-known principals (AS6)

This is accident-proof attribution, **not security** (D8); it creates no human/agent mode or new credential.
Principals are opaque, case-sensitive strings of 1–256 UTF-8 bytes without whitespace, Unicode Cc controls
or the same pinned Unicode16 Cf format characters refused in labels. Ordinary combining/variation characters
are not stripped or normalized. Invalid legacy owner names remain unresolved and require explicit recovery.
`undeclared` is reserved for unknown identity. Display/client names never resolve identity. See also
[coordination-v0 §3](coordination-v0.md#3-principals), which uses this generic seam but owns its own rights policy.
The core declares this seam as `ability/vqro.principals@1` in hello `provides` and manifest dependency facts: every
`command.invoke` callback carries the core-resolved `principal` (or `undeclared`), `actor`, `initiator` and `caller`.

A launcher configures identity once in `hello.identity`: `{kind:"principal", principal:"…"}`; the TUI and OpenTUI use
`{kind:"owner"}` to resolve `doc/principals/owner` (fresh stores receive audited startup initialization to `"owner"`).
If no valid owner remains, this hello binds the core-only `owner-unset` recovery marker, with no effective known
principal/coordination grants; hello supplies `owner_unset:true` and a visible `owner_notice`. Raw/recovery remains
usable. TUI/OpenTUI/text UI display bootstrap/reconnect guidance, including safe mode; cache refresh never retags a connection. Rust/Python SDKs send configured
`VQRO_PRINCIPAL` in that typed hello field, never as a per-call assertion. Ordinary CLI/provider clients without
it are `undeclared`; the TUI and OpenTUI explicitly default to owner unless their launcher configures another principal.
Generic Rust/Python SDK connections never attach inherited supervision credentials implicitly (including tool/git-hook
children). A managed helper deliberately opts in using public `client::supervision_hello(hello)` / Python
`supervision_hello(hello)`, which copies a configured extension name/token pair only when neither field is explicit;
core still verifies its lifetime. Extension/provider handshakes remain explicit. Inherited reserved identity without
verified supervision is refused, not silently promoted. Verified supervised extensions resolve to `extension:<name>`. Callers cannot assert `extension:*`, `host:*`,
`system` or `system:*` in `hello.identity`: these are core-derived (ASCII case-insensitive reservation,
including the `undeclared`/`owner-unset` markers; ordinary principal names remain case-sensitive); rejection is `invalid` and emits bounded
`identity.rejected {author,actor,outcome,error}` diagnostics (no claimed identity, token or proof is logged).
A runtime registration without a configured actor
resolves to `host:<host resource id>` from its existing bootstrap claim; the reply supplies `host` and `actor`.
Multi-endpoint runtimes must inject an evidenced endpoint principal into each tool's environment, or use their
host principal: neither core nor SDK guesses from the last message, pane, pid or placement. An opt-in host
provider may export a verifiable host-context token only to tool children it launches; verified like an extension
token, it binds their CLI calls to core-assigned `host:<rid>`, never a caller's `hello.identity` host assertion.
Human-opened shells never inherit that token. Without verified context or another configured identity, ordinary
clients remain `undeclared`. This shared-host route does not claim per-endpoint tool attribution (G11).

Concrete opt-in: a runtime's `provider.register {host_context:true}` returns private `host_context` (opaque token)
only on that registration reply; default is false and backends cannot request it. It is distinct from the runtime
bootstrap/resume token, never persisted or published in snapshots/metadata. `hello {host_context:token}` verifies
that exact provider generation, host resource and supervised-owner lifetime, deriving `host:<rid>` in core; it is
not `hello.identity`, cannot combine another selected identity, and cannot be dropped on a bound tool connection.
Invalid/retired tokens fail explicitly, never downgrade to owner or infer an endpoint. Queued work is fenced at
existing serialized/native dispatch seams; an already-admitted irreversible writer is reported/adopted normally.

Rust/Python provider SDKs opt in with `host_context:true` and expose sensitive `tool_context_env(socket)` for
**tool children only**: `VQRO_HOST_CONTEXT`, explicit `VQRO_SOCKET`, cleared `VQRO_SOCKET_SOURCE` and
`VQRO_PRINCIPAL=undeclared` (discarding inherited human-owner identity). Never export this map to human shells,
services or generic subprocesses, log it or persist it. SDK `host_context_hello` is explicit; generic SDK/UI
connections do not adopt the variable. CLI tool entry uses it only without another selected principal; an explicit
endpoint principal remains the separate evidenced `env` route. Older cores returning no token yield no tool map.
No endpoint `tool_principal: "env"` capability, delegation right or persistence guarantee is created by this route.
When the bridge connection itself uses `host:<rid>`, it and its tools share that principal's undo scope: default
`u`/undo may revert the bridge's own latest write or another tool's write. `actual_author` distinguishes their
connections, not separate endpoint ownership. Select an explicit transaction for recovery when needed; no distinct
tool actor is inferred. Rotation/re-registration invalidates old tool maps (`forbidden`); the producer exports the
fresh map to newly launched tools rather than replaying requests or silently falling back.
A bound connection cannot be retagged by another hello; open a new connection to deliberately change configured identity.

Requests may declare diagnostic `label` (at most 256 UTF-8 bytes, no Unicode Cc controls or Unicode16 Cf
format characters, including bidi/zero-width controls); it never changes identity or rights.
Record fields `author`, `actor`, `principal`, `initiator`, and `label` are core supplied except the diagnostic label:
`author` is the actual boot-scoped connection; `actor` its bound identity; `principal` the effective identity;
`initiator` the original invoker for forwarded/delegated work. Free request `principal`/`actor`/`author` fields are
not identity inputs. Legacy records are readable, not backfilled; an old principal claim without actor metadata
is not known-principal undo history. Unknown calls are accepted by ordinary raw/resource/recovery primitives,
record `undeclared`, receive no implicit owner identity, and cannot select default undo.

Only generic representation is checked in core. `on_behalf_of:"P"` explicitly requests acting as P, admitted
by an unexpired exact `doc/principals/delegations/<id> = {from:"P",to:"<actor>",until_ms?:null|<u64>,note?:"…"}`.
There are no wildcard matches, chains, per-right/target scopes or deny rules. `until_ms` is integer Unix epoch
milliseconds (missing/null means no expiry). Bounds are 1024 rows and 128 KiB encoded table; notes obey the
ordinary 4096-byte note bound. Standing delegation always matches the connection actor, never an already
represented principal. It does not revoke previously accepted native work.

Owner/delegation rows are ordinary attributed configuration. Core initializes/migrates the owner with an audited
system transaction, not an owner-u target. Owner changes require the connection **actor** to be the current owner;
delegation creates, replacements and deletes require that actor to be the owner or each old/new row's `from`,
including explicit reverts. Effective/delegated identities and callback proofs cannot mint, extend or transfer
standing authority. Checks run
at serialized commit prepare against preceding accepted candidate changes (or adopted state outside a group); mixed writes reject atomically. Raw recovery on
other keys is unaffected. `workspace.owner.bootstrap {principal}` is explicit raw recovery only while the owner
row is missing/invalid: the serialized commit guard and CAS allow one initializer, never replacement of a valid
owner. It creates an audited system transaction (logical initiator when known, actual requester in the note),
retains causal metadata and is not an owner-u target. The same caller-assertion reservation applies to bootstrap
and protected owner-row writes: system, system:*, extension:* and host:* are not selectable owners. Default u
also excludes actual core-generated system authors, independent of historical principal names; ordinary
connection work retains normal undo/redo and explicit raw transaction revert remains available. Only a pristine
workspace gets the audited startup default. Existing missing/invalid owner state is preserved as owner-unset,
including at restart; it is never reset to a guessed default. Agents should not call this bootstrap: the first
explicit call wins, so human recovery must supply the intended principal. Supply it explicitly, then open a new
connection; accepted/indeterminate writes are never replayed. Core never reads coordination grants (`doc/agents/grants`); there is no core
`grants.check` or `coordination.invoke` stand-in.

Generic spawn exports its effective principal through `VQRO_PRINCIPAL` when native environment passing is
available, unless the launcher explicitly supplies one. The bundled Pi launcher chooses a fresh opaque principal
for each new agent instead of inheriting the launching TUI's undo scope. These non-secret values survive the
Pi child environment sanitizer; supervisor tokens and other internal configuration do not. Backend service
startup strips supervision identity as well as credentials, so terminals created outside vqro do not inherit an
extension's principal. Generic spawned shells still inherit the spawner's effective principal by design; a
hand-started agent shares that scope unless its launcher explicitly injects another principal.

For a terminal spawned through the core, the validated exact `VQRO_PRINCIPAL` launch assignment is persisted
with its exact resource identity before successful spawn publication/reply. Existing assignments are not
rewritten. Rehydration after core restart restores it unchanged in the existing resource `principal` field
(`resource.list`, snapshots and events). Agent resources do not gain a principal; consumers use agent `host`
then the host TERMINAL's principal. Old records without the optional field, and terminals never stamped by
the core, remain `null` (unknown), never inferred from the environment, native facts or nearby incarnations.
A principal is an assignment observation, not authority: coordination still owns permission decisions. Initial
resource publication and the distinct principal-only launch stamp event retain their existing ordering.

A supervised connection is bound to its exact extension lifetime, not merely `ext:<name>`. Disable, restart,
replacement, removal or child exit immediately fences its RPC mutations, provider publications/routes and command
handlers. Validation repeats at publication, queued commit preparation and irreversible writer admission, and at
adapter dispatch. Reusing the author name never revives an old connection. Stale, unstarted work is rejected with
`stale_generation` (or a closed provider transport), with no mutation. A durable writer already dispatched before
retirement still completes, adopts and reports its real result; retirement never discards a persisted candidate or
pretends that native work already dispatched was recalled. No uncertain effect is replayed.

`core.shutdown` and the Windows named-pipe transport are implemented (D22 is confirmed; native Windows runtime validation remains pending). The accepted reply is locally
written/flushed before stop begins, not a remote-read guarantee. The core stops accepting and rejects new workspace
commits, then gives admitted commits3s to persist, publish and run adoption hooks. At expiry queued/unstarted
commits are cleanly rejected without effects; an already dispatched durable write remains indeterminate, never
rolled back or replayed. Completed replacements stay on disk and are loaded on the next start. A further1s wait
lets mutation handlers flush replies before extensions/providers/peers stop; expiry reports indeterminate delivery,
not a clean write failure or a remote-read acknowledgement. An in-progress filesystem call cannot be safely cancelled.
A portable process-held `.workspace.lock` is acquired before state is read and retained by dispatched writer
snapshots: replacement startup is refused while an old write can still replace state, even after socket cleanup.
Startup owns that lock before binding its control endpoint, then loads workspace/selected undo history and completes
recovery/bootstrap before starting RPC dispatch, adapters or extensions. A bound endpoint or successful native
connection alone is not a readiness acknowledgement. Initialization failure retires its owned endpoint best-effort
before releasing the state fence; no partial Core is published and nothing is replayed.
A starting core waits up to 3 s for the lock (polling): a stopping core's last writer, or a child forked while the
lock was open (it shares the lock until its exec), lets go within that window; a lock still held after it fails.
`ensure_core` auto-start uses the same bounded state-lock wait before spawning a core. If the lock remains held,
it reports the same plain error instead of spawning a failing core and silently polling its socket; nothing is replayed.
On upgrade from an older build without this lock, wait for that older process to exit before replacement startup.
The core then closes extension lifetime pipes (1.5s grace, then kill/reap, inside a2s supervisor bound), stops
provider transport links, closes clients/streams, removes the endpoint, and exits. Backend-owned terminals are
not killed; input is never replayed. Bounded cooperative cleanup waits report
unconfirmed cleanup honestly. Dispatch/restarts are rejected while stopping. `vqro.shutdown` is the same built-in
recovery command, including safe mode. `vqro stop` uses RPC even without a pidfile; only no-answer, timeout or
disconnect uses legacy positive-pid signal fallback, never a protocol refusal. SIGTERM/Ctrl-C use the same cleanup.

## Metadata diagnostics: `logs.emit` (provisional v1)

The core advertises `ability/vqro.logs.emit@1` in hello `provides` and manifest dependency facts.
This is a **lossy flight recorder**, not history, a transcript, a delivery receipt, an audit database or an
ordering/acceptance mechanism. Safe mode does not disable it. `VQRO_EVENT_LOG=0` at core startup disables
recording entirely (there is no content-capture option). Recording failure never changes a transaction/effect result and never
causes input, launches, restarts, acceptance transitions or replay. Missing records mean **unknown**, not “nothing happened.”

`logs.emit` is a JSON-RPC **notification only** (absent/null `id`), with an object containing:

- Required: `kind`, `level` (`debug|info|warn|error`), `source` (`client|extension|bridge`), `source_instance` (producer-lifetime id, exactly 32 lowercase hex digits), `source_seq` (u64, allocated before local offer), `ts_unix_ms` (producer observation time, u64).
- Kind allowlist: `client.action`, `message.send`, `message.admit`, `message.deliver`, `message.report`, `launch.request`, `launch.result`, `agent.idle`, `agent.done`, `agent.epoch`, `slow.step`. These are producer observations, not authoritative core facts. Core-only kinds are not accepted from producers.
- Optional identifier references: `workspace`, `agent`, `resource`, `provider`, `extension`, `agent_epoch`, `effect`, `operation`, `trace`; `delivery` only on `message.*`; `run` only on `message.*` or `agent.*`. Each is a nonempty string of at most256 UTF-8 bytes, hashed with full SHA-256 at core admission (including strings that already look like `h:<digest>`). `operation` is an opaque operation/command identifier, **not arguments**. Never supply secrets as identifiers; secrets are not eligible logging input, not even for hashing. `author`, `actor`, `principal`, `initiator`, `writer`, `writer_category`, `core_epoch`, `event_id`, `txn`, `reverts`, `changes`, `dropped` are not producer inputs.
- Optional `provider_generation`: u64. Optional `stage`, `outcome`, `error_kind`, `provenance`: bounded enum-category strings; unknown strings become `unknown`, never raw text. Source-instance claims confer no authority. Stage categories: `unknown`, `command`, `submit`, `focus_workspace`, `requested`, `admitted`, `inserted`, `delivered`, `reported`, `idle`, `done`, `start`, `stop`, `restart`, `exit`, `connect`, `disconnect`, `queue`, `persist`, `adopt`, `hook`, `receipt`, `snapshot`, `inventory`, `lock_wait`, `lock_hold`, `second_snapshot`, `invoke`, `notify`, `owner`, `preflight`, `write`, `ack`, `reply`, `other`, `spawn`, `registration`, `setup`. Outcomes: `unknown`, `requested`, `recorded`, `dispatched`, `accepted`, `observed`, `indeterminate`, `rejected`, `failed`, `unconfirmed`, `durability_unconfirmed`, `deferred`, `running`, `stopped`, `restarting`, `connected`, `disconnected`, `enabled`, `disabled`, `previous_tail_may_be_incomplete`. Error categories: `unknown`, `invalid`, `conflict`, `not_found`, `unavailable`, `forbidden`, `backend`, `disconnected`, `io`, `durability_unconfirmed`, `timeout`, `overloaded`, `unsupported`, `stale_generation`, `too_large`, `startup`, `crash_budget`, `shutdown`. Provenance: `unknown|asserted|adapter|native`; it qualifies an asserted link and is never inferred from timing.
- Optional `parent`: a qualified object `{kind,id,provenance,epoch?,endpoint?,boot?}` with `kind` category `entity|request|effect|unknown`; entity/request require epoch and endpoint, effect requires boot. All reference strings are separately hashed. No arbitrary cause extras are accepted or copied. Unknown parent kind/provenance becomes `unknown`.
- Only `slow.step` accepts `duration_ms` and `suppressed` (u64), and `durations` (at most16 stage→u32 milliseconds): `queue`, `persist`, `temp_sync`, `rename`, `dir_sync`, `adopt`, `hook`, `receipt`, `snapshot`, `inventory`, `invoke`, `notify`, `owner`, `preflight`, `write`, `ack`.

No `message`, `text`, `content`, `prompt`, `response`, report body, terminal bytes, tool arguments/output, `args`, `argv`, `env`, transaction note/keys/values/changes, settings, paths, labels/titles, credentials/tokens/proofs, raw errors, raw JSON-RPC or arbitrary nested `data` is accepted. Unknown fields, invalid types, unknown kinds, over-cap events and excess-rate events are discarded/counted without closing the diagnostic connection. Requests with `id` do not dispatch `logs.emit` and return method-not-found. There is no persistence or domain-acceptance acknowledgement.

Stored UTF-8 JSONL objects (`events.jsonl`, then `.1`–`.3`) have required `v:1`, `kind`, `level`, `ts_unix_ms`,
`received_unix_ms` (core observation time), `core_epoch`, `source`, `source_instance`, `source_seq`, `event_id` (`<core_epoch>:<recorder sequence>`),
`writer` (unique connection author digest), and `writer_category:core|extension|client`. Core stamps writer and bound actor independently of producer assertions. Source sequences and recorder sequences are diagnostic counters, **not transaction order**; sequence gaps can expose losses. Core projections additionally allow numeric `txn`, `reverts`, `changes` (count only), `generation` (supervised extension lifetime; distinct from `provider_generation`), optional `author`/`actor`/`principal`/`initiator` digests and the same qualified parent. Adopted-but-unconfirmed transactions stay `durability_unconfirmed`; an `observed` transaction means adoption, not an extra durability promise. Effects retain the layer below's native outcome, including `indeterminate`; no raw result/error bodies are retained. Core lifecycle, extension start/exit/restart, provider connect/disconnect and actual adopted agent-epoch changes are observations, not process-health inference. Provider disconnect never means an agent/backend exited. A crash can omit a final stop event.

Bounds: a maximum **2,048 encoded bytes including LF** per stored event (reject, never truncate); one fixed128-record core queue plus one in flight (only sanitized fixed records, no payload `Value` retention), with eight positions reserved for **core-originated** lifecycle/loss records. Admission uses try-lock/drop, never disk/network I/O, waits or formatting under core/store locks. Aggregate admission has a128-record burst/refill100/s and256KiB burst/refill200KiB/s; each connection has20/s (burst20). Counters saturate; coalesced `recorder.loss {dropped,suppressed}` records share the same queue/rate budget. A failed writer disables writes and exposes disabled/loss state locally; no stderr-recursion or retry spool. Shutdown never drains or joins the recorder.

One core worker owns rotation, guarded by a private stable root lock independently of workspace embedding. Four generations at most16MiB each (**64MiB total**), no oversize-record exception. Startup and at most once per minute (including idle) prune generations whose oldest receive time is older than seven days; size dominates, so actual retention can be far shorter. Expiring an old active/generation can discard newer events early. Clock rollback is not a forensic retention guarantee. Crash tails may be incomplete. No per-event fsync. All lock/open/trim/append/rename/prune operations are relative to one retained, verified user-owned directory handle; replacement of its pathname cannot redirect them. Unsafe ownership, namespace-write permissions, linked/nonregular/reparse entries are refused before mutation. New Unix files grant no permissions beyond0600; a restrictive umask may remove owner bits; existing owned singly linked files may only have permissions removed, never added. New Windows files use the TokenUser owner and protected user-only DACL; existing owner/DACL safety is verified, never replaced or broadened (native Windows/macOS rotation qualification remains separate from Linux tests). These pseudonymous files remain sensitive owner-only data: predictable identifiers are guessable and equality is visible. No name dictionary, transcript import, automatic bundle/export or live-session recovery is created.

Rust SDK: `client::LogEmitter::new(endpoint, hello, event_log::Source::Bridge)` (also `event_log::client::Emitter`), then `try_emit(metadata_value)`; Python: `vqro_ext.LogEmitter(endpoint, hello=..., source="extension")` (also `vqro_logs.Emitter`), then `try_emit(metadata_dict)`. Construct before operations. Both use a separate detached worker, four queued records plus one in flight, and a dedicated connection, never the command peer/write lock. Python/Rust supervision remains explicit: pass `supervision_hello(...)` only for a managed lifetime. Producer observation time/lifetime/sequence are assigned before queue offer; return true means **local offer only**. Unknown cores skip diagnostics after a positive ability check fails. Failed sends and their backlog are discarded, never replayed; at most one connection attempt on a new event with one-second backoff, no timer reconnect. SDK-local `dropped` counters and source-sequence gaps expose local loss. Disconnected/offline events are expendable. The SDK wire handoff retains only bounded validated metadata references/categories, never content or credentials; the core independently validates and hashes references **before its recorder queue**.

### Slow resource identity and launch observations

`serve.log` can report `slow_identity` after a resource-identity write in a request/provider-event
scope lasting at least one second. Fields are `total_ms`, `persist_ms` (the identity writer, not encoding),
`temp_sync_ms`, `rename_ms`, `dir_sync_ms`, `core_lock_ms` and `core_wait_ms` (cumulative observed core
mutex holds/admission waits), `writes`, `suppressed`, submission `ts_unix_ms`, `conn` and `req`.
Numeric request ids remain numeric; string ids use the same bounded hash as `slow_commit`. Native adapter
notifications without an RPC request report an unknown locator. Startup/direct internal calls outside an
observed scope do not gain fabricated request attribution. These are elapsed times, including descheduling,
not CPU time or proof of device contention. Identity and runtime-token replacements use one ordered,
cancellation-independent bookkeeping writer: candidate capture and admission happen under the core mutex;
encoding, atomic replacement and file/directory flushes happen off it. Queued candidates coalesce in order,
without discarding retirement or allocation high-water evidence. New resource ids are not published or replied
until replacement; a clean failure exposes no candidate id, while a post-rename failure adopts the candidate
and reports `durability_unconfirmed`. Replies wait for that writer, never while holding the core mutex.
Registered providers become connected/admissible only after identity adoption; retirement during that write
cannot be undone by its late completion. Effects selecting a known pending registration wait for adoption
**off the core lock**, pinned to that provider source/generation; the wait consumes the existing effect deadline
rather than starting another full budget. No native work is dispatched before adoption. Registration failure,
retirement or expiry refuses cleanly (`unavailable` or `timeout`, `outcome: rejected`); a new explicit request
after readiness is not a replay of native work, but core never retries automatically. A provider that is genuinely
absent/disconnected is not a pending-registration wait policy. Native waiters also consume prior accepted metadata
before first dispatch, so a disconnect queued during the write wins. Wire EOF is rechecked before publication.
A wire registration is not execution-active until its success reply is locally written/flushed on that SAME
connection. A one-shot fence holds both routing admission and the wire command pump; no native command/query
is sent to establish it. Reply enqueue/flush failure, EOF or an error/depth rewrite cancels activation and
performs no native work. This local transport receipt does not claim remote application consumption, but the
ordered byte stream puts the registration reply before later effect records. No core lock spans the flush;
the existing bounded reply-flush and effect deadlines are unchanged.
Native effect fact/retirement bookkeeping first acknowledges prior
accepted native observations (including startup inventory), off the core lock. This uses one native FIFO
consumption acknowledgement plus at most128 queued acknowledgements, not another native command, query or replay.
Closed/overloaded consumption after native work is `indeterminate`, retaining the known `backend_outcome`;
the existing effect deadline covers the wait. Wire providers retain their existing protocol ordering.
Hello no longer waits for background identity writes: provider/adapter and command events can therefore
interleave differently at startup. Different event kinds have no promised relative order; consumers match
the relevant kind and entity rather than assuming their event is the next global record.
Provider source/generation and availability are revalidated before available facts are published; a retired
caller cannot undo a replacement that already happened. The dispatched writer retains the process state-lock
handle until its filesystem work ends, including beyond a shutdown deadline. No input or native effect is replayed.
The bookkeeping queue admits at most128 requests and32MiB of retained request payload, including in-flight work;
pending resource facts remain charged against normal resource admission. A refused bookkeeping admission after
native work is `indeterminate`, not a claim the native effect was rejected. A native source whose refused
facts were not retained becomes unavailable rather than silently keeping stale available rows. Refused initial
registration also ends that matching source's private pending state and wakes waiters; only a genuinely new
registration can recover, never hidden replay of the refused record. Candidate
allocation, writing and adoption use one owned writer thread and immutable shared snapshots, avoiding
full-map allocator retention across runtime workers without changing resource limits. Runtime credential rotation still
persists current+previous credentials before a successful registration reply; retirement persists credential
revocation on the same lane after identity replacement. Identity tombstones reject removed hosts even when
credential persistence fails; such failures are reported, not silently promoted to durable success.

Only fixed timing counters are updated on the identity-write/core-lock path. The enclosing request/event
scope offers its record **after** writer receipts and core guards have ended. Off-thread persistence and
prepare/adopt lock counters return with the receipt; coalesced requests can share the same batch-write timing. Formatting and stderr I/O
use the existing detached slow-commit sink (one queued record plus one in flight, at most one output/second,
400-byte line cap). Offers never wait; loss is counted in the next successful identity offer. No scope joins
or drains that worker, and cancellation can lose the observation. Lock timing covers the observed spawn,
effect-result, cached-forget, provider registration/sync/notification and native-adapter event sections; it
is not a general profiler of every core mutex acquisition.

Bundled launchers publish lossy `slow.step` events for `spawn`, event-driven `registration`, and `setup`
when a phase lasts at least one second (`operation: agent.launch`). They also observe slow individual SDK
RPCs in those phases (`operation: agent.launch.rpc`), after the reply-table lock is released, without an
extra command-peer request. Both use the existing bounded `logs.emit` worker; no logging transport work,
proof inheritance, retry or launch/setup effect is added. Stage duration is observation only, never readiness.
An aggregate phase's qualified `parent` is its command's diagnostic request; an individual RPC's parent is
its actual core connection/request. Parent ids are `<connection>:<bounded request label>`, endpoint `core`,
qualified by the core epoch and hashed normally at recorder admission. Thus a numeric `slow_identity` or
`slow_commit` locator `conn=31 req=73` in that core can be joined with `vqro logs --id 31:73`; timestamps and
stage duration bracket the stall. Nested commands in other connections remain separate observations, not
an inferred complete call graph. Missing records mean unknown.

Partial launch setup also exposes optional `setup_diagnostic: {step, category}` in the launch result and
archived progress/Details data, without changing the existing user-visible notice. Steps are the closed set
`route|show|restart_metadata|launch_notice_setup|record_confirm|notify|unknown`; categories are
`cancelled|record_unconfirmed|conflict_rejected|rpc_unavailable|timeout|unknown`. A step identifies the setup
substep or its checkpoint boundary, not proof an RPC was sent. `record_unconfirmed` means an aggregate or
declared setup confirmation is false without a more precise observed error. A caught restart-metadata CAS
conflict remains `restart_metadata/conflict_rejected` instead of becoming the shared guard's synthetic
`unavailable`; contradictory/uncertain conflict outcomes project to `unknown`. These fields report evidence,
never authorize retry, CAS promotion, receipt reconstruction or native effect replay.

Each failed setup attempt makes one unthresholded best-effort `launch.result` offer through the same bounded
emitter, including failures below one second. It uses existing enums only: `stage:setup`, `outcome:unconfirmed`,
and standard `error_kind` (`conflict`, `unavailable`, `timeout`, or `unknown`), with the observed host and the
command's qualified request parent when available. Cancelled/unconfirmed records project to `unavailable`;
this log category alone is not evidence a particular RPC failed. The exact pair stays in result/Details;
a future need for it directly in logs requires an additive enum-vocabulary decision. No arbitrary exception
prose, paths, references, argv or payloads enter this diagnostic. Logging absence, loss or failure never
changes the launch outcome; later Finish/status reads do not repeat the offer or any setup effect.

## Workspace (vqro-owned state, D15)

| Method | Params | Result |
|---|---|---|
| `workspace.snapshot` | | `epoch`, `seq`, `entries` (key → `{version, value}`), `resources`, `commands`, `extensions`, `providers`, `adapters` (compatibility alias), `safe_mode` |
| `workspace.get` | `key` | the single entry `{version, value}`, or `null` if absent |
| `workspace.owner.bootstrap` | `principal` (explicit new owner), `cause?`, `correlation?` | standard transaction receipt; refused `conflict` if a valid owner exists at serialized prepare |
| `workspace.apply` | `ops: [{op: "set", key, value, expect?} \| {op: "delete", key, expect?}]`, `preconditions?: [{key, expect}]`, `note?`, `durability?: "durable" \| "deferred"`, `invocation?` (proof), `on_behalf_of?` (target principal) | `txn`, `undoable`, `changes`, `durability` |
| `workspace.history` | `limit?` | `txns` (newest first) |
| `workspace.revert` | `txn`, `invocation?` (proof), `on_behalf_of?` (target principal) | reverting `txn`, `undoable`, `changes` |

`workspace.get` reads only the exact requested entry, not an aggregate snapshot or live content. It is available
to clients, extensions and provider connections under the same normal entry/reply limits. A legacy oversized
entry can still return `too_large`; callers must not assume any single entry fits their connection's record cap.

Transactions are validated against the resulting state and applied all-or-nothing. `expect` is compare-and-set
(0 = must not exist). Key namespaces and value shapes: `src/store.rs` header. Layouts may only reference
existing views; `workspace/active` must name an existing layout.

**Several layouts; layout settings.** A workspace may hold any number of `layout/<name>` trees. Each
client window shows one of them: its own choice, client state like zoom, not workspace state. A window
starts on an existing `workspace/active`, the shared default (the layout anyone last switched to), or
existing `main` when that default is missing/dangling; without either it shows recovery with no layout.
It then moves only when it switches itself: a command reply's `{"client": {"layout"}}`, `client.layout`,
its own `vqro.layout.reset`, or its layout being deleted (it falls back to the existing default, then
existing `main`). An existing pinned layout always wins over another window's changed default.
`client.layout` without a name deliberately returns to that default/main fallback, not the pinned layout.
This resolution never creates a layout or terminal. Switching extensions also
write `workspace/active`, so new windows open there and older clients (which show the default) follow;
another window's switch, or a script writing the default, never moves an open window. Every invocation a
client sends carries `args.context.layout` (and `layout_version`) for the window it came from, also from the
palette and status bar. Composer submissions may also carry optional `args.context.send_id`, an opaque,
client-generated per-submit diagnostic correlation string (currently a random `d:` plus 32 lowercase hex
digits). It is diagnostic-only: it confers no authority, delivery identity, deduplication or replay guarantee.
Extensions that do not know it ignore it. Agents hashes bounded values into the existing optional effect
`correlation` metadata (`vqro-send:<SHA256 hex>`), independently of its freshly allocated semantic delivery id;
missing/unusable values get a fresh diagnostic id. Reusing a diagnostic id never reuses a delivery id.
Extensions act on that layout: the Python helper's `context_layout(args)` and
`layout_folder(args)` read it, and nested `command.invoke`s inherit it. Strict bundled notice commands normalize
this validated UI envelope through the SDK's `command_payload` at the public Coordination boundary before
semantic exact-key checks. This covers `notice.launch/list/arm/settled` and `notice.restart.*`; it does not relax
semantic allowlists or change core-stamped owner/launcher authority. Accounts continuation confirmation uses
the same opt-in before validating its claim reference. UI `context` never supplies an actor, principal or grant.
A layout's optional settings live beside it, in `doc/layout/<name>` = `{cwd?, title?}`: `cwd`
is the folder new things start in (bundled `tabs.open`, `panes.split` and `pi.new` use it when not
given one; the Python helper's `layout_folder(args)` reads the invoking context's layout, else the
active one), `title` a display name. They are separate from the tree so that writers which replace a
layout's root node (wrapping it in a split, `vqro.layout.reset`) can't drop them; whoever deletes a layout
deletes its settings in the same transaction. The core does not interpret them. The bundled
`workspaces` extension gives each workspace folder its own layout `ws-<id>` (id from the folder's real
path) and `main` holds the rest. The bundled `tabs.move_to_workspace` command moves a complete tab or
whole tab group between existing layouts in one durable multi-key CAS transaction, with one-step Undo,
without execution effects or changing workspace membership. An emptied source group keeps a recovery tab;
see the [checked move recipe](../recipes/move-tab-workspace.md) for arguments, selection and retry policy.
Bundled launch/show extensions share an optional extension-owned `placement` choice (tab in an arbitrary
nested group, split right/below, replace a view reference, or panel popup), fenced to the selected layout
version before spawn. This is not a core spawn parameter. Choice popups preserve it; a post-spawn placement
failure reports the existing resource without respawning. Restore keeps the original view's positions.
Current clients refuse terminal popups before launch; see the [placement recipe](../recipes/launch-placement.md).

`vqro.layout.reset` rebuilds `main` with every live terminal and makes
it the default, and the client that ran it shows it (other windows keep theirs).

`workspace.apply` defaults to `durability: "durable"`; unknown values (including explicit null) are `invalid`,
never silently substituted. The apply receipt reports the requested `durability`, not a promise about a future
flush. `"deferred"` is a generic opt-in for expendable view state (where the user is looking), not a different
transaction model: validation, all-or-nothing application, attribution, versions, history, undo and ordered
entries publication are unchanged. Both lanes run the same alias normalization, no-write preconditions and
resulting-index validation before adoption. Writes to `doc/vqro/extension-names` or any `extension/*` declaration
are always durable: requesting `"deferred"` for these writes (including mixed transactions) is `invalid`, never
silently upgraded to durable. A valid deferred transaction is adopted and published without waiting for storage.
Bundled callers opt in only for active workspace/tab selection, never creation, removal, resizing or mixed
structural/content writes. Focus and panel selection that are client-local remain client-local.

Deferred state starts flushing immediately in the background, using the same **fully durable replacement**
below; there is no delay timer. While one snapshot is in flight, only the newest pending snapshot is retained.
A durable workspace commit includes every earlier adopted deferred change. All workspace replacements share
one writer gate and a transaction-sequence watermark: an older background snapshot cannot overwrite a newer
durable replacement. No non-fsynced file ever replaces durable workspace state. A kill/crash reloads the last
complete durable snapshot; only deferred changes not in a completed write may be lost. A background failure
does not roll back the acknowledged transaction or retry it: it emits a warning through `notify` (and
`persistence.error` with `scope: "workspace"`); a later mutation or shutdown can attempt to save current state.
Shutdown drains admitted transactions and flushes the latest adopted deferred state within the existing commit
deadline; a failure/deadline is reported as unconfirmed, not as a successful flush. An active late writer retains
the state-lock fence until it finishes. Revert stays durable, including undo of a deferred transaction.

### Stack layout and occurrence contracts

Build contract revision 1: [short freeze sheet](stack-contract.md), executable language-neutral cases
`tests/fixtures/client/stack.json`. This optional enhancement must be challenged by two implementations before
being called stable. No client is implicitly credited with implementing it by this specification.

**Compatible ordered container (`layout_stack@1`).** A Stack is a semantic layout variant encoded as
`{presentation:"stack", id, title, tabs:[{id,title,node,expanded?,size?,min_rows?}], active?, profiles?, resize?}`.
There is exactly one authoritative ordered child list, `tabs`; no parallel roster/fallback tree. Every child
`node` is an ordinary view/split/tabs/Stack subtree. Clients without `layout_stack@1`, or encountering an unknown
`presentation`, render this SAME list as ordinary tabs, with `active` selecting the fallback child. A modern
Stack's `active` neither limits expansion nor determines local focus. Conversion changes metadata, not view or
resource identity. An unsupported child uses its own ordinary fallback; it cannot blank siblings.

The store validates recognized Stack metadata BEFORE accepting any node discriminant: `id` is a nonempty
UTF-8 string of at most 128 bytes, workspace-unique among Stacks; child IDs have the same bound and are unique
within their container. Titles are strings of at most 4096 bytes. `expanded` is boolean (default true);
`size` is an integer weight 1–10000 (default 1) or EXACT `{cells:N}`, N integer 1–65535; `min_rows` is integer
1–65535 (default 1). `active`, when present, is an integer index into the nonempty list (default 0).
`presentation:"stack"` cannot coexist with `view`/`split` discriminants or a `children` list. Ordinary tab metadata and unknown
presentation values retain existing compatibility. Unknown metadata is preserved by supported editors.
`profiles`, if present, is an object of at most 32 nonempty profile identifiers (1–128 bytes) to nonempty
`doc/…` workspace keys (at most 512 bytes). `resize` has the same exact command declaration as splits.
Children use normal depth ≤32 and workspace/entry byte limits. Reference and resource-retention traversal
includes ALL children, including collapsed, archived and inactive descendants; hiding never undeclares.

The bundled collections extension chooses collapsed defaults for new Stack entries. Its one-time saved-layout
migration records `doc/collections/default-collapsed-migration: {version:1}` together with
`doc/collections/default-collapsed-plan: {version:1,status:"pending",layouts:{"layout/…":originalVersion}}`.
Only those original entry versions may be converted, each in its own single-layout transaction. A replacement
extension can finish untouched planned layouts; conversion, Undo, re-expansion, deletion/recreation or any other
edit advances the version and never restores eligibility. Changed layouts are skipped with extension diagnostics,
not a user notice. The plan closes with `status:"done"` once assessed. Later layouts are outside the plan; a legacy
marker without a plan is not backfilled or repaired. In particular, an old marker-only process interrupted
while upgrading to this code cannot be recovered automatically. Installing this fix first on already-migrated
state protects later plan-aware replacements; it does not remove that old-code bootstrap window. The initial
marker/plan transaction is ordinary history: explicitly undoing that transaction can rearm migration, as undoing
the old marker could. Layout-conversion Undo does not. This is extension policy over ordinary transactions/CAS,
not a new client, Core or outside-Undo mechanism.

**Round-5 allocation.** Sizes/minima count BODY rows only, excluding chrome. One plain child title row;
expanded children add their body, ONE bottom corner-handle row immediately after its last content row, then
one gap row if another child follows. Collapsed children occupy only the title, with no rule/footer/gap.
There are no inner vertical frames or title rules and no extra blank row above the handle. In the Rust
client, an outermost Stack occupying a pane has the SAME ordinary pane frame and focus palette treatment;
its title replaces the separate heading in the top border. The top border remains the Stack-header menu
hit region (including Agent view and other contributed actions); there is no extra heading row or opaque
background fill. Subtract one column per side and the top/bottom frame rows BEFORE allocation. Nested
Stacks keep a one-row plain pinned heading, without a second frame. In either case, the first child title
immediately follows the top border/heading, with no blank separator. Geometry, input and resize hits share
this inset list rectangle; adaptive density uses the assigned inner body size, not the outer pane size.
The frame never reduces saved `{cells:N}` body requests or `min_rows`: fixed bodies keep their declared
rows and overflow outer-scrolls instead. Weighted bodies share the remaining inner rows; an allocation
that was 18 rows can become 17 and compact under the unchanged below-18 rule, without rewriting its weight.
Allocation fixture `rows` is the list viewport after chrome; legacy optional `viewport_rows` describes the
unframed one-row-heading form (`rows = max(0, viewport_rows - 1)`). Let H be remaining list rows. Reserve
one title per child, one handle per expanded child and the above gaps. Fixed expanded bodies receive
`max(cells,min_rows)`. Weighted expanded bodies start at `min_rows` and share positive remaining rows by
weight, cumulative-floor rounding in child order: share i is `floor(R*cumulative_weight_i/W)` minus the previous
floor. Collapsed entries receive no body and take no weight. Without weighted children, spare rows stay blank.
If chrome + fixed requests + flexible minima exceed H, retain that virtual extent and OUTER-scroll; never
squash terminals/composers, change saved heights or auto-collapse. Geometry never depends on transcript height.

All offsets/sums use checked integers bounded by 2^53−1 for cross-language exactness, not 16-bit terminal
rectangles. Reject impossible arithmetic; never allocate a virtual framebuffer of that height. The list
viewport is a half-open intersection with this logical extent. Clamp scroll to `0..max(0,extent-H)`. Reserve
one shared outer rail column only when extent > H (saturating usable width at zero). Anchor outer scroll by
stable child ID + logical offset; appends/live updates preserve anchor and focus. Removing/collapsing the
anchor resolves to its surviving title/nearest sibling, not the newest streaming child. Nested containers
allocate within their assigned logical rectangles. Cache extents; traverse/paint only the visible range.
A child update invalidates only its actual occurrences' presentation, never sibling reflow or Stack allocation.
Bound caches by bytes AND count; evict disposable paint state independently of drafts and uncertain effects.
Hidden children/spinners schedule no paint wakes; consume required ordered terminal streams without dropping bytes.
The live per-value/aggregate limits still apply: a Stack of references does not save publication bytes.

The renderer gives an ordinary child its shared title slot and assigned logical body rectangle, with no duplicate
leaf frame/header. The Stack entry's `title` wins over the ordinary view title. A panel's EXISTING
`title_right` string supplies concise status text and `title_right_style` its semantic style; lifecycle meaning
remains in the publisher, never parsed from prose by the client. Draw one fixed dot glyph coloured with that
style, followed by the status text in plain dim styling; name/title remains plain. Absent/malformed status or
unknown style means a dim dot (or no dot), never a guessed lifecycle. Usual publisher roles: running accent,
idle/available/settled ok, needs answer warn, unavailable/error error, ended dim. A terminal instead uses the
already-declared generic resource observation: explicit `available:false` or `stale:true` → unavailable/error;
`available:true,state:"live"` → running/accent; `state:"finished"` → exited/dim. Unknown/absent facts → dim dot
and no invented state text. Ordinary panels without status use dim; subtree titles have no aggregate runtime
state. Text retains meaning independently of colour. `title_status` fixture cases define source/precedence.
The whole visible corner row is the height-resize hit region; idle corners dim, hover corners accent with dim
“drag to resize”; no permanent hint/rule. A drag previews locally, Escape cancels, release commits ONE CAS
transaction for the selected body; neighbors retain their requests. Delegate with `resize.command` if declared,
using `args.{size,entry_id}` and `context.{layout,layout_version,path}` for the Stack; refusal/unknown outcome
never falls back to a second write. Explicit committed body/window size changes may cause the normal deduplicated
provider-owned terminal viewport resize (PTY/ConPTY); outer scrolling, Reveal and drag preview cause ZERO terminal
viewport resize. Collapse never
sends zero size, spawns, stops or discards arbitrary terminal bytes. Existing provider resize-owner/gap rules apply.
Terminal input is paused while the current resize assignment is pending: qualification requires its
`stream.resize` result `outcome:"dispatched"` AND an actual current client paint of that terminal at the new size.
This reports dispatch plus client presentation, NOT a native-size acknowledgement or a guarantee that the remote
program has processed the new size. A later `stream.error` refusal revokes qualification; refused/unknown resize
outcomes stay paused with a plain status, never a blind retry or synthetic shrink. Queued paste chunks, keys and
retries recheck the same bound occurrence and current presentation before each dispatch. Visibility invalidation
fences their old admission permanently, even if that occurrence is subsequently revealed again.

Body wheel/selection/mouse belong to the ordinary view, never silently bubble into Stack scrolling. Title,
handle/rail or explicit modifier/commands navigate the outer list. All hit regions clip to visible intersections;
translate into logical child coordinates. Visibility is rechecked for EVERY program-forwarded event, including
captured motion/release. During active program mouse capture, prevent client-controlled transitions that would
hide its target (outer scroll, handle drag, collapse) until capture ends; recovery remains available. If an
unavoidable transition such as window resize makes context unsafe, stop forwarding, end capture LOCALLY and
show a plain notice. Do not synthesize a program release, retain an event for later, or replay after Reveal.
Existing capture rules apply only while this visibility guard passes. See `input_sequences` fixtures.
Clients expose `client.stack {action: next|prev|reveal|choose|expand|collapse|expand_all|collapse_all|enter|scroll, stack_id?, entry_id?, by?}`;
`by` is signed list rows for scroll. Explicit IDs resolve only in the invoking layout; without IDs use the nearest
Stack occurrence in context. Unknown actions are ignored; missing/ambiguous targets are reported, never guessed.
`expand_all` / `collapse_all` fold every immediate child of the targeted Stack in THIS window, including
offscreen children, independently of any child-specific `entry_id`/context. A Stack menu's `stack_id` context
is an exact target just as an explicit argument is. These actions only change existing window-local expansion
overrides: no workspace transaction, history/Undo entry, other-window change or saved-default edit. The opposite
folding action reverses the fold. Existing mouse-capture and current-paint/input fences apply. Collapse returns
hidden body/nested-title focus to the containing child title and retains drafts; expansion never focuses a composer.
Reveal expands/scrolls the SAME occurrence, does not open another view, send input or steal another window's focus.
Title focus is separate from body focus; toggling expansion does not focus a composer. Collapsing body focus
returns to its title. Recovery badge/prefix/Undo/reset/safe mode remain independent of Stack chrome/extensions.

**State and transactional edits.** IDs, order, titles, nodes, requested sizes/minima, saved expansion defaults,
fallback active and profile bindings are shared workspace structure, changed only by versioned transactions.
Undo restores exact structure/metadata/references in one transaction; durable reopen restores the same tree.
Neither Undo nor restore stops, respawns, resumes, resends, or reconstructs execution from display names.
Current expansion overrides, title/body focus, zoom, scroll/filter/selection and drafts are window-local.
Remember-arrangement explicitly writes saved defaults; it does not overwrite surviving local overrides in
other windows. Deleted IDs retire overrides; restored IDs start from restored defaults. Collapse/offscreen is
hide, not deletion: declared composers/drafts/pending outcomes survive. Removal/rebinding has the existing
local draft-loss confirmation and identity fences, never draft transfer to a new session or automatic replay.

The ONE public leaf selector is `occurrence:{entries:[{stack_id,stack_entry_id},...],view:"view-id"}`,
outermost Stack first, plus normal layout context. Entry IDs stay container-local; qualification distinguishes
A/item from B/item. `entries:[]` selects a view outside Stacks. Arrays have at most 32 entries; IDs use the
Stack identifier bounds. An explicit selector must match its accompanying `view`, if supplied. Match the
COMPLETE entry chain + view, never a positional/visible ordinal or resource ID. Reorder and temporary zoom do
not change this selector. If even the complete selector matches several leaves (e.g. two references to the
same view inside one entry subtree), refuse plainly or use an explicit occurrence picker; NEVER pick first.
View-only navigation is shorthand only when exactly one occurrence matches; ambiguity refuses/picks likewise.
No match for an explicit selector is a conflict, not permission to open a new occurrence.

Generic requests `client.focus {view?,occurrence?}`, `client.stack {action:"reveal",occurrence}` and
`client.zoom {occurrence?,enabled?}` accept this selector. Ordinary focus remains visible-only; explicit Reveal
can expose this SAME occurrence. Command replies carry `client.focus:{view,occurrence}`,
`client.reveal:{occurrence}` or `client.zoom:{occurrence,enabled:boolean}`. Apply Reveal before Focus when combined;
Reveal uses the same semantics as `client.stack {action:"reveal",occurrence}`. `tabs.show` and structural placement
explicitly return Reveal + Focus for their exact selected occurrence; they never open a duplicate to work around
collapse. Producers preserve a known selector, including `tabs.show` and placement replies. `tabs.show` accepts `args.occurrence` or a matching `args.context.occurrence`; it refuses an
ambiguous view-only request before writing. Unknown reply fields degrade normally on legacy clients; exact
occurrence navigation/draft isolation requires the enhancement, not just legacy tabs-shaped rendering.

Local draft/scroll identity additionally includes the layout and composer ID; repeated leaves inside one entry
need their ordinary leaf identity/path until explicitly disambiguated. Restructuring that leaf path needs
confirmed identity transfer or draft-loss warning. Temporary “Zoom this occurrence”/input-choice surfaces keep
the same selector, draft, selected native choice and fences; closing returns to its child/anchor. A separately
requested new occurrence starts independent state. Local state is not promised across restart/arbitrary moves.
Contexts carry `stack_path`, `stack_id`, `stack_entry_id`, `occurrence` (the above object), plus normal
layout/version/path/view. `tab_path`/`tab_index` name the nearest actual tab group, skipping Stack ancestors.
Generic walks still descend through its one list; default tab-launch/picker discovery must not select a Stack
as a tab group. Ambiguous legacy `tabs.close` or pane stop/close contexts crossing a Stack refuse BEFORE
spawn/stop; current extensions offer explicitly named Stack removal/stop instead. With explicit occurrence
context, pane rearrangement/edge resizing stays within that entry's ordinary subtree, never moves/resizes the
whole enclosing Stack from a child label; whole-entry moves use a labelled Stack action. Old clients are supported
renderers, NOT arbitrary lossless old layout writers. Unsupported core/extension downgrades require backup.
Resolve source and destination in the ORIGINAL tree before move/removal shifts positional paths; refuse
self/descendant moves and stale versions, never stamp stale paths with new versions. Multi-layout moves use
one multi-key CAS and one Undo. Execution/launch/kill/input are never hidden in a layout transaction.

**Generic size-adaptive panels (`adaptive_panel@1`).** Every leaf renderer receives its own local inner
(columns,rows), in any layout/popup. Optional panel `adaptive` has integer `below_rows`, `below_cols`,
`tail_rows` (each 1–65535) and `tail_group` (1–128 byte identifier). Omitted thresholds do not trigger compact;
compact is rows < below_rows OR columns < below_cols. `tail_rows`/`tail_group` occur together and bound the
compact rendered-line budget of rows with that `group`, at the current width, not their entity count. Preserve
tail-follow/manual-scroll; the ordinary view's own scrolling accesses the remaining bounded declared content.
Warnings/questions, controls and truthful older/unavailable-output disclosures outrank desired tail density.
If safe input cannot fit, show an actionable enlarge/zoom fallback with retained draft, not an editable unsafe box.
Clients do not infer safety/omission from text or agent kind. No dimension publication, workspace viewport
transactions, per-occurrence transcript copies or last-window-wins shared republishing.

Rows may supply `compact:"omit"` or `compact:{text,description?,fold?}`. Summary keys are display-only,
`text`/`description` strings ≤8192 bytes, `fold` integer 1–65535 (the existing fold-line hint); no command/args/ID/target/control override. Summary
keeps the original row ID, descendants and action identity; fold is only an initial presentation hint, not a
forced local expansion reset. Omission removes that row's visible subtree, not its declaration. Omit is invalid
on `essential:true`, warning/error rows, interactive controls/actions/composers or ancestors containing them;
summary remains display-only and may not replace necessary warning/target/input context. Extensions MUST mark
necessary safety/disclosure context `essential:true`. Re-run filtering, selection and reveal against effective
rows while reconciling composers against the FULL declared model, so hiding is never composer deletion.
Unsupported clients ignore these hints and retain the single conservative readable ordinary row projection.
Do not require optional adaptation on the outer view just to get it; ordinary fallback remains usable.

**Occurrence-local profiles (`presentation_profile@1`).** A panel may declare
`presentation:{profile,axes:{axis:[value,...]},defaults:{axis:value},settings?:"doc/…"}`: profile/axis/value
identifiers 1–128 bytes, at most 32 axes, 1–32 unique values each; defaults name a declared value for EVERY axis.
A Stack's `profiles` binds a profile identifier to one extension-owned settings document `{values:{axis:value}}`.
Resolve nearest explicit Stack binding, then ancestor, then the panel's standalone `settings`, then declared
defaults. A selected missing/malformed record uses defaults; never fall through to a different occurrence or
silently make a per-child copy. Unknown axes/values are ignored, known valid values overlay defaults. Current
and future descendants inherit; nested Stack without a binding inherits. Settings change only affected
occurrences' presentation, never layout requests, execution, authority, native input choice or draft identity.
Extensions own profile documents/menus and Undo; core has no agent/Helpers preference or worker registry.
Repeated-view commands without occurrence context require an occurrence picker, never the first view match.

Rows may declare `presentation:{when:{axis:[value,...]},otherwise?:"omit"|summary}`; conditions are AND across
axes, OR among each axis's values. On match use the original display; on mismatch use otherwise (default keep).
Unknown axes/values/hints degrade to keep. Apply profile selection FIRST, then compact override to remaining
rows; summary fields overlay display only. Same omission/safety restrictions as compact. All views, profiles,
widths and windows use ONE bounded publication with stable source rows/composer IDs. Authorized bounded tool/
thinking material needed by Show and Hide MUST coexist once in that source; Show cannot restore globally
discarded material, bypass authorization or promise unlimited retained export. Out-of-window material is
explicitly unavailable/paged with gap disclosure. Aggregate live cap stays hard: narrow/page the common source
window with truthful disclosure, never duplicate unbounded profile projections. Old clients use one conservative
fallback, not distinct per-occurrence profiles; current palette/context settings still resolve the correct Stack.

**Bundled agent producer limitation (relay-107).** Its turn-wide Summary groups cannot be expressed by
text/fold overlays alone. The extension therefore applies display modes to one publication per view using
persisted placement, not client-local profile hints. Ordinary panes offer Thinking/Tools/System Show,
Summary, Hide; Stack Agent view offers Tools Summary/Show and Thinking Show/Summary/Hide. Summary is a
collapsed group with its pager nested inside. If several occurrences disagree, the single publication uses
Show > Summary > Hide per axis and Details reports the disagreement; never choose the first occurrence.
Stack bindings resolve nearest first; absent/invalid selected records use Stack defaults. Size fitting remains
client-local. This is extension policy, not a weaker generic profile contract or a per-window transcript.
See `docs/research/agent-view-mode-regression.md` for saved-preference evidence/repair rules and fixtures.

**Visible-input guard (all clients with clipped real viewports).** Before forwarding submit, terminal keys,
paste or program-forwarded mouse, require a visible identifiable target label, ALL unresolved relevant warning
context, and the COMPLETE active composer viewport/rules (not the entire retained draft/transcript). Terminals
conservatively require the ENTIRE assigned logical screen plus label/warnings and cursor when declared; never
guess an input rectangle from terminal prose. This is independent of logical compact fitting and applies to
cut-through titles/warnings too. Outer scrolling may leave logical focus on a hidden/cut child but suspends
forwarding and displays “Input paused — reveal focused child”. Recovery stays reachable. First ordinary key/
submit may Reveal that SAME occurrence only; consume it, NEVER send/replay it. User deliberately presses again
after repaint/context visibility is verified. If context cannot fit, check feasibility once and keep refusing
with “Cannot fit terminal context” (or corresponding panel reason), offering Zoom this occurrence / Resize body /
Enlarge window. Further keys do not loop Reveal or switch target. Zoom may request the ordinary provider-owned
viewport resize (PTY/ConPTY) for its NEW assigned viewport; outer scroll/Reveal alone never resize. Missing resize/repaint capability
or still-insufficient context stays refused. Visibility is an additional guard, NEVER a replacement for native
capability/identity/session/epoch/admission fences. No changes to terminal key semantics or uncertain-send policy.

**Split sizes and resize delegation.** A layout split is
`{"split":"h"|"v", "children":[...], "sizes":[weight|{"cells":N},...], "resize":{"command":"name"}?}`.
`h` divides columns; `v` divides rows. `sizes`, when present, has exactly one entry per child. Integer
weights retain their existing ratio meaning (clients clamp to 1–10000). A fixed entry is exactly
`{"cells":N}`: a whole integer from 1 through 65535, no extra fields. A client that does not understand a
size representation treats it as weight 1. Omitted sizes mean equal weights.

Fixed children receive their requested terminal cells, including their borders. Flexible children share
the remaining span by ratio, with a three-cell minimum each (pin any below-minimum share to three and
redistribute the rest by ratio). If space runs out, fixed children shrink first toward
`min(requested, 3)` cells, sharing the shortage in proportion to their shrinkable cells. Only after those
minima exhaust the span do all children shrink below their minima; each keeps at least one cell whenever
there are at least as many cells as children. Below that physical limit children later in order may be
zero-sized. Integer rounding uses cumulative floors in child order. If every child is fixed, unused cells
go to the last child. A smaller window changes drawn geometry, not saved requested sizes. Pure ratio
splits retain existing client allocation/rounding.

A split may optionally delegate user resizing with exactly `resize: {"command":"name"}` (a nonempty
command name). Clients invoke the available command instead of committing the layout, with
`args.sizes` (the proposed complete sizes array), `args.context.{layout,layout_version,path}` (the split
path, not a pane path), and `args.divider_index`. A handler must validate the source version: reject a
stale absolute proposal with a visible conflict, or re-resolve a relative operation against current state;
never stamp stale sizes with a newer version. The command owns the transaction, under the ordinary
invocation proof/principal; this lets extensions update related layouts and settings in one Undo.
Absent or unavailable commands use the normal raw layout write. Never fall back after a handler's
conflict, refusal, timeout or indeterminate result. Dragging preserves fixed entries as `{"cells":N}`;
ratio entries stay ratios. Bundled resize keys move fixed edges in cells (`by`, default 5), and ratio-only
edges by the existing percentage step. This is generic mechanism: clients have no knowledge of sidebar
policy. Older clients ignore `resize` and use their existing raw resize behaviour.

The bundled sidebar stores its width in `doc/settings/sidebar.width` (columns, default 30), offers typed
editing in Settings → Sidebar, and uses this delegation to resize every visible-sidebar layout and the
setting in one transaction. New workspace and Scratch layouts use the same width. Its one-time startup
migration (`sidebar: fixed width`) converts sidebar ratios to 30 cells (or an already saved width) in one
undoable conversion transaction, preserving all other tree content. A durable marker at
`doc/sidebar/fixed-width-migration` is written in its own preceding transaction. Undo restores the exact
ratios but retains that marker, so restart cannot silently convert again. Settings reports "using
per-workspace sizes" and offers an explicit "Convert to one width" action; unrelated preference edits
and reconciliation never convert ratio splits. No connected viewport dimensions are currently published,
so migration does not guess a window's width.

Autonomous observation also propagates old raw client drags: only core-attributed `client:*` transactions
with note `resize` may adopt a changed width. Extension-created frames instead converge to the saved
setting and cannot roll it back. Listener conflicts retain a guarded raw-resize intent through `missed`
retries; resync and initial activation snapshots without known intent converge fixed sidebar layouts
to the setting, never guessing a lost raw resize from history. Ratio Undo state stays untouched. This older-client
two-transaction fallback cannot promise modern single-Undo behaviour. Every nonempty width transaction
also fences the saved preference version at commit, using an equal-value set when needed; a consistent
reconciliation remains entirely write-free.

A successful **durable** apply or revert has persisted the candidate through a unique temporary file in the same directory,
then the platform's **durable replace**: on Unix file sync, rename, then directory sync (implemented); on Windows file
flush, then a write-through replace (`MoveFileExW` with `MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH`;
implemented), where "directory sync" below means that final confirmation step. Before replacement, persistence failure returns `io` with no change
to entries, versions, history, transaction numbering or events. Failed writes clean up their own temporary files;
other writers' files and legacy `.tmp` paths are not swept or overwritten. Process crashes can leave harmless
orphaned temporary files, which are never loaded as workspace state.

On Windows, another process holding `workspace.json` open can block replacement even with delete sharing.
The same write-through rename is retried only for `ACCESS_DENIED` or `SHARING_VIOLATION`, with bounded
backoff totaling about one second of scheduled waits. If still refused, the write returns `io` before
adoption: original bytes, entries, versions, history and transaction numbering remain unchanged, and
its temporary file is removed. This retries the refused rename only, never a transaction, input or an
uncertain successful effect. Close the reader before explicitly issuing a new write.

If replacement succeeds but the final directory sync fails, the core **adopts and publishes** the new transaction
and returns `durability_unconfirmed` with `data.txn`. The entries event and history reflect this adopted state;
extension changes are reconciled too. The file now names the candidate, but a crash may recover the old or new
state. **Do not automatically replay**: inspect snapshot/history using the transaction id instead. This exception
reports uncertainty about crash durability, not partial application of operations.

All running transactions (including deferred applies, built-in undo/reset/extension changes and protected operational
state) share one serialized committer. Its normal FIFO admission remains bounded by **128 requests and8MiB
encoded work**, including the active write; each request has a256-byte metadata floor. Operational-normal
work is additionally capped at80 requests/4MiB inside that lane, retaining workspace headroom. A separate
**16-request/1MiB control lane** uses the same worker: at most four ready controls precede a ready normal
request; control can overtake normal work, not an already dispatched filesystem call. Normal workspace FIFO
and queue-head CAS remain intact. Operational control requests also have separate connection admission. Revert reserves its currently known serialized undo operations,
not just its small request. At queue head the ordered target and expanded work are rechecked before copying undo
values or dispatching a writer. If growth cannot be reserved immediately, it returns `overloaded` with
`outcome: rejected` and no effect; it never waits for later queued work to release its budget. Full admission returns `overloaded` with `outcome: rejected`
and no effect. Candidate copying/validation/encoding and durable filesystem work run off the core lock on a
blocking worker; snapshots, events and terminal I/O can continue while a write waits on storage.

Ready durable workspace requests may share one physical replacement, without a batching timer or a larger
admission budget. Each member prepares FIFO against the preceding accepted candidate; a validation/CAS failure
rejects only that member, without consuming a transaction id. Runtime reconciliation ends a group; deferred
workspace requests, operational work and ready control work are boundaries, not group members. Each member
retains its own history record, transaction id, actual per-transaction entries event and receipt. A clean
pre-replacement failure rejects every accepted member; a post-replacement sync failure adopts every accepted
member and returns `durability_unconfirmed` with that member's exact `data.txn`. No member is retried.

CAS, authority checks and default undo selection use preceding accepted candidate changes, not an arrival-time
snapshot or the still-public pre-group store. The final candidate becomes public only after replacement;
member events publish in FIFO order with their intermediate changed values, never values reread from the final
store. Publication and any runtime hook finish before the next group starts. Pending candidates are not visible
in snapshot/history. A cancelled receipt, client timeout or disconnect
does not cancel admitted work or its extension reconciliation: inspect state/history, never replay automatically.
An unexpected writer-task failure returns `indeterminate` and stops further commits until restart; it is not a
clean persistence failure or a promise that replacement did not happen. Unadmitted requests remain rejected.

### Protected operational domains

The core declares `ability/vqro.operational-domains@1` in hello `provides` and manifest dependency facts;
unknown requested majors are not claimed. Generic non-undo state uses its own persisted file and the same durable
writer/committer, not workspace history.
No agent/inbox schema is interpreted by core. Only its current supervised owning extension may register/write;
ordinary clients may read. Ownership comes from the existing verified extension lifetime, never a body label.
The existing generation fence is checked at dispatch and irreversible writer admission. Already dispatched writes
complete/adopt normally after owner retirement; they are not replayed. Reopening by a new generation of the same
extension preserves state. A stale connection never revives when the author/name is reused.

- `operational.register {name,bytes?,invocation?,on_behalf_of?}`: one extension-chosen domain per owner; default2MiB/1024
  records, minimum128KiB, maximum16MiB/8192 records (record cap scales proportionally). Sixteen domains and32MiB
  total DECLARED capacity. Growth is atomic within those limits. Shrink retains the larger current capacity and
  reports `capacity_request:{requested,applied,outcome:"shrink_refused"}`. Omitted bytes retains the declaration.
  Register/reopen explicitly confirms the complete file and advances its revision; reads never trigger writes.
- `operational.apply {domain,ops,control?:false,note?,invocation?,on_behalf_of?}`: standard set/delete/CAS,1..64 distinct keys,
  ≤256KiB request, depth64; full keys `operational/<domain>/<nonempty suffix>` (≤512 UTF-8 bytes). Mixed domains
  or workspace keys reject whole. Normal growth cannot consume the last10% of bytes/records; control/recovery
  may use it. A fixed64KiB header/audit reservation inside the budget prevents audit growth blocking deletion.
  Record key+entry≤258048 bytes. Current immutable encoded records are cached; unchanged values are not re-encoded.
- `operational.get {domain,key,revision?}` returns metadata/fence and entry (`{version,value}` or null).
- `operational.list {domain,after?,limit?:64,revision?}` returns ≤64 `{key,entry}` items/256KiB and `next` cursor.
  A changed requested revision returns conflict; discard partial pages. Without domain it returns a bounded catalogue.
- `operational.snapshot {domain}` queues for its construction pool, then captures immutable entries/audit plus
  global epoch/seq and independent domain revision under the core mutex and materializes off-lock. Queued
  operational list/snapshot reads validate a requested revision at admission, without pinning an earlier cut. Its reply is bounded by declared capacity +64KiB
  metadata and the independent connection framing limit. The existing snapshot-slot pools and one-large-reply
  in-flight bound remain; providers keep their lower1MiB record envelope and must use pages for larger domains.
  Growing a domain never increases mutation/batch/page/record or connection limits.

Replies identify domain/owner/revision, charged bytes/count, limits, global epoch/seq. Mutations return txn,
undoable:false and changed key versions. Only `operational` events are published, never workspace entries/history;
those events share global sequence/cursor recovery and contain the actual adopted transaction, canonical
`author`/`actor`/`principal`/`initiator`/`label` attribution and
changed values. `durability_unconfirmed` includes domain/txn/epoch/seq, adopts/publishes actual state and is never
permission to invoke/replay an effect. Other clean failures adopt nothing. Domain audit retains only the last
transaction metadata (no preimages/undo), including writer epoch and supervised generation.

Ordinary apply, delete, explicit revert and import cannot change/resurrect operational keys, including legacy
absent-version ABA; raw workspace `history:false` is forbidden. Domain registration/capacity is not ordinary
undoable state. Corrupt/unknown authority files remain untouched and fail closed, while core read-only recovery
and diagnostics remain available. Recovery reads at most16MiB+64KiB (plus one overflow-detection byte), then
validates the complete declared budget and record count. Older8MiB readers reject a16MiB declaration/file,
retain its bytes and fail closed for operational registrations/writes; they do not silently shrink, reinterpret
or recreate authority. Downgrade needs an explicit verified export/offline migration. A larger domain uses the
same complete-file durable replacement; this capacity mechanism alone does not qualify maximum-load latency,
memory or interference for live tasking. No implicit migration/import from ordinary docs creates authority. No native
effects, dispatch policy, grants, message scheduling or automatic retries are supplied by this mechanism.

### Undo horizon and history storage

Workspace files use compact JSON. History retains at most **500 records and 8 MiB of compact serialized history**
(including array delimiters); the oldest records are evicted first. This budget is separate from current entries.
An evicted id returns `not_found`, not a synthetic undo. Notes are capped at **4096 UTF-8 bytes**: new oversized
notes reject atomically with `too_large`. Existing pretty files and full `after` entries load unchanged; old notes
are visibly truncated to the note limit and history is bounded while reading. Loading alone never rewrites the
file; the next successful mutation persists the compact form and bounded horizon.

Each history change stores `key`, `before: {version, value} | null`, and `after_version: integer | null`.
The after value comes from current entries for publication, not a second retained history copy. Transactions keep
core `author` and `actor`/`principal`/`initiator`/`label` metadata (legacy `on_behalf_of` remains readable), `at_ms`, optional `note`, and optional `reverts`; reverting is another audited
transaction with fresh versions and CAS against the recorded after versions. Immutable history records and entry
preimages are shared in memory rather than deep-cloned for every candidate.

A single undo snapshot exceeding 8 MiB **does not reject a valid state change**: its record retains metadata, keys
and after versions but has `undoable: false` and no preimages. Apply/revert replies and entries events include
`undoable`; on history records it defaults to true when absent (including legacy records). Reverting such a record returns `unavailable` with a
clear horizon message. Default undo stops there, never silently reaching past it to older eligible work. New small
changes beyond that boundary remain undoable. A record whose metadata alone cannot fit is rejected with `too_large`;
for legacy files, such a record and older undo history are discarded rather than undoing across an unrecorded gap.
The D24 global selection rule still applies within this finite horizon; autonomous extension work is not selected.

Current workspace replacements retain the old-shaped **`history: []`** and add a separate
`history_log: {version: 1, generation: <32 lowercase hex>, committed_through: <transaction id>}`.
The generation selects a sibling append log; it is not a caller-supplied path. History records are appended
and synced before workspace replacement. **Only workspace replacement commits the history watermark**:
an earlier append, history-file rename or history sync never makes a transaction visible or successful.
Recovery exposes only the matching committed prefix through that watermark, not a provisional/torn tail.
An explicit later save may trim only its writer's known uncommitted suffix before reusing a provisional id.

Missing, malformed, wrong-generation or gapped separate history does not block healthy entries. It produces an explicit
recovery notice, preserves raw evidence and disables older undo across an unknown gap; a known new suffix can
remain usable. Reads are bounded independently of entries: at most 24 MiB + 4 KiB of log bytes and 1,500 transaction frames plus a header,
with the existing per-record/history/depth limits. Unsafe preimages retain their explicit disabled-undo boundary.
A recovered/unsafe log is preserved byte-for-byte; the next save uses a distinct generation. When coalesced
view-state changes evict an unsaved prefix, only the known retained suffix moves to a new generation, never a
fabricated gap. Normally physical compaction is periodic (twice the retained byte or count horizon), after
workspace publication, not a complete-history rewrite at every eviction. Failed post-commit maintenance cannot
retroactively reject/replay that committed change. Before an append would exceed either hard recovery bound,
the writer first atomically compacts only its existing committed retained prefix, never the provisional candidate
or tail. A failed capacity compaction cleanly rejects this save with the old workspace watermark, even after a
sidecar rename; a later explicit save can retry when storage recovers. Candidate retention must not prematurely
evict committed undo if main publication fails. Every append is size/count checked BEFORE physical writing;
either complete compaction image reaches the same old committed watermark. Appending history can add a file sync: split storage reduces encoded bytes, not
necessarily isolated-transaction sync count or latency; durable grouping shares that cost.

A descriptor-absent file uses only its embedded legacy history, never a discovered orphan. Reading alone does
not migrate or write; the first save backs up the original raw workspace before publishing separate history.
If a descriptor and nonempty embedded history coexist, the descriptor wins, with a notice and raw preservation.
**rolling back keeps everything except undo history: an older core starts with an empty undo list**.
An older reader loads entries and ignores the descriptor; its next save drops that descriptor. Rolling forward
then migrates the legacy file into another distinct generation. Neither the older writer nor that later migration
may delete, truncate, overwrite or merge the orphan log without its lost committed watermark.

Workspace replacements, deferred snapshots and operational saves share one physical I/O owner. Existing
committer admission/attribution and operational file formats are unchanged; identity/token and recorder writers
remain separate. Pure candidate validation runs outside this owner and the core mutex. The owner retains at
most one waiting durable job plus the newest pending deferred snapshot, not another unbounded admission lane.
It selects durable work before pending deferred work. At most **one already-executing persistence job**, including
its ordered history/main/maintenance barriers, can remain ahead: an active filesystem call/job is not preempted.
After actual main publication (including an uncertain final barrier), covered pending workspace snapshots are
dropped before receipts resume; they never write later over that newer state. A clean failed durable save does
not cover an earlier adopted deferred snapshot, so that uncovered snapshot remains eligible to flush. Operational
writes do not claim workspace coverage. Deferred adoption/publication remains independent of active storage.
Job-held state leases, I/O guards and superseded snapshots are released before a final flush receipt; a dispatched
late write still retains its original fence through completion. A physical-writer panic poisons ownership and
preserves the existing indeterminate/fail-closed/no-replay path. Filesystem diagnostic spans are measured on the
physical owner and returned to the waiting caller's fixed-size scope; queue wait is not fabricated fsync time.
Raw-backup preflight refusals have the same singleton/grouped `kind`, `outcome: "rejected"` and message: queue
timing does not choose a different rejection shape.

Workspace snapshots capture immutable entry/resource/provider/live references and their epoch/sequence fence
under the core mutex, then construct and preflight JSON on a blocking worker outside it. Two construction slots
are reserved for ordinary recovery clients and two for the smaller provider envelopes; a provider snapshot storm
cannot consume the ordinary pool. Workspace snapshots and operational list/snapshot reads wait **FIFO within
that pool**, without a separate fixed admission deadline. Request-future cancellation or known transport closure
removes a queued waiter without consuming a permit; clean request-input EOF still drains replies as documented
above. Caller deadlines remain local: no new wire cancellation message is implied. Existing connection/request
admission bounds remain, and other `overloaded` sources (including the large outbound reply slot) still apply.
Queued reads capture their immutable epoch/sequence cut only after construction admission. Oversized snapshots
stop limited encoding before allocating a full JSON copy. Cancelling a receipt does not free a slot while its
blocking construction still runs. No cursor is fabricated: clients use the captured sequence and replay subsequent
events normally.

At one second of admission wait, the core best-effort reports `slow_snapshot_admission` with wait duration,
method, ordinary/provider pool, state, timestamp and bounded request identity (string ids are hashed). Completion
or cancellation can also report a slow wait. These observations share the existing bounded asynchronous diagnostic
sink and a one-second rate limiter with suppressed counts; they neither reset FIFO position nor impose a deadline.
No workspace payload, domain name or supervision credential is logged.

The TUI treats snapshot `overloaded`, `unavailable`, and `timeout` as temporary, including startup, reconnect and
post-install re-exec. Each snapshot attempt has a 5 s local deadline. On refusal, startup opens the built-in recovery
surface; an existing UI retains its last good workspace and terminal streams instead of disconnecting/reattaching.
A persistent `core busy` badge remains through bounded, jittered exponential backoff (0.5–3 s), until a snapshot
succeeds or the user quits. This is a cap on each delay, not a finite retry count that eventually exits the TUI.
Only read-only snapshots retry; terminal input, commands and effects are never replayed. Events while waiting are
subsumed by the next snapshot; in-flight deltas still use the captured epoch/sequence fence. Retry deadlines cannot
be postponed by incoming event traffic, and keys/recovery remain responsive. `too_large` keeps its separate explicit
recovery path; other failures still use normal error/disconnection handling.

CLI commands (`status`, `call`, `run`, `commands`, `help`, `stop`) allow 2 s only for establishing the local
connection. Once connected, hello waits for a reply or connection closure, with no implicit deadline. After about
2 s the CLI writes exactly one stderr line, `vqro: still waiting for the core…`; Ctrl-C interrupts the wait.
Closure before hello reports an error, not a deadline expiry. An explicitly imposed caller timeout still applies.
CLI diagnostics do not silently retry refusals. Status allows 2 s for its optional client list and reports its
failure rather than swallowing it. `vqro call workspace.snapshot` has a 5 s request deadline; arbitrary
calls/commands retain the existing 60 s request deadline. `stop` waits for hello the same way before its 1 s
shutdown request deadline (and existing no-answer fallback). A timeout reports what is known, never permission
to replay a command/effect.

## Size admission and recovery

Writes reject growth above **1 MiB per encoded workspace entry** (key/version/value), **16 MiB total entries**,
**1 MiB per encoded live item**, or **8 MiB total live content**. Error `too_large` includes `outcome: rejected`,
byte count and limit; state/history/sequence remain unchanged. Old oversized state still loads, and deletion,
revert or shrinking a legacy violation remains possible. Snapshots carry `recovery_notice` for legacy entry limits.

Opaque JSON in workspace entries, live content, provider facts/metadata and invoked command arguments is
limited to **64 nested object/array containers** (scalars, including literal bracket strings and transaction
notes, add no depth; notes retain their4096-byte bound). Depth violations return `too_large`,
`outcome: rejected`, `unit: container_depth` before publication or a stored-state change. Emitted RPC frames
have a **96-container** envelope; other incoming method parameters and opaque replies are bounded to96.
Unsent over-deep calls are rejected. An unpublishable reply reports `outcome: indeterminate` because execution
may already have happened: inspect state, never replay. An unsafe notification closes its transport rather
than publishing a malformed/truncated value. These bounds leave headroom below the JSON decoder's128-container limit.

Startup reads legacy entry/preimage JSON as syntax-validated raw values before constructing trees. An
unsafe current declaration is quarantined; healthy entries/versions remain unchanged. Unsafe views/layouts
get inert recovery placeholders so healthy references remain valid; other unsafe entries are omitted.
Unsafe undo preimages become explicit `undoable:false` boundaries, not silently skipped undo targets.
Startup does not rewrite the original. Before the first later durable write, a private, byte-identical
`workspace.quarantine-*.json` backup must be file/directory-synced; failure rejects the write and preserves
the original. Windows has no directory fsync: its equivalent preservation barrier is flushing the staged
backup with `FlushFileBuffers` (`sync_all`), then publishing it with `MoveFileExW(..., MOVEFILE_WRITE_THROUGH)`
before replacing the original. Backup ownership is shared across discarded writer snapshots. Snapshot `recovery_notice`
(and the existing TUI recovery message) identifies the quarantine and backup path; it survives restart.
Quarantine archives are retained for manual repair, not automatically interpreted or replayed.

The ordinary control backlog remains **4 MiB**. One separately reserved, prioritized **64 MiB maximum reply**
slot stays charged through actual writing: 16 MiB entries + 8 MiB live + 32 MiB resource allowance + 8 MiB
metadata/headroom. A busy large slot returns `overloaded`; a reply over the envelope returns `too_large` **without
disconnecting**. This is not a raised general backlog cap. No effect/input is replayed. The resource envelope
is enforced for native and wire providers: 4096 resources/provider, 128 KiB whole facts, 32 MiB globally retained
published/pending-IO resource JSON, 1024 providers, 128 KiB registration metadata/provider, **4 MiB aggregate
registration metadata** (with a 1 KiB/provider accounting floor), 128-byte names and 256-byte instances. Global-budget errors name the offending provider. Legacy workspace/live state can still
exceed other limits, so oversized recovery remains necessary.

Core connection admission is capped at **2048 concurrent serving connections**, including idle and draining
connections. Existing clients are not evicted. Above the cap, a bounded4096-byte/100ms first-request read
correlates a small `overloaded`, `outcome: rejected`, `reason: connection_limit` refusal, then closes the
new transport (silent/malformed clients may receive a null id). Descriptor exhaustion (`EMFILE`/`ENFILE` on
Unix) and other transient accept-resource failures are rate-limited in logs and retried after100ms; they do
not request core shutdown or stop existing connections. New admission resumes when descriptors/slots return.
At Unix startup, the core best-effort raises only its own **soft nofile limit to the inherited hard limit**;
it never raises the hard limit, changes another running process's limit, or requires administrator changes.
Success/failure is logged; future children inherit normal OS limits. No idle timeout or backend kill is added.

If legacy/external state exceeds the reply envelope, the TUI starts in clearly labelled **recovery-only** mode,
not a partial authoritative workspace. Built-in undo, safe mode, reset, commands and quit remain reachable; CLI
apply/delete also works. Recovery commands/state changes trigger another fenced snapshot attempt. A snapshot
timeout explicitly closes the old peer and reconnects responsively rather than remaining fenced forever.

Incoming methods and queued application ingress are each capped at **4 MiB**, with a 64-byte metadata floor.
Framing, including unterminated records and replies, is capped at 64 MiB by default; registered providers lower
that to 1 MiB, replies included. `Peer::set_max_record_bytes` also checks an in-progress record. Queued response
values have 4 MiB plus one large-response permit, held until the call consumes them. Pending calls and admitted
server requests are capped at 128/connection. On the serving side (the core) overflow closes ingress explicitly:
a client stops reading instead (it waits for room), so a viewer that can't keep up with an output flood is a
slow viewer to the core (bounded queues, `slow_consumer`) rather than a dropped connection. Recover facts, never resend
effects. The Python helper caps notifications at 4 MiB/128 queued records through callbacks, request handlers at 32,
and pending calls at 128. `Extension` opts into overflow recovery: discard only undispatched notifications,
queue one local `missed {reason: "notification_backlog"}`, then snapshot/fence before applying subsequent
notifications. Arrivals during snapshot acquisition are buffered; another overflow schedules another gap. A
64-byte gap-marker reservation stays inside the byte cap, and the active callback remains charged. Commands,
RPC replies and effects are never dropped or replayed by this mechanism. If the recovery snapshot fails with a
protocol/state error, the transport closes rather than continuing with a divergent cache. If it only gets no answer
in time (`timeout`, 60 s) or is `overloaded`, the extension is **degraded** instead: it keeps its last cache
(subsequent events still apply), runs no listeners on that known-stale cache, logs and notifies once, and retries
the snapshot with jittered backoff (0.5 s doubling, 30 s cap); on success listeners rerun as `missed`. Until `run()`
has subscribed, requests safe to resend (reads, registrations, `view.publish`, workspace writes whose every op has
`expect`) wait out a slow core the same way; other requests report `timeout` and are never resent. A listener whose
write gets `conflict` or `timeout` is rerun later as `missed`. A closed connection still exits the process, so
supervision restarts it. Raw `Vqro` users must explicitly opt in with a
snapshot-capable missed handler; otherwise overflow retains the explicit disconnect/restart behavior. These encoded/queue bounds exclude allocator overhead, framing/serialization copies
and a consumer-held record.

## Events

| Method | Params | Result |
|---|---|---|
| `events.subscribe` | `from?` (seq), `epoch?` (opaque string, required with `from`), `types?` (list of event types), `partial_resources?` (bool), `view_content?` ({names?: [string], prefixes?: [string]}) | `epoch`, `seq` |

The event log retains at most **10,000 records and 8 MiB encoded JSON** (64-byte floor). Byte eviction, an
unretainable record, or a replay batch too large for the control backlog produces `missed`; subscription stays
active. `reason: backlog_budget` requests a snapshot instead of repeatedly disconnecting on that replay batch.
Client resync buffers have the same 8 MiB byte cap and restart recovery on overflow.

Subscription options shape what one subscriber receives; they never change the log or other subscribers.
A peer closing terminates its subscription immediately, including while the event stream is idle; no subsequent
event is needed to release its receiver and buffers.
- `types`: only events of these types arrive (unknown names are allowed; `missed` always arrives). Caches built
  from a type you don't receive go stale until the next snapshot.
- `view_content`: restricts only `view.content` events to exact `names` or literal `prefixes` (OR). Omitted means
  all views; an empty object matches none. Matching includes content removal (`content: null`), replay and new
  events. Other event types and `missed` are unchanged. Prefixes are plain strings, not globs. Snapshots remain
  complete; caches of excluded views stay as of their last snapshot. Older cores ignore this optional field.
- `partial_resources`: the first `resource` event per resource after subscribing, after `missed`, or after its
  `resource.removed` carries the full record. Later ones carry only `id` and the fields that changed (a removed
  field as `null`) and have `"partial": true` at the top level of the event. Merge them onto the record you hold.
  A partial event for a resource you don't hold means your state diverged: take a snapshot. The base is always
  the state after this subscriber's previous event for that resource, so the snapshot fencing rules below hold
  unchanged. Why: status changes dominate event volume at scale and each one otherwise repeats the whole record
  (`docs/test-plan.md`, scale harness).

The cursor is the pair `(epoch, seq)`. A new random epoch is generated each time the core starts;
sequence numbers start at zero within that epoch. `hello`, snapshots and every event carry the epoch.
With no `from`, subscription starts at the current position (no backlog). With `from`, a missing or
nonmatching epoch, a cursor ahead of the current sequence, or an expired log position produces `missed`
instead of silently accepting an ambiguous cursor. `missed` carries the current `epoch` and, when known,
`seq`; the subscription remains active and streams subsequent events.

On `missed`, fence incoming event deltas while fetching a snapshot. Apply the snapshot, discard buffered
events from other epochs or with `seq <= snapshot.seq`, then apply the remaining events in order.
Only one snapshot generation may complete recovery; ignore replies superseded by another resync or
connection. A bounded recovery buffer may discard its batch and request a newer snapshot on overflow.

Then notifications `event {epoch, seq, type, data}` with types `entries`, `resource`, `resource.removed`, `command`,
`extension`, `provider`, `adapter` (compatibility alias), `safe_mode`, `effect`, `persistence.error`, `persistence.recovered`; or `missed` when the bounded log can't serve the cursor
(re-snapshot). `effect {effect, provider, generation, method, author, actor, principal, initiator?, label?, resource?, op?, target?, outcome, error?}` audits
the result observed by the caller, including an indeterminate timeout; it is not a late-reply notification. `resource`
is the addressed core id, `op` the actual provider operation (e.g. `agent.send`), and `target` the exact native
`{ref, incarnation}`. Spawn has no pre-existing target; cached retirement has no native target. These fields never
include input content. Late original replies are ignored, with no invented `effect.outcome` event; independent
resource facts reconcile the backend.

`resource.removed` keeps its mechanical `reason` (closed, replaced, forgotten, etc.). When a provider explicitly
reports removal it also carries `provider` and the unchanged `native_reason` object, including unknown future
reason strings. Administrative cached forgetting/replacement does not invent native end evidence. Consumers must
not equate a generic removal, unknown native reason, or viewer/bridge closure with agent-process exit; the relevant
provider's lifetime relationship and evidence determine that interpretation.

`persistence.error {scope: "resources", provider, message, error}` reports a resource-identity map failure and is
logged once per affected provider until recovery. Repeated resource/status events are coalesced, not logged as a
new failure each time. `persistence.recovered {scope: "resources", provider}` makes recovery visible.
`persistence.error {scope: "workspace", durability: "deferred", message, error}` reports a failed background
workspace snapshot once per failed attempt, accompanied by a `notify` warning for clients. There is no automatic
retry or workspace recovery event; a subsequent completed durable write persists all preceding deferred state.

## Providers (native and wire)

The registry exports `providers: {name: {name, role, instance, generation, software, capabilities, state,
connected, synced, since, error, identity_persistence}}`. `state` is `connected` or `disconnected`; `synced` becomes
true only after every resource in the provider's first complete (final) sync for this registration/generation is
adopted and visible; it then stays true while later updates apply. Re-registration starts with `synced:false`
again. This is an initial-inventory visibility marker, not an atomic completeness barrier for later resyncs or
incremental updates, nor an extra durability promise; identity persistence is reported separately.
A validated first-final inventory retains private source/generation-scoped completion intent after failed
identity IO. Existing pending recovery can adopt its complete accepted inventory (including an earlier
adopted prefix or an empty authoritative removal) without another snapshot. A non-final prefix alone
cannot confer this authority; re-registration/disconnect invalidates it. Readiness changes only at adoption.
`capabilities` maps names to parameter objects; absent means unsupported,
unknown names are preserved, and non-object declarations are invalid. Explicit capability parameter `effect:false`
rejects generic `resource.invoke` before dispatch with `unsupported`/`outcome:rejected`. `terminal.input` also
supports `stream:false` to reject `stream.input`; missing flags retain legacy handler behaviour. Current native
herdr/fake and wire herdr/tmux/Python fake declare `{stream:true,effect:false}` for terminal input: literal input
still works on attached streams, but no unsupported raw-input RPC, automatic Enter, or temporary attach is invented. `identity_persistence` separately reports
`{state: "ok"|"failed", error?}`. `provider {name, state}` events publish registry changes. `adapters` and `adapter`
events temporarily remain aliases so existing extensions continue to work. A disconnected runtime record is reaped
only when it has no active identities, retained resources or pending facts; `provider.removed {name,reason:"retired"}`
(and compatibility `adapter.removed`) removes it from registry snapshots. Backend records and stale runtime facts
remain while relevant. Host-bound resume credentials survive independently until their host retires. A core-wide
lease counter preserves monotonic generations when a reaped name returns; old sources/routes remain fenced.

Safe-mode provider admission refusals retain `kind: "forbidden"` and `outcome: "rejected"`, with the additional
structured `data.reason: "safe_mode"`. This identifies a temporary core admission state, not an authentication
failure or permission grant. Runtime bridges may keep their backend-owned process while backing off until
admission becomes possible; they never replay input. Other refusals do not acquire that transient meaning.

Wire registration keeps **eight active operations** globally (including pending host claims). Requests wait
FIFO for an active slot for at most **one second**, without holding the core lock. At most **256 registrations**
are in the admission system, including active operations. Pending encoded request buffers and metadata share a
**32 MiB** charge budget with a **64 KiB/request metadata floor**; queued decoded JSON is not retained. Existing
128 KiB registration and JSON-depth limits still apply. Ordinary control and stream traffic use none of these slots.

Slot-wait expiry, queue/count/byte saturation, or shutdown before admission returns `unavailable` with
`outcome: rejected`: no runtime credential has been claimed/rotated and no registry or identity write started.
This permits existing bridges to reconnect with the same native process instead of treating transient slot
pressure as a fatal `overloaded` refusal. EOF/cancellation releases queued charges. FIFO applies to accepted
queued attempts; expired/cancelled attempts lose their position and any later retry joins the tail. No new
request overtakes an existing semaphore waiter. The one-second bound leaves headroom in an older bridge's
five-second SDK call budget but is not an end-to-end persistence guarantee.

After active admission, request and active-slot permits stay owned by both the caller and its independently
queued identity job through preparation, persistence and finish. Cancelling the caller cannot release those
bounds while its job continues. Existing host/owner/token/connection/shutdown checks and persistence receipts
remain authoritative. The admission timeout cannot relabel partial or uncertain registration work as not admitted;
`forbidden`, `conflict`, `invalid`, and durability/UNKNOWN outcomes retain their meanings. Waiting does not rotate
or repair credentials; no input is replayed. Provider-local resource transitions use identity/reference indexes; unchanged instance registration
and authoritative inventories do not clone/write the whole identity map.

A provider registration/start is connection-bound and gets a new generation. Old event sources, queued commands,
effect replies and streams cannot act through a replacement connection. The native adapter's connection token is
internal, distinct from the core-assigned public generation. `provider.register`, chunked `provider.sync`,
`resource.upsert`/`gone`, provider effects and credited streams are implemented as pinned in `provider-v0.md`
section 9. Requests/notifications carry generation in params; reply envelopes never do. Wrong-generation requests
return `stale_generation`; wrong-generation notifications close the connection. Wire provider records, including
records queued before registration, are capped at 1 MiB. Relay remains unimplemented.

Every `resource.spawn` passes the core's opaque endpoint as `VQRO_SOCKET` in the terminal's environment (D22),
with `VQRO_SOCKET_SOURCE=terminal`, so `vqro call` works from any pane. When that marker is present and
`VQRO_STATE_DIR` is set, CLI endpoint selection uses that state directory's endpoint instead of the inherited
`VQRO_SOCKET`: a scratch run cannot silently call the live core. For a deliberate explicit endpoint plus state
pair, clear `VQRO_SOCKET_SOURCE`; unmarked `VQRO_SOCKET` retains precedence. An explicit `env.VQRO_SOCKET` is kept, and a provider declaring
`terminal.spawn {env: false}` gets none. `resource.spawn {bridge:true}` additionally opts into `VQRO_BRIDGE_TOKEN`. Runtime
registration may wait five seconds for durable host identity and returns `resume_token`; bootstrap and resume use
same `params.token`. Private durable current+previous credentials bind exact host/provider/instance and expire
on host removal. Lost-first-reply recovery, rotation and core-restart identity restoration are tested. Ordinary
spawns receive no token. Backends run as provider extensions. Safe mode uses the human-confirmed empty-start/
session-allowlist policy below; no provider is privileged as essential.

`terminal.spawn {keep:true}` optionally supports `resource.spawn {keep:boolean}`. An explicit value on a
provider without that declaration rejects `unsupported` before native dispatch. `resource.invoke` with declared
`terminal.keep {args:{on:boolean}}` switches this policy on a live terminal. The backend replaces lost programs
with a **new shell**, never reruns argv or input; normal coded exit and explicit kill stay final. Herdr maps to
native `terminal.run {keep}` / `terminal.keep {keep:on}`; tmux and Rex do not declare it. Optional facts
`data.keep` and `data.restart {id,previous_argv?}` report native policy and an explicitly observed restart event.
Absence means unknown; unknown fields remain opaque. `restart.id` identifies the observation, not a durable
native restart counter; a restart completed before subscription is not fabricated from a disconnect.
An optional provider-defined `data.execution` string identifies the terminal's current root execution, independently
of the resource incarnation. It is opaque and comparable only within that resource identity. A changed observation
is replacement evidence, not proof of survival/completion; absence stays unknown. The herdr adapter currently
omits it on every transport because native pid, stable core.id and terminal created_ms do not rule out pid reuse
through native restarts. No local OS probe, executable-name heuristic, guessed reconnect counter or PID-only
identity is substituted. Another provider may supply native root-execution identity for consumers.
Optional opaque `data.root_process` is a weaker native root-process identifier, comparable only
within the same resource identity: a **different** observed value evidences replacement, but an equal value may
have been reused and makes no claim at all. Herdr derives it only from native Terminal.pid (not foreground or
holder pid), on local and remote connections alike, without local OS reads. Missing or reused native identifiers
remain unknown; no boot/generation counter is substituted, and no local evidence is inferred from executable names.
The bundled restore extension is silent on successful native or fallback shell restoration and does not retain
or compare these observations for success notices. Its notices report backend waiting or restoration failures.

`terminal.exit {exit_code:true|false}` declares whether numeric exit codes are natively reportable; absent/unknown
parameters imply no numeric-code guarantee. Never manufacture a code from an unknown reason.

Each resource also reports core-assigned `provider_generation`, the provider registration that
published its current facts. Compare it with the connected provider's generation when consuming
connection-scoped observations; old generation facts do not prove current availability.

A resource's identity is `(provider, instance, backend_ref, incarnation)`. An ID is never rebound to a different
identity. Native retirement removes it permanently; cached forgetting may reserve that EXACT identity as below.
Herdr's instance is the stable `hello.core.id` (not pid/uptime); `created_ms` identifies a terminal incarnation.
The fake gets a random instance per start. Instance/incarnation changes retire old ids and emit
`resource.removed {id, reason: {reason: "replaced"}}`; an authoritative inventory removes absent identities with
`reason: {reason: "closed"}`. Views/layouts are never rebound automatically. A disconnect instead keeps known facts
with `available: false, stale: true`; the same instance and identity returns with its original id after fresh facts.

The core preserves a provider's incarnation; it does not manufacture one from an agent's host terminal. Bundled
Pi bridges publish a non-empty, bounded opaque identity per native launch, unchanged on core reconnect or a
session/observation-epoch change in that process, and new after restart/restore/resume. Their effect and item-stream
routers require the exact current value (empty/old values refuse before native dispatch); retirement reports the
same value. Caller-selected provider instances are not native launch identities. Existing saved empty pins remain
readable but are not silently migrated to a new launch; the usual exact-identity checks still apply.

Active mappings, bounded cached-forget reservations and the monotonic allocation high-water mark are durable
before publication. Native-retired records are dropped, not retained as a growing tombstone table. Opening old files accounts for every saved id
(including retired and legacy records) before pruning them, so restart cannot reuse or rebind an id. Active tuple
lookups are indexed. A native inventory or wire sync chunk uses one candidate/identity-map write, including
final-chunk removals, before publication; failed batches retain bounded pending facts. Host credential expiry is
likewise batched on retirement. Storage stays on the core lock; the 600-new-inventory regression bounds the hold. A pre-rename failure publishes no
new vqro id. Because the backend spawn may already have happened, the call returns `io` with
`data.outcome: "indeterminate"`, `backend_outcome: "observed"`, `provider`, `instance` and `resource_facts`
(including `backend_ref`); never resend automatically. Facts are retained internally and assigned ids after an
authoritative sync or a later successful map write. A post-rename directory-sync failure adopts the identity but
returns `durability_unconfirmed`, like the workspace store; later success must confirm durability. Legacy two-field
maps cannot prove an instance: their ids are retired via the high-water mark, new ids come from the first native inventory,
and old layouts may show gone resources until explicitly repaired/reset. No identity is guessed during migration.

## Resources (backend-owned, D14)

Resource facts `argv` is optional: absent or `null` means unknown creation input; `[]` means known no
arguments/default, and a string list is known argv. Snapshots, lists and full resource events publish unknown
as `null`; partial events retain normal patch semantics (absent = unchanged, explicit `null` = unknown).
This changes the old provider omission default from `[]` to unknown without rejecting old providers.
Clients show a dim `unknown command` wherever argv is the label fallback (plain text uses the same words),
never an empty command or an inferred default. Known `[]` can show `default shell`. Names/titles still win.

| Method | Params | Result |
|---|---|---|
| `resource.list` | `provider?`, `backend_ref?`, `id?`, `host?` (exact strings) | `resources` |
| `resource.spawn` | `argv?` (default: the provider's default shell for its host), `cwd?`, `name?`, `env?`, `cols?`, `rows?`, `placement?`, `bridge?` (default false), `observation?` (default false; pane-only metadata credential), `keep?` (boolean, backend-native recovery), `provider?` (`adapter` alias), `deadline_ms?` | `outcome: observed`, `effect`, `resource` |
| `resource.kill` | `resource`, `deadline_ms?` | `outcome: accepted`, `effect`, `backend` |
| `resource.forget` | `resource`, `deadline_ms?` | `outcome: observed`, `effect`, `data` |
| `resource.forget_cached` | `resource` | `outcome: observed`, `effect`, `data: {scope: "cached_facts", backend_effect: "none"}` |
| `resource.attach` | `resource`, `cols`, `rows`, `history?` (lines of backend scrollback, an integer), `items?` (`{after?: {epoch, seq}}`: an item stream instead of terminal output), `deadline_ms?` | `outcome: accepted`, `effect`, `stream`, `initial` (`history`, `repaint` or `none`; item streams `continue` or `reset`), `epoch` (item streams) |
| `resource.invoke` | `resource`, `op`, `args?` (object), `deadline_ms?`, `cause?`, `correlation?` (causality pin below) | `outcome`, `effect`, `data?`; capability-checked generic provider operation |
| `stream.input` | `stream`, `data` (base64) or `text` | `outcome: dispatched` (also accepted as a notification) |
| `stream.resize` | `stream`, `cols`, `rows` | |
| `stream.close` | `stream` | |

### Opt-in pane observation (metadata only)

The core declares **`ability/vqro.terminal-observation@1`** in hello `provides` and manifest facts.
`resource.spawn {observation:true}` reserves a purpose-separated opaque credential **before** dispatch,
passing `VQRO_OBSERVATION_CONTEXT` and an explicit `VQRO_SOCKET` to that terminal only. The env key is
reserved (ASCII-case-insensitive): caller-supplied values reject. Raw spawn callers opt in explicitly;
non-opt-in env-capable spawns shadow any copied service context with an empty/inert value. Existing shells
are never hot-modified/reopened. Managed extension/backend services discard inherited observation credentials.

A reporter opens a fresh connection using ONLY `hello {client:..., observation_context:<proof>}`.
Successful binding returns:

```
{provides:[...,"ability/vqro.terminal-observation@1"],
 observation:{verified:true,resource:<id>,provider:<name>,terminal_incarnation:<opaque>,
              context_id:<opaque>,epoch:<current core epoch>}, ...}
```

All five provenance strings are nonempty. A normal/partial/unverified hello is **not** success: old cores
may ignore unknown hello fields. Never fall back to ordinary owner/supervisor/host authentication or core
discovery. Mixed proofs/selected identities reject; failed observation hello remains restricted. The connection
permits only explicit context hello and `terminal.observe`; arbitrary commands, writes, grants, provider
registration, subscriptions, attach/input/stream operations and notifications reject. The bearer proves only
**this recorded pane**, not a foreground/root process, native session, user identity or restoration eligibility.
It is same-user accident-proof provenance, not a sandbox against copied process environments.

```
terminal.observe {v:1,stream:<producer key>,packet_id:<nonce>,payload:<opaque JSON>}
  -> {outcome:"observed",seq:<receipt sequence>}
```

`stream`/`packet_id` are 1–128 UTF-8 bytes; payload is at most 16 KiB compact UTF-8 JSON. Extra top-level
fields reject; any pane assertion inside opaque payload remains untrusted data. The core emits
`terminal.observation` whose data is `{v,stream,packet_id,payload,resource,provider,terminal_incarnation,
context_id,epoch,seq}`. Provenance is core-derived; envelope and data epoch/seq agree. Receipt order is NOT
native lifecycle order. ACK means metadata was published, not that a native session is restorable. Publication
uses the existing bounded event log; gaps mean unknown, not a reconstructed history. No deduplication or
exactly-once delivery is promised; packet IDs let consumers recognize duplicates without replaying effects.

Only the exact recorded spawn may bind its reservation. A creation ACK is a snapshot, not evidence newer
than intervening lifecycle facts: dispatch-scoped fences in core and wire inventory retain known replacement/
retirement conflicts. Late A after independently observed A→B or gone A cannot reinstate A or bind its proof;
the native outcome is unconfirmed and is never replayed. A new creation dispatched after prior known life
may still bind if no intervening conflict exists. Windows are ephemeral and bounded (128 live, 256 changed
refs/64 KiB each); overflow fails closed, never evicts conflicts into a positive. Rejected/unconfirmed native
spawn invalidates its reservation; later inventory, a reported resource ID or another spawn cannot repair it. Pending binding has a 100 ms
watch-wait budget; reporters own a separate 200 ms TOTAL attempt including connection/queue/lock/I/O time,
with no retry. There is one publication permit per context across connections, held through bounded reply
flush; contention rejects rather than queues. Terminal/provider identity is revalidated at binding and
publication. Retired/replaced identities reject late reports. Reconnect alone is not replacement. Private
binding lives on the durable active identity record, removed atomically by retirement (including cached-forget);
reusing a cached resource ID hint cannot recover the credential. Existing atomic adoption semantics apply:
after-rename uncertainty is reported, never replayed. No backend lifetime is promised.

`terminal_incarnation` is a core-assigned durable logical binding incarnation, NOT a native root-process/PID
stamp. The private binding also fences the actual provider/instance/ref/native-incarnation tuple. Same binding
across core restart preserves the opaque context/incarnation but gets the new epoch, and becomes usable only
when current backend facts reestablish the exact resource. Proof is private, never logged or published.
Owned literal proof echoes are redacted from public errors; secret-bearing object-key entries are dropped,
not renamed into a potentially colliding safe key. Provider diagnostic copies do the same while retaining raw
evidence privately. This is literal-echo hygiene, not prevention of arbitrary encoded/malicious disclosure.

Resource rows expose core-derived **`observation`**: `bound` (credential bound, not a session observation),
`unsupported` (no terminal observation environment), or `unknown` (no evidenced binding). Unknown future values
must degrade to unknown. This is distinct from profile installation/consent and native restore eligibility.
`env:false` plus `observation:true` rejects BEFORE dispatch with `unsupported`, `outcome:"rejected"`,
`reason:"observation_env_unsupported"` and no `effect`. Bundled shells use SDK `spawn_shell`: ONLY that exact
no-effect refusal permits selecting a plain shell, whose resource fact is `observation:"unsupported"`.
Any other error/uncertain/dispatched outcome never triggers a second spawn. A post-spawn binding error carries
the recorded resource and backend outcome without claiming the credential became durable.

Rust/Python SDKs expose explicit `observation_hello` and `observation_verified`; generic connections do not
automatically adopt the environment proof. The helpers require both explicit endpoint and context, disregard
inherited owner/supervisor/host identity, and verify the complete positive support/binding ACK. Check environment
presence BEFORE constructing a client or parsing hook input. Observers own bounded attempts and payload policy;
a supervised consumer validates payloads and materializes durable metadata through ordinary transactions.
Bundled `tabs`, `panes`, `workspaces`, Scratch first-shell, shell restore and agent-restore shell fallback
opt in; observer-only restores get fresh contexts.
No runtime/profile/selection policy, input, receive grants or native restore action is introduced here. This
integration release is Linux/macOS scoped; Windows native observation is not qualified.

Terminal resource rows also expose core-recorded **`bridge`** (boolean): true after an observed
`resource.spawn {bridge:true}` for that exact terminal identity, never inferred from argv or OSC status.
Native fact refresh preserves it. Existing verified runtime-host credentials can reestablish true across a
core restart; otherwise an old/unobserved host is not backfilled. This is a launcher marker, not proof of a
running agent or authority. Restore separately retains known agent-pane kind durably.

Terminal resource rows expose optional **`principal`**: a core-recorded launcher assignment, not the child's
current identity or an authority/authentication proof. On an observed `resource.spawn`, core captures the valid
final `VQRO_PRINCIPAL` tag sent to that exact returned native identity. An explicit native environment value is
preserved, but is recorded here only if it passes the shared assertable-principal validator (no reserved
system/extension/host namespaces or markers); exact `undeclared` is the no-identity exception. Otherwise, when
no explicit tag is supplied, a known ordinary spawner is inherited, while reserved extension/host/system defaults become
`undeclared` (user shells must not inherit a reserved assertion). Provider/OSC/child `principal` reports and
opaque `data.principal` never populate or overwrite this core field. A sync arriving before the spawn receipt
can establish the resource first; only that exact identity is filled. Known assignments survive fact refresh
and are not rewritten by duplicate spawn receipts. A new incarnation, unobserved/pre-existing resource,
unsupported environment, invalid tag, or core rehydration without recorded assignment has `principal:null`:
no inferred backfill or new persistence/delivery promise. The bound is the normal principal string bound;
`undeclared` is the explicit no-identity tag. This field is public in spawn/list/snapshot/resource events.
Assignments are deliberately in-memory: **after every core restart**, existing terminal rows have unknown/null
launcher principals until a new observed launch assignment. No restored registry/provider fact, surviving
process environment or child report backfills them. The bundled tier-1 `agents.status` consumer fails closed:
with an unknown/null or undeclared tag, only a valid workspace owner may report status until relaunch. This is
extension policy over the observation, not additional core authority or a persistence guarantee.

`resource.list` optionally filters by exact `provider`, `backend_ref`, vqro `id` and/or hosting-terminal `host`
(AND), before serializing records.
Absent filters retain the complete list. Malformed filter types are `invalid`; a nonmatching filter returns an
empty list. These scoped reads are generic, read-only, and retain normal reply caps: a broad filtered result
can still be too large. Runtime bridges read their own provider/ref records; launchers read a source id and the
new host's agents without full snapshots. Pi/Codex/Claude launchers wait for resource events after one observed
spawn, stopping on host finish, removal, replacement or unavailability. They do not poll or retry spawn. Their
wait leaves a 10-second setup reserve (the existing Codex 8-second session fence plus route/view/record work)
and 250 ms to serialize/send a reply. The **whole** callback shares its remaining budget; no setup starts without
that reserve. Older cores omitting the budget use the documented 30-second default, anchored at SDK receipt.
A late registration returns plainly: `starting: the agent has not registered yet; its request route and session
are NOT set up yet; run agents.finish_launch {host} when it appears`. This return path performs no blocking
status/notification/index RPC. One event-driven worker publishes the locator and notice without inheriting the
caller's proof. The reply's `finish_launch.args` may include an optional `launcher` locator hint while publication
is pending; it still uses **the same registry-verified dispatcher**, never a direct unverified target.

`agents.finish_launch {host, launcher?}` accepts only the launch's captured authenticated **effective principal**
or the current workspace owner; initiator is provenance only. Others are refused before claiming setup. The
ordinary pending row/hint is not authority: the dispatcher requires exactly `<launcher>.finish_launch` with
CURRENT core command owner `ext:<launcher>`, pins that owner through the atomic invoke precondition, and the
handler checks its original full host identity. Setup runs
under that NEW authorized callback and performs route/session/view/restart work at most once, never spawn or
prompt. A second call reports `already set up`; partial/indeterminate attempts are reported as such and never
replayed. Expired budgets start no further RPC; already-sent effects may remain indeterminate, not cancelled.

Pi's `pi.new {notify_parent:true}` adds required parent-notice admission using existing authority, not a new parent claim. Read-only `coordination.notice.parent {}` (also `coord.notice.parent`) resolves the core-stamped original initiator through the same explicit-association/protected-prior-receipt rules as immediate registration; it returns bound/held/owner/unbound/ambiguous/unsupported plus a current descriptor/pin and bounded quota facts. An exact protected restart hold is not ready. It accepts no identity/parent arguments and writes no relationship. Read-only, script-qualified `agent-notices.prepare {}` checks that binding against current notifier/provider evidence, native start capability and known capacity without rebaselining or clearing existing offers. The parent may be running its launch tool; idle is required at actual delivery, not preparation. `agents.context.notice_binding` exposes this separate protected evidence without promoting its generic snapshot association count into authority. Read-only `agent-notices.status` is script-qualified too; both its arms and per-agent relationship projections use the existing owner/original-receipt-initiator authorization.

Pi first validates model/runtime/account compatibility without policy writes; required notice preparation then runs in the existing read-only account admission hook, before mutable AUTO selection, and again at the existing pre-spawn cut. Thus routing/account conflicts take precedence over binding refusals, but neither known initial refusal advances an account cursor or spawns. Captured `launch_selection` and independent `finish_notice` both survive partial, cached and outward error results. A known missing/changed prerequisite creates no child. This observation is not an atomic spawn-plus-notice reservation or future delivery guarantee; later failures of an admitted attempt may consume the account rotation choice, and a post-spawn race must retain the observed child. Other setup confirmation and notice setup are independent: shared launch results preserve `notices` and a `finish_notice` projection (`required`, `state:armed|not_armed|unknown`, `recipient:caller|workspace|none`, `observation:launch_setup`). Partial wrapping retains both rather than hiding an armed notice behind a request-route failure. `finish_notice.delivery_gate` separately observes `open|paused|workspace|unknown`, with a parent `scope`/reason when known; arm consent is not delivery permission. Read-only parent/receipt projections derive the gate from protected coordination control, never persist it into receipt authority. A newly created agent defaults closed even after an earlier workspace resume. Armed-but-paused launches without effective requested typed-notice permission warn explicitly and supply `next.argv` to inspect that exact parent scope; a prior setup recovery action is retained in `setup_next`. `notify_parent:true` remains ARM readiness and neither refuses solely for a closed gate nor opens one. The owner explicitly inspects/resumes a fresh selected scope; no grant or replay is added. Status refreshes the same gate for both authorized collections without reconciliation, rebaseline or pending-offer loss. The new public receipt-list gate field is included only for the owner/original receipt initiator or an actual-author-verified notifier consumer; existing receipt visibility is unchanged. A fenced coordinator, failed read or lost volatile admission permission reports unknown/unavailable, not a stored open bit. Cached live publication omits this current-gate field and directs readers to status. Launch/archive projections remain launch-time observations, and an open gate is not a promise of arrival. One bounded result notice ends with a next action; known absence and unknown arm outcome are never conflated. A required post-spawn notice failure is `notice_incomplete` with original host/child/result in error data, not rejected-before-effects. Other outward post-spawn setup errors retain their original kind and carry the observed launch in `data.result`, including notice evidence, independently of the underlying setup-error disposition. Lost inner arm acknowledgements remain unknown through notifier detail. Cached finish budget/read/non-live replies preserve the notice warning explicitly as launch-time data, rather than claiming a current gate. Post-launch configuration/testing warning failures are non-fatal partial replies: observed host/child, both result families and underlying observation/error uncertainty survive without another launch or notification attempt. Recovery launch argv preserves independent caller choices, including required notice intent, changing only the conflicting choice. Ordinary deferred finish still cannot create a missing launch receipt or replay setup, and no generic grant or late adoption authority is added here.

**Requested typed-finish consent (A2, RPC only).** Validated `pi.new {notify_parent:true}` also requests a narrowly scoped child-to-parent finish permission, not a general inbox opening. Only Pi's trusted original observed-spawn callback forwards its prepared parent descriptor/native pin through an internal callable. Verified `coordination.notice.launch` accepts optional internal `requested_finish:{parent,pin}` only from that managed Pi callback, compares it to the core-original initiator's exact protected relation, and records request intent. Caller parent arguments, restore metadata, environment resource IDs, cached registration results, deferred finish and saved history cannot create permission. Creation runs only after the first confirmed protected receipt write; a lost/uncertain acknowledgement is not retried. The bounded executable permission book is volatile and is never reconstituted from persisted audit intent.

A permission pins the exact immutable receipt, child/parent incarnations, provider/host bindings, native epochs/sessions/generations, core/control epoch, owner and notice preference stamp. It is usable only under affirmative current default-closed gate provenance with no explicit owner gate mark, restart hold, reconciliation or uncertainty fence. Absence from the general permit set is not evidence of default pause. Every admission-close path also cuts affected pair authority; missed inventory, dependency replacement/unavailability, uncertain admission/outcome, endpoint/host loss and preference/Off changes deny or revoke it. Recovery of a cache, rearm or ordinary scope resume cannot reconstruct an old permission. Normal per-turn settlement/native metadata changes are not endpoint end; current busy/idle checks remain separate. No restart-continuity/reconstitution envelope can use this exception.

The same record-aware RPC gate decision is used for scheduling wakes, eligibility and the final pre-invocation cut. Existing exact notifier/receipt/current-arm/fresh-observation/content/mode/recipient authorization remains mandatory. The exception cannot carry arbitrary content, switch recipients, jump a held predecessor in its exact sender/mode/target FIFO lane, drain ordinary records, bypass native availability/identity/expiry guards or broaden pull/take admission. The general gate stays **paused**. An explicit owner pause before creation or before final admission wins, even if its free-text reason resembles the default. Pause after claim reports outstanding attempts; after a native invocation starts it cannot promise cancellation or zero later effects. Unknown effects are never replayed.

Authorized status and `finish_notice.notice_permission` separately report requested/effective typed-pair permission (`eligible`, `blocked`, `unavailable` or historical `requested`) without relabeling `delivery_gate` as open or promising arrival. Launch results are launch-time observations; explicit status is current, and cached live publication omits both current projections. Owner/original protected initiator/actual-author-verified notifier are the projection boundary. A closed-general/eligible-pair launch says that this child's typed notice may be admitted while the general inbox remains paused; a blocked/unknown pair retains the loud gate warning and owner recovery action. Required mode still checks ARM readiness, not a reservation, future delivery or override of owner pause. No general grant or automatic resume is created; Missing-registration repair is separate and cannot reconstruct this permission.

**Explicit retained-origin Pi notice repair (Phase B).** `pi.repair_launch_notices {host}` is script-capable and accepts only the original observed host locator, never caller parent/initiator/effect/origin claims. The original managed Pi launch captures its prepared parent descriptor/native pin, observed local spawn effect/physical host, authenticated principal/initiator and first uniquely observed child/native pin. The first ready observation seals the child descriptor/native pin before any registered-but-deferred return; intervening resource observations also retain the first physical child, including provider generation. A bounded journal (the existing 256-entry limit) records fixed resource/native identity AND liveness facts and removals from reservation through the local submission cut. The prepared parent and its host are positively baselined in the reservation; after the verified local spawn reply, that baseline plus the spawned host and unique child define the complete watched ID set BEFORE history is checked. Repair requires a positive whitelist certificate: every watched fact must remain present/live and identical (including host association, incarnation, provider/instance/generation, and applicable native epoch/session); all current facts must still equal that certificate. The new host/child may have one first observed creation, not a revival. Only within the observed spawned terminal's producer-ordered birth step, Core's `record_spawn` publication of a live unstamped `principal:null` followed by the actual managed spawn-reply principal is allowed once, with every other identity/liveness fact identical. The existing Core `effect` notification naming that exact spawn effect, `method:resource.spawn`, `outcome:observed`, ends this step: Core emits it after `record_spawn` upserts/principal/bridge publications and before returning the spawn reply. Its header indexes the GLOBAL Core notification `seq` within that Core `epoch`, not a per-connection counter or manager callback serial. Pi subscribes to this existing event. Resource facts are tagged with their actual SDK Core header, and stamp facts must precede the matching marker in the same epoch. RPC reply arrival does NOT mean earlier queued notes have run: pending launch/repair waits on the existing condition until the normal SDK note consumer processes that marker, bounded by the current command deadline. Deferred finish has the SAME wait BEFORE setup admission/claim or callback invocation. If only the marker is pending when its budget expires, finish returns starting/marker_pending with the record still waiting, not archived or partially attempted. A later finish can make its first callback attempt after marker processing; an already attempted partial callback is never replayed. No polling, input/spawn replay or fresh-snapshot workaround is used. Missing/uncorrelated/conflicting/old-epoch markers confer no authority; a core restart cannot restore an old origin. No Core reply field/API is added. No reverse, later, different-principal, parent-host or child-agent stamp exception exists. A removal even before the first positive child fact, unknown/non-live observation, departure-and-return, changed fact or evicted prefix refuses. Unrelated identified events confer no authority; missing history never becomes empty history. Active AND archived/completed origins observe disappearance/ambiguity/replacement and cannot revive even with identical current pins. No transcript/content, caller claims or input replay enters this journal. A separate private SDK-snapshot generation is pinned in the pre-spawn reservation. The existing SDK snapshot hook advances it synchronously before cache replacement (without acquiring the launch condition lock); an actual causal snapshot reload, even without a delivered missed event, permanently invalidates the old origin. Current SDK degraded/replacement state also refuses. Successful resynchronization never reconstructs provenance. Minimal private provenance survives only in that launch manager's bounded active/completed record. It is not a restore document, durable authority or credential. Lost/evicted/restarted records, old core/manager lifetime, snapshot/journal uncertainty, replaced/ambiguous endpoints and concurrent original/repair callbacks refuse; no inventory, environment, transcript or ordinary saved row reconstructs origin.

Only the original authenticated initiator or current owner can request repair. Internal `coordination.notice.repair {op,origin}` admits only actual-author-verified managed Pi, validates the retained original against the serialized current canonical endpoint/native pins, physical host/unique child and protected restart holds, then shares normal relation construction, cycle and quota fences. It records the **original agent parent**, never the repairing owner's workspace relation. A never-attempted original registration can be attested once. An attempted registration requires the exact original effective principal's protected operation fingerprint (including original optional A2 intent) and a definite allowlisted refusal; absent/evicted/mismatched/unknown/I/O/durability-unconfirmed results cannot authorize another registration. Known original success is inspected through its exact protected receipt, not replayed. Manager-local unknown/lost original registration remains inspection-only unless its exact receipt already exists.

Repair consumes its new operation before dispatch and never allocates another after an uncertain outcome. The existing SDK guarded-call primitive revalidates the retained record and complete certificate at the physical request-write cut, holding launch-condition then SDK-cache locks only through that sole write, never through the receipt wait. A lost witness before the write refuses with no write; an effect admitted before later loss may still complete. Known receipt evidence survives that later loss, but baseline setup is not attempted after continuity is lost. Authority is **valid at submission + the coordinator's current-cut validation**, not continuous through commit. Residual: a loss after the transport write may precede coordinator processing; a same-pin revival can pass that current-resource check, so the relation may still be recorded. An observed receipt remains observed, and an unknown write remains unknown—never rejected-before-effects. Origin is checked again after status reads and at the separate guarded baseline submission. This is not cross-layer cancellation or an atomic relation-plus-ARM promise. It creates **only the original relation and, if permitted, a current baseline** through existing notifier setup; at most one baseline attempt is made by this repair record. Current Off is never overridden, existing armed state is not rebaselined, and history is never replayed. Relation write and ARM are non-atomic: errors retain observed receipt/host/child facts separately from unknown baseline state. Repair never runs spawn, route/session initialization, input delivery, general resume/grants, `install_pair` or A2 permission reconstruction—even if the original refused request contained typed-pair intent. Repaired notices use the ordinary general gate and require explicit owner resume when closed. This does not change generic finish-launch, ordinary setup, pull or native-TUI contracts.

Callbacks, completed results and pending durable rows are bounded to 128 per launcher. Ended/removed/replaced
hosts retire outside the event thread; locators are deleted on retirement and completed setup. Startup cleanup
uses positive host facts or a connected **and synced** provider's authoritative absence; unknown inventory stays.
A bounded removal journal plus snapshot generations fences pre-reply admission; lost history requires a causal
read-only probe, never resurrection from a creation receipt. Callback loss on launcher restart is explicit and
never reconstructs/replays spawn or setup. Bounded, untrusted routing hints let repeated completion reach the
same handler after locator deletion in this dispatcher lifetime; ownership is rechecked every time. Deferred
finish does not reattest/replay the original protected launch-notice receipt as its new caller. Tier-1/terminal-
agents keeps its separate immediate declaration/route path. UI failure retains the observed host/result and
offers terminal recovery, not an apparent failed launch.
Pi RPC and tier-1 launch commands accept independent bounded `model` and `thinking` choices, passed as
Pi-native literal argv flags within the selected configured runtime. Results separate `configuration.requested`
from runtime-session `observed` facts, with partial/unconfirmed observations and matches/differs/unknown
comparisons; no native configuration or spawn is retried to force a match. Other runtimes explicitly report
these launch overrides as not supported yet. The first-trial idle-configure fallback and its non-atomicity,
flag qualification and current limits are in the [Pi launch-settings recipe](../recipes/pi-launch-settings.md).

**Explicit effect causality** (generic). On `resource.invoke`, a caller may supply `cause` and
`correlation` in root params or `args`; if either field appears in both, its JSON values must match or the call is
`invalid` before dispatch. The core lifts the fields into provider effect metadata and effect audits without
changing `args`, upgrading provenance or inferring anything from text/timing. Nested common metadata is checked
for type/byte/depth bounds BEFORE cloning/lifting it; malformed large/deep values are not copied into root params.
- `cause`: object with required string `kind`, `id`, `provenance`; for kind `entity`/`request`, string `endpoint` and
  `epoch` are required, and for `effect`, string `boot`. Qualifiers are checked for presence/type only, not resolved
  as evidence or authority. Unknown enums and extra bounded fields pass unchanged.
- Bounds: cause ≤ 4 KiB encoded, known strings (`kind`, `id`, `provenance`, `endpoint`, `epoch`, `boot`) are non-empty and ≤ 256 bytes,
  depth ≤ 64; `correlation` is a non-empty string ≤ 256 bytes. Known strings/correlation reject Unicode Cc controls and the pinned Unicode16 Cf format profile
  exactly as diagnostic labels do (same Rust/Python rule, independent of the Python host UCD version); extra bounded JSON remains opaque. Invalid types, missing required fields and excess
  bounds are `invalid`; provenance is preserved exactly, including unknown values. The outer wire's independent
  size/depth admission can reject first.

The core's `serde_json` encoding is authoritative for the byte bound. SDK checks are advisory pre-checks and may
differ by a few bytes near 4 KiB because of numeric representations; either refusal is an explicit error, never
silent acceptance. Extra fields remain opaque and are never coerced or numerically normalized to fit the bound.

- Root metadata is accepted only by `resource.spawn`/`kill`/`attach`/`invoke`/`forget`/`forget_cached`,
  `workspace.apply`/`workspace.revert`/`workspace.owner.bootstrap`, and `operational.register`/`operational.apply`. Other request methods,
  including `command.invoke`, `stream.*` and `view.publish`, reject explicit root fields with `invalid` rather
  than silently dropping them. Arbitrary command/payload args remain opaque (only resource.invoke has common
  causal op args). Attach records its effect audit link and forwards the explicit links plus full opener
  author/actor/effective principal/initiator/label to provider-bound stream.open (terminal or item channel).
  That transport context is not an incoming caller's root stream.* field or new authority; legacy absence stays unknown.
- Root `cause?` / `correlation?` are also recorded on `workspace.apply`/`workspace.revert` and
  `operational.register`/`operational.apply`: persisted with their existing audit and emitted on their existing
  entries/operational events. Operational metadata never enters workspace undo history. Prepare-time identity/proof
  revalidation retains these explicit fields; proofs do not infer or propagate causal links to later requests.
- Missing stays absent/unknown: no backfill, current-boot substitution, delivery inference or deduplication from
  caller references. Native effects keep their independent core effect ids and D10 outcomes. Links confer no rights.
  SDKs expose validated fields via Rust `EffectRequest.cause()`/`correlation()` (also attribution.causality), and
  Python `Effect.cause`/`correlation`; ordinary client calls pass the optional fields explicitly.

Spawn, kill and attach check declared capabilities and provider/resource availability before dispatch. Their default
deadline is 30000 ms, override 1–300000 ms. Expiry is `timeout` with an indeterminate outcome; connection or resource
loss while in flight is `unavailable` with an indeterminate outcome. Pre-dispatch unavailability is rejected.
Late replies are ignored; independent resource facts reconcile what happened. No effect is automatically resent.
A spawn reply describes creation. If that exact `(provider, instance, ref, incarnation)` is already published,
completion reuses its id/current facts instead of rolling a newer observation back to the creation snapshot
(for example, a very short program may already be finished). An unknown identity follows normal durable admission.

`resource.forget` releases a **finished** resource: the owning provider drops it backend-side (herdr-core
`terminal.rm`, which deletes the terminal record and its history in herdr-core; tmux already deleted the exited
pane; the fake drops it), then the core retires its id like a `resource.gone` (`resource.removed` event; ids are
never reused, including across restarts; views showing it show it gone). **It is irreversible**: it is a backend
effect, not a workspace transaction, so undo/revert cannot bring the resource or its output back. A live resource
is `invalid` (end it with `resource.kill` first); a provider without the `resource.forget` capability is
`unsupported`; `resource.invoke` with that op is refused. When to forget is policy: the bundled `retention`
extension forgets a finished resource 60 s after no layout shows it any more (so undoing a tab or pane close within
that grace shows it again and cancels the forget), and keeps the newest 64 never-shown finished resources. Without a policy, finished resources stay until the backend drops
them, counted against the 4096-per-provider admission bound.

Agent config options and commands use the generic path: `resource.invoke {resource, op: "agent.configure"|"agent.command",
args}`. The core checks only the declared capability; the agent resource's `data.agent.config` / `data.agent.commands`
(agent standard v0 section 6.3, provider-v0 section 6) say what this agent supports, and its adapter rejects anything
stale or undeclared before a native write. The bundled agents extension wraps them as `agents.config` (popup),
`agents.configure {id, value, rev?}` and `agents.command {name, text?}`; grants (Control) come later, so for now
any connected client may use them, as with every other agent op.
Optional config-choice `group` strings produce separate select rows without changing the original
resource/option/value/revision guards. Optional config `choice_status:"switchable_now"` is an explicit adapter
observation rendered on each choice; a choice's optional `status` overrides that default. The known
`not_usable_with_account` status is a positive current-binding restriction: bundled Settings shows that model as
read-only **Needs another account**, and `agents.configure` refuses it before invoking the resource. Native setter
guards remain authoritative for raw invokes. Model choices with `switchable_now` show **Can select**; declared
`applies_from:"next_turn"` shows **Next turn**. Absent/unknown statuses show **Access unreported**, never an inferred
restart/account requirement. Explicit v0 config without a model declaration shows **Model catalogue not reported**.
`value_label` preserves a read-only current value outside choices, and `omitted_choices` retains an exact visible
count. Native explanations and metadata-only account-reference counts are under collapsed Details; reference
equality is not authenticated identity, capacity or model entitlement. None of these hints authorizes a write.
Pi still uses only its running native availability snapshot: no full-catalogue seam, hidden launch or auth probe.

A provider may expose an optional, explicitly declared conditional-admission capability and bind its lifetime
into the existing agent `caps_rev` plus epoch/session guards. A client using that condition must preserve the
witnessed revision, never replace it with a later unconditional capability snapshot. Invalidating the condition
changes the provider revision before native admission; ordinary operations without that condition remain
available. This adds no core guard field, quota policy, retry or persistence. Codex's native included-usage
condition and bounded lifetime are specified in agent-v0; other providers do not emulate it.

Session usage in `data.agent.usage` (agent-v0 §2.3) may carry `at_ms` and `source`: the sample's observation
clock and native path, not live progress. The bundled generic agent pane renders “last observed” time/age at render,
source (unknown when absent), and “may update after the turn”, separately from observed Working/tool activity.
Zero token counts never establish inactivity; core does not synthesize counts or poll native stats.
`source`/`at_ms` are additive optional facts: older consumers ignore unfamiliar fields and retain their previous
counts/context/cost display without claiming freshness. Missing provenance and future unknown fields degrade gracefully.

Agent resources may also carry read-only `data.agent.usage_limits` observations (agent-v0 §2.3): native-scoped
limits with provenance and millisecond observation/reset times, not session token totals or inferred availability.
The core transports these provider facts unchanged; grouping and usage panels are extension/live-view policy.
Absent limits mean unknown, and unknown scope/source values degrade to displayable opaque labels.
Optional `data.agent.account_setup {id}` and switch-aware `data.agent.account.rev` are provider-declared facts
(agent-v0 §2.3), not a core credential store or login effect. Native saved-login controls use ordinary advertised
`agent.command` operations; the accounts extension owns group consent/claims and continuation policy. Unknown
setup or revision fields remain optional facts and never imply authenticated billing identity.

`resource.forget_cached` is a separate core-owned mechanism: it retires **unavailable cached facts only**, with
fresh durable identity bookkeeping and a `resource.removed` event. Available resources reject with `invalid`;
a reconnect that wins the race therefore cancels cached forgetting. No backend capability is required, no native
operation is dispatched, and the backend program/terminal is neither killed nor forgotten. Independent later
observations of the exact full identity reclaim the original resource id while its reservation survives.

The core keeps at most4096 reservations of at most2KiB encoded each (≤8MiB logical encoded records). The complete
identity and rN are stored in oldest-forgotten-first order with the existing `resources.json` active map/high-water,
using ONE existing atomic durable replacement. Reservations survive core restarts; oldest entries are evicted only
at the bound. An oversized hint is not retained but never refuses registration/forget. Eviction or a different
provider/instance/ref/incarnation produces a fresh monotonic rN inheriting no old identity. Native forget, native
inventory removals and replacement retirements NEVER create reservations, and invalidate any matching existing
hints in the SAME candidate/write even when no active facts remain. Authoritative/instance fast paths account for
reserved identities too: a definitely ended/replaced identity cannot reclaim its old rN after restart. Only cached-forget creates hints. A clean
write failure changes neither active mappings nor reservations; uncertain post-rename adoption updates both and
requires the existing durability confirmation, never replay. Reappearance consumes its hint only after actual
adoption. Old files without the optional reservations array load unchanged. A malformed/duplicate/oversized/active-colliding
optional cache is discarded WITH a persistent recovery notice; readable numeric rN values and the existing allocation
high-water remain reserved, so recovery cannot reuse old ids. Invalid-cache scanning visits every string token without
materializing objects (duplicate id fields cannot erase earlier values). If complete enumeration cannot be proved,
fresh allocation is refused instead of guessing a lower high-water; `fresh_allocation:false` reports this. Healthy
active mappings and safe-mode/read-only startup
remain available. Startup does not rewrite the original; the next successful identity write confirms the recovered
state/notice. Whole identity-file syntax/I/O failure remains strict: no unseen high-water is guessed.
`workspace.snapshot.identity_reservations` reports count, encoded bytes, limits, actual file-backed `persistent`,
`durability_confirmed` and `recovery_notice` (not private RSS). This is identity bookkeeping only: no pause, membership,
grants, mail or execution state is inferred/changed. Extensions still own restart-held/paused policy.
The Python SDK keeps non-collection snapshot fields in `Extension.snapshot_header` (excluding entries, resources,
providers and live content). Reload replaces it, including unknown fields; it is snapshot evidence, not live counters.
An extension can project reported capacity without another full snapshot RPC or hardcoded core limits.

This is not a fallback for native `resource.forget`; older cores
reject the distinct unknown method rather than accidentally executing a native effect.

The retention extension uses this mechanism only on an observed end: an unavailable agent whose host (bridge)
terminal has finished, or was removed after retention saw it, cannot reconnect and is retired at once. A host not
reported yet (an inventory still syncing after a restart) is not evidence. Time alone retires nothing: an agent
that disconnected for unknown reasons stays visible as unknown until it reconnects or a user explicitly forgets
it (`agents.forget`). It does not expire unavailable live terminals.
Disconnected runtime providers are then reaped when their last identity/resource/pending fact is gone. Retention
also prunes unreferenced orphan bridge fallback declarations; the agents extension prunes its own orphan panels
and their derived content. Layout-referenced views and user-owned panels stay intact. Disabling these extensions
disables the policy; core registry/facts/workspace byte and count limits remain the mechanical backstop.

Published resources include `provider`, `instance`, `incarnation`, `available`, `stale`, and opaque kind-specific
`data` (object, at most 64 KiB); `adapter` and `backend_ref` remain for compatibility. Unknown kinds stay opaque.
Attach/resize dimensions are 1–9999. Unavailable views show that state and reattach when availability returns.

Streams push `stream.data {stream, data}` (base64) and `stream.closed {stream, reason}` (reason is an object
with a `reason` string). Input is handled in order; one input message may contain at most 64 KiB of decoded bytes.
A full bounded input queue returns `overloaded` without dispatching that input. A rejected input notification
produces `stream.error {stream, error, outcome: "rejected"}` instead; it is never replayed.

**Terminal engines** (Rust TUI; client mechanism). The emulator that draws terminal panes is a built-in engine
chosen by `doc/settings/tui.terminal_engine` (Settings > Interface): `libghostty` (Ghostty's libghostty-vt; the
default since its independent audit cleared pin 9ad3c422) or `vt100` (always available, the fallback). Both keep exactly `scrollback_lines` of history and number
history rows so a selection or search match keeps naming its line while older rows are dropped; a row number never
names another row's text (after a resize, a cleared history, a reset or a screen switch, rows get new numbers and
a selection is dropped). Changing it switches open panes, which start a
fresh emulator and repaint from the backend's attach history. An engine that can't be selected or fails to start
(or reports a failure) is replaced by vt100 for that pane, and the status line says which and why, once per
reason. A fault inside a native engine that crashes the process can't be caught this way: native engines keep
their FFI defensive instead (no panics across it, bounded inputs). Engines answer no terminal queries: the
backend already does. Every engine passes the shared engine conformance suite's baseline; richer fidelity
(grapheme clusters, OSC 8, strikethrough, ...) is declared per engine.

**Program effects beyond drawing.** A client's emulator passes these on to the user's terminal, after parsing
and never mid-frame: clipboard writes (OSC 52 with base64 data, at most 1 MiB), bells (BEL, at most one per chunk;
a bell in a pane that isn't focused also shows "bell in <pane>"), and desktop notifications (OSC 9, except ConEmu
progress `9;4`, and OSC 777 `notify`). Clipboard reads (OSC 52 `?`) are never answered. Output that arrives before the
attach reply (the backend's history repaint) runs none of these, so reattaching never copies or rings again.
The focused terminal's cursor shape (DECSCUSR) is sent on change and reset when focus leaves a terminal and on
exit. Dim text (SGR 2) is drawn. A terminal pane's name is the view `title`, else the resource `name`, else the
`title` its program set (OSC 0/2, as the backend reports it), else its command. The Rust TUI does all of this; the
OpenTUI trial client does not yet.

**Reading a terminal's history** (Rust TUI; client mechanism, no protocol). A left drag in a terminal pane selects
text (a double click a word, where paths and URLs stay whole; a triple click the line, joined across wraps); with
`doc/settings/tui.copy_on_select` (default on) the selection is copied through the user's terminal (OSC 52) and the
status line says what was sent. A program that asked for the mouse gets plain presses; Alt or Ctrl takes them
back for selecting. The selection stays on its text while output scrolls; a key typed into the pane or a click
clears it. `client.copy` with no `text` copies the focused terminal's selection. **`client.scroll`**
(`{action?: "search"}`) enters scroll mode for the focused terminal: arrows or j/k a line, PgUp/PgDn (b/f, Space) a
page, g/G (Home/End) the oldest or newest line, `/` searches the kept history (case-insensitive, within a row; each
change shows the nearest match at or above the view), `n` goes to the next match up and `N` down, with
`/query  2 of 5  n/N` in the status line; `y` copies the selection; Esc or q returns to the live screen; the prefix
key always leaves it. The panes extension binds `[` (as tmux's and screen's copy mode).
`doc/settings/tui.scrollback_lines` sets the history kept per pane and requested on attach (default 2000, bounded
to 100-20000; about 6 MB per 1000 lines at 200 columns); panes opened or reattached after a change use it.

Clients paste like terminals: wrapped in bracketed-paste markers (`ESC[200~` … `ESC[201~`) when the program in the
pane enabled bracketed paste (DECSET 2004, tracked by the client's emulator), raw otherwise; markers inside the
pasted text are removed so a paste can't end its bracket early. The Rust TUI sends a paste over 64 KiB as ordered
`stream.input` requests of at most 64 KiB, the markers once around the whole paste, each request answered before
the next. A chunk refused with `overloaded` had no effect and is offered again (for up to 30 s); any other error
stops the paste with a message saying how many of its bytes were sent, and nothing more is sent or resent. If the
stream ends meanwhile (a slow viewer's gap ends a stream; the TUI reattaches), the chunk refused with `not_found` or
`unavailable` had no effect and is sent on the view's new stream, continuing from there; chunks already accepted
are never sent again. `dispatched` means core-queue acceptance, not native consumption: a later provider/native
input close can leave those bytes indeterminate. vqro-tmux drains queued input until ordered close (bounded 30 s),
while vqro-herdr/Python input can end with the output path; there is no generic post-gap delivery promise
(provider-v0 9.5). Keys
typed meanwhile queue behind the paste. The largest paste is **4 MiB** (after markers); a larger one is refused
whole with a message and nothing is sent. Providers must accept any 64 KiB input message: vqro-tmux splits it into
`send-keys -H` commands of at most 2 KiB (tmux's command parser fails above about 8 000 arguments) and writes input
from its own task, so a long paste never stops it draining the pane's output.

Terminal input/output buffers are byte-bounded (256 KiB per direction per stream). Each connection has separate
outbound byte budgets: 1 MiB for stream data, 4 MiB for replies, events and other control messages. Small messages
have a 64-byte accounting floor to bound queue metadata too. Permits stay charged through the socket write.
Provider ingress credit and queue admission must use the same negotiated unit: a full legal credit window must fit
in the receiver's charged byte capacity, independently of payload fragmentation. Providers advertise support with
`limits.stream_credit_min_bytes:64` at registration; the core returns the selected minimum (1 or 64) in granted
limits and `stream.open`. In floor mode each nonempty frame costs `max(decoded_bytes,64)` credit units; offsets
still count decoded bytes, and `stream.credit.bytes` returns those charged units only after releasing the ingress
queue lease and accepting data downstream. Windows smaller than 64 select minimum 1. Older cores omit this field;
new SDKs then use decoded-byte credit. Older providers omit it; the new core then charges their ingress queue in
exact decoded bytes (no per-frame byte floor), retaining an independent **4096 queued-frame cap** (256 KiB / 64),
plus at most one dequeued frame. Pathological tiny-frame legacy traffic may still reach that metadata bound and
close `slow_consumer`; an ordinary short snapshot tail does not spuriously exceed the byte budget. No buffer,
window or timeout is raised. These rules apply equally to terminal and item streams.

Uncredited, repeatable nonterminal `stream.error` records use a **separate 1 MiB aggregate budget per provider
connection**, shared by all its live and draining streams, charged by `max(encoded_error_bytes,64)`. They never
occupy the credited data queue. One legal full data window and one maximum-sized error therefore fit independently
when the error budget is otherwise free; other streams' pending errors can exhaust that shared headroom, which
honestly closes the affected stream `slow_consumer`. Error traffic cannot borrow data capacity. Terminal gap/closed
markers retain their separate one-shot slot and existing provider-wide **4 MiB terminal-control budget**.

Memory bounds here are admitted encoded/payload bytes and item counts, **not RSS** (JSON trees, per-stream queue structures, allocator overhead
and framing copies are additional). Per stream, input and credited output remain 256 KiB each; one stream may use
up to the entire shared 1 MiB error allowance, but **all streams of one provider connection together still use at
most 1 MiB and 16384 queued/in-hand error items**, not 1 MiB multiplied by stream count. The maximum individual error
is bounded by the existing 1 MiB provider wire-record limit. Terminal marker charges across that connection remain
at most 4 MiB. Thus for N retained live/draining stream buffers the stream payload/charge allowance is at most
`N × 512 KiB + 1 MiB errors + 4 MiB terminal markers`; RPC framing/control/data budgets are separate. Configured
live-stream maxima are 512 terminal plus 8192 item streams; this is not a claim that closing forwarders count as
live slots or that a global RSS cap follows. Across P provider connections the **new error allowance alone** is
at most P MiB / P × 16384 items, where P counts **all retained connection-generation budgets**, including retiring
ones. The 1024 limit bounds current provider registry names, not retiring connections. Retirement/disconnect closes
the old semaphore to new admission; held permits remain charged until forwarders consume/drop their queued and
in-hand errors. Route termination wakes those forwarders; no synchronous reclamation or churn-independent global
1024-budget/RSS bound is claimed. Error notes are asynchronous, not position barriers relative to data; callbacks
observe received wire order. Before any end, the forwarder closes error admission and drains all accepted errors,
including an error arriving after the control branch was polled but before data EOF wins. A normal end also
carries an internal prerequisite on the RPC control FIFO: a nonblocking empty barrier is admitted after those error
notifications, and the writer drains through that barrier before writing the end from its data FIFO. It cannot
rely on biased polling of two queues. The barrier is a finite already-admitted prefix (later controls cannot extend
it), spends the existing control budget, and never makes the forwarder await socket flushing. Failure to admit the
control barrier disconnects the connection; an unread viewer still has bounded queues and ordinary cancellable
writer I/O. Downstream connection failure/overflow remains explicit, not a complete-delivery promise.
Control has priority over queued stream data; an in-flight JSON line must finish before control can overtake it.
These are payload/queue bounds, not a promise about allocator overhead, operating-system socket buffers or latency.
The herdr adapter also bounds its frame queues (1 MiB outbound, 32 MiB inbound; individual frames at most 16 MiB).

**Item streams** (agent-v0 §4): `resource.attach {resource, items: {after?: {epoch, seq}}}` needs the provider's
`items.stream` capability and no dimensions. The stream carries UTF-8 JSON Lines (a line may span `stream.data`
frames); the core does not parse them. The reply adds `epoch` and `initial: continue` (records start at `after.seq + 1`)
or `reset` (an in-stream snapshot, then records after its cut). Credit, window, closure and gap rules are the
terminal stream's. A gap reason `retention` means the viewer fell out of the adapter's journal: reattach with
`after`. Item streams have their own per-provider budget (`limits.max_item_streams`, at least agents × viewers),
separate from terminal streams, and stream opens do not count against the provider's effect in-flight limit.
Agent tool items may carry optional `seen_ms` (agent-v0 §4): the bridge's first live tool-call observation clock,
not a native runtime timestamp or execution evidence. Clients must keep that provenance distinct (`seen`, dim),
never substitute it for native start/end timestamps or derive elapsed time from it. Restored items do not acquire
an observation clock on attach/replay. The core transports this field opaquely, without interpreting tool timing.

Viewers: the Rust SDK's `provider_client::items::ItemView` and the Python SDK's `vqro_items.ItemView` with
`Extension.attach_items` (stream notes reach a sink on the reader thread, outside the event queue, and data that
outruns its attach reply is held briefly); the gate holds both to the runtime's digests.

When a viewer cannot keep up, its affected stream closes with `reason: {reason: "slow_consumer"}`. All streams of a
connection share one stream-data budget, so a viewer that stops reading loses every stream that writes while the
budget is full (often all of them at once, as agent-v0 §4 allows); a stream with nothing to send keeps working.
The viewer reattaches each closed stream (item streams from their last applied `{epoch, seq}`). Queued data for
that stream may be discarded; closure is an explicit gap, not a complete-output claim. Other connections
continue. A normal backend closure follows accepted output in order; if its closing marker cannot fit, it becomes
`slow_consumer` rather than silently dropping final output. Control queue overflow disconnects the connection:
reconnect and recover events using the epoch cursor/snapshot mechanism, never resend input.

Late attachment completion after viewer disconnect is closed before registration. Idle output tasks select
viewer shutdown without waiting for backend bytes. TUI early-attach buffers have a 256 KiB per-stream / 1 MiB
total bound with a 64-byte chunk floor; overflow closes that stream and schedules a fresh repaint. Incoming
drains are batched to keep key handling reachable under sustained traffic.

After a gap, discard the old VT parser state and attach again with backend history for a fresh repaint; do not
concatenate partial escape sequences across streams. The TUI retries closed live views after a paced one-second
retry, without requiring a new resource event. It also handles `stream.gap {stream, reason}` from future producers
by closing the old stream and reattaching. Provider-side `stream.credit` counts negotiated ingress charge units
for decoded bytes accepted into the bounded core writer queue, not an unbounded enqueue or a claim that the viewer
parsed bytes. SDK backend-consumption callbacks still report decoded payload bytes, not the metadata floor. Data precedes ordered
gap/closed markers; wrong offsets or exceeded credit close that stream. `stream.error` reports asynchronous input
rejection and does not close output. Native herdr CREDIT follows the same consumption boundary. Viewer credit is
still not negotiated; slow viewers use explicit closure/repaint rather than simulated end-to-end acknowledgement.

Resource ids (`r1`, ...) are vqro's and stay stable across core restarts while the backend keeps the resource.

The shared native herdr adapter also caps native pending calls at 1024. Effect deadlines retire cancelled reply
senders within 100 ms; cancelled commands still queued before native dispatch are skipped. Late attachment
responses retain only bounded cleanup tokens so their returned channel is explicitly closed. At 1024 such tokens
the native connection is closed/recovered, never replayed. Hello and initial subscription each have a five-second
startup deadline; hello framing is capped at 1 MiB. These are distinct from the frontend pending-call limit.

The native herdr adapter reconciles a finished `terminal.kill` reply into resource facts even when no finished
event arrives with an attachment open. It retains unknown exit codes as null and does not replace newer-incarnation
records with an old reply. Its `events.subscribe` DATA is an incremental **NDJSON byte stream**, not one JSON
object per frame. Coalesced and split records are decoded with a 16 MiB unfinished-record bound; malformed/oversized
records close/recover the native link rather than silently discarding observations. Subscribe/`missed` snapshot
sequence cutoffs suppress queued older events. Exact per-frame payload-byte CREDIT follows a FIFO consumer barrier:
the native core acknowledges after applying facts, and `vqro-herdr` after its bounded publisher accepts prior facts.
Bounded partial-record acceptance also returns credit, avoiding a record-larger-than-window deadlock. Credit waiting
is off the native session loop. Finite-window evidence is `tests/herdr_event_credit.rs`; the separate real private
load/pruning/forget/no-reconnect regression is `tests/e2e_herdr_drift.py`. No polling reconciler or effect replay.

## Commands

| Method | Params | Result |
|---|---|---|
| `command.register` | `name`, `title?`, `input?` (nonblank prompt, at most 256 UTF-8 bytes), optional discovery `description?`, `args_schema?`, `examples?`, `careful?` and execution hint `execution?:{script?:bool}` (below) | the **lean** command (`name`, `title`, `owner`, `available`, optional `input`, `execution`); `vqro.*` is reserved for the core |
| `command.list` | omitted/null/empty for legacy inventory; opt-in `{paged:true, name?, extension?, prefix?, text?, after?, limit?, summary?}` (below) | legacy `commands` (lean rows); paged `commands`, `total`, `next_after` |
| `command.invoke` | `name`, `args?`, `deadline_ms?`, `owner?` (expected registry owner), `interaction?:"script"|"interactive"`, `invocation?` (proof), `on_behalf_of?` (target principal) | whatever the owner returns; closing owners can be unavailable/disconnected, removed names are `not_found` |

Built-in, non-replaceable commands (recovery surface, D15): `vqro.layout.reset`, `vqro.revert`
(default: latest transaction for the presser's effective connection-known principal), `vqro.safe_mode`, `vqro.extension.disable|enable|restart`, and
`vqro.shutdown` (implemented: the same ordered stop and accepted-reply flush as `core.shutdown`, including safe mode).
Everything opinionated is an extension (D17).

Command registrations belong to the registering connection, not just its author string. A replacement connection
with the same extension identity may re-register a command; closing the old connection does not disable or reroute
the replacement's command. Commands left registered only by the closing connection are **removed**, not retained
as historical names. The existing `command {name, available:false, ...}` event withdraws the row; clients remove it
from live caches. Built-in core commands remain. The live registry is bounded to 1 MiB of encoded lean rows/separators
plus the encoded optional metadata objects (zero charge when absent), including names/titles/input prompts/owners
and built-ins. A single oversized row is `too_large`; aggregate pressure is `overloaded` without changing registration.
Each registering owner also has a **64 KiB** total encoded optional-metadata bound across its commands. A verified
extension shares this cap across its connections (`ext:<backing>` ownership); ordinary client authors have the same
per-author bound. Exceeding that cap returns `too_large` naming the rejected command. Same-name replacement releases
its old global/owner charge before admission; disconnect frees the removed command and its metadata.

`input` is optional command metadata, included in snapshots and command events as well as registration/list
replies. It hints that a human should supply inline arguments; it is not an invocation schema or core-side
required-argument check. Omitted/null means no hint; clients ignore unknown hint representations. The TUI palette
stages `name ` on Enter when a hinted command has no inline arguments, and shows the prompt in the palette.
Tab stages the same input; Enter with arguments invokes as before (JSON object or plain `text`). Commands without
an input hint keep their existing Enter/menu behaviour. Extensions should not hint commands whose arguments are
optional, contextual, or obtained through their existing no-argument popup/picker.

### Optional command documentation and paged discovery

Extension-authored metadata is **descriptive**, not a competing argument validator:

- `description`: string, at most **2048 UTF-8 bytes**.
- `careful`: optional extension-authored impact warning, at most **512 UTF-8 bytes**. It is documentation,
  not core risk classification, authorization, confirmation or an execution control.
- `args_schema`: JSON Schema **object**, at most **8 KiB encoded JSON**, at most **16 nested containers**.
  Schema keywords and dialects remain opaque; authors may identify a dialect with `$schema`. Core never resolves
  references, fetches a schema URL, executes examples or applies schemas to `command.invoke` arguments.
- `examples`: array of at most **8** `{args: object, description?: string}` rows, at most **8 KiB encoded JSON**
  combined, at most **16 nested containers**. Each example description is at most **256 UTF-8 bytes**.
  Examples are JSON argument objects, not shell command strings.

Omitted/null metadata is absent. Re-registering a command replaces its metadata, so omission clears old fields.
Representation errors are `invalid`; size/depth/count bounds are `too_large`, before any registry change. This
metadata is retained only in the command registry: it is **not** in snapshots, command events, registration replies
or legacy `command.list` rows. Only opted-in detailed pages serve it out. Old extensions need not provide it; old
clients keep their existing row shape. Older cores ignore the added registration fields. Python's
`Extension.command(name, title, input=None, *, description=None, args_schema=None, examples=None, execution=None, careful=None)` exposes the same
optional fields without changing existing decorator calls.

With `paged:true`, filters combine with AND:

- `name`: exact case-sensitive command name; `prefix`: case-sensitive name prefix.
- `extension`: exact registering extension, resolving public/backing/alias names through the extension-name index.
  It matches verified `ext:<backing>` ownership, **not** a command-name prefix or a client's claimed label.
  Core/ordinary client commands can be discovered without this filter; returned `owner` remains actual attribution.
- `text`: case-insensitive literal substring in name, title or description, even when summary output hides description.
- `after`: exclusive command-name cursor. Results are ordered lexically by name; `limit` is **1..100**, default **20**.
- `summary`: default **true** (lean rows). **false** adds any declared description/schema/examples/careful; it never hides
  existing owner, availability or input facts.

Search filters `extension`/`prefix`/`text` are at most **256 UTF-8 bytes** each. Exact `name` and `after` are at most
**32 KiB** each: legacy registration does not limit names to 256 bytes, so a returned name must remain a usable
cursor. Supplying discovery options without `paged:true`, wrong types or out-of-range limits returns `invalid`.

A paged result is `{commands:[...], total, next_after:null|string}`. `total` counts all matching live rows **before**
the cursor. `next_after` is the last included name when more matching rows remain; pass it back with the same filters.
The result JSON is bounded to **32 KiB** (excluding the JSON-RPC wrapper), counting escaped strings, separators and
the cursor. The page can stop before `limit` to fit that byte bound. If its first row cannot fit, discovery returns
`too_large`, never a truncated row, silent omission or a non-advancing cursor; try summary output/narrower filters.
This is a live inventory, not a snapshot lease: registrations/removals between pages can change results. Restart
from the first page for a fresh observation; there is no automatic multi-page walk. Each observation captures
immutable declaration references, availability and the name index under the core lock; filtering and page encoding
run after release. Admission computes declaration byte charges once and uses cached charges/per-owner totals
inside the serialized registration check.

`vqro commands` requests one summary page; `--extension`, `--prefix`, `--text`, `--after`, `--limit`, and `--details`
select the same public primitive. `vqro help <command>` requests one exact detailed row without invoking it, and
prints summary, owner/availability, optional description/schema/examples and an argument-vector usage hint as
bounded JSON. Missing schema/examples mean **not declared**, not "no arguments". Both CLI paths refuse a core
reply without paging markers rather than claiming an older core applied filters. CLI output is compact JSON, at
most **32 KiB including its final newline**, checked **after** terminal-safe escaping; oversized output fails before
printing. Discovery JSON escapes the pinned Unicode Cc/Cf profile (`limits::text_controls`) and U+2028/U+2029;
non-BMP controls use JSON UTF-16 surrogate escapes and round-trip unchanged. Returned CLI error messages, including
dynamic command names, use the same control escaping. Shell quoting is separate:
pass serialized JSON as one argument using the caller's shell rules, or use a subprocess argument-vector API.
`vqro --help` remains the offline CLI overview. Discovery never starts a core or invokes an effect.

`vqro help <command> --text` opts into three short lines: purpose (description, otherwise title), named
arguments from the authored schema's `properties`, and **one** example as a literal JSON argv array. It
adds at most one `Careful:` line when that metadata is declared/nonblank. Missing argument/example metadata
says **not declared**, never "no arguments". It does not infer required arguments or validate schemas.
Purposes over 256 UTF-8 bytes, more than 12 names, names over 64 UTF-8 bytes and examples over 1024 escaped bytes are
explicitly marked for full JSON help, not expanded into verbose output or replaced with guessed examples.
Author text/control characters are escaped without creating extra physical lines. The final escaped output
is checked against the same 32 KiB bound **before** printing. Ordinary `help` remains bounded JSON and
retains complete schema/examples plus optional `careful`; no example/next is executed by either mode.

`vqro.revert` accepts an omitted `txn` for default/latest selection. A supplied target must be an unsigned JSON
integer; strings, floats, booleans, objects and explicit null are `invalid` before any undo selection or mutation,
never silently treated as latest.

### Atomic command-owner precondition

`hello.provides` includes `ability/vqro.command-owner@1` when supported. Optional `command.invoke.owner` is an
opaque expected registration owner (1–256 UTF-8 bytes, exactly as observed in `command.list`). The core compares
it with the registration it actually selects **in the dispatch selection lock**, not during earlier discovery.
A mismatch returns `conflict` / `outcome:rejected` without forwarding. Core built-ins have immutable owner `core`.
Omitting it preserves ordinary invocation. Python `Extension.invoke(name, args, owner=...)` checks this ability
first and refuses `unsupported` on an older core, rather than trusting a core that would ignore the new field.
The owner precondition is not principal delegation, does not grant authority and does not resend a rejected call.

### Explicit command interaction (provisional)

`hello.provides` and D29 dependency facts positively advertise `ability/vqro.command-interaction@1`.
`command.register.execution:{script:true}` is an optional handler-authored hint that it handles required
script choices explicitly. It is **not an admission requirement**: absence, `{}`, `script:false` and `script:true`
all permit the same command dispatch. There is no strict invocation variant. This hint does not promise no
effects, dry run, authorization, argument validity or native success. Unknown execution fields are ignored.
The bounded boolean uses the existing registry/metadata budgets and is included in lean discovery, snapshots
and events; descriptive schema/example metadata remains detailed-only. Re-registration replaces the hint,
just like other declaration fields.

`command.invoke.interaction` is an explicit control, independent of TTY, principal and `args.context.layout`.
Omitted/`interactive` preserves ordinary UI behavior; `script` passes script context to **every** handler,
including undeclared handlers, without a qualification check. The independent atomic `owner` precondition
is unchanged. A live nested invocation proof carries script context, including when a legacy nested request
explicitly says `interactive`; that request still dispatches, without a downgrade rejection. This is a
cooperative callback control, not a sandbox: detached work does not inherit callback controls or authority.

The Python SDK forwards the core callback control through nested `command.invoke` calls, exposes
`Extension.script_mode()` (never inferred from args), and permits an explicit
`Extension.invoke(name,args,interaction="script")`. Neither path gates dispatch on a core ability or a
handler declaration. Older cores may ignore script context; successful registration does not prove support.
Outbound script calls still refuse returned popup requests, including explicit `Extension.invoke`, raw SDK
calls, inherited nested calls and reader-thread result hooks; interactive calls retain the original result.
`Extension.refuse(message,
next_text,argv=...,kind=...,**details)` is for **proven pre-effect refusals only** and returns ordinary
`VqroError.data` with `kind`, `outcome:"rejected"`, and `next:{text,argv?}`; `argv` is a literal string array,
not shell source. Effects already dispatched retain their original classification/receipts. An unexpected
popup result after script dispatch is the generic chooser-request refusal point, for declared and
undeclared handlers alike: core, SDK and CLI return `unsupported`/`indeterminate`, retaining the original
result and `data.next`. The core's source-local refusal is bounded to 32 KiB: if the original result or
its wrapped depth cannot fit, it omits `result`, marks `incomplete:true`, and keeps a bounded
`result_summary` (popup requested, original encoded size and bounded delivery/outcome/state strings),
`unsupported`/`indeterminate` and the no-resend next action. It never relies on a larger transport cap.
These fences never open the requested picker, wait for an answer, reinterpret earlier work
as a clean rejection, or retry it. A handler may already have published view content or performed effects;
this mechanism cannot undo that work. Script-aware handlers should refuse before their own choice-dependent
effects, with their existing explicit next action.

`vqro run` and `vqro call command.invoke` explicitly select script interaction, regardless of redirected
stdin/stdout. Every command runs without script qualification or positive core-ability admission; only a
required chooser request is refused. The explicitly named `--legacy-interaction` path retains interactive
chooser results; explicitly supplied `interaction:"script"` still selects script handling with that flag.
Other raw `call` methods remain ordinary recovery/diagnostic primitives, not guarded workflows.
Script hello waits for connection liveness without a deadline or progress stderr line.
Legacy/raw discovery paths retain their one best-effort progress notice while waiting.

Successful command JSON is unchanged. A failing CLI invocation prints one bounded, control-escaped message
line and exactly one `next: …` line; next is **display-only, never executed**. A literal argv, when supplied,
is shown as a JSON array for use with an argument-vector API, not as guessed shell quoting. `run --json`
prints one `{error:{code,message,data}}` object to stderr, nonzero exit and empty stdout. Original structured
data is retained within the 32 KiB output bound; oversized errors explicitly mark `incomplete` without
inventing a clean rejection. Parser/legacy errors supply a safe help action. An indeterminate or partial
effect's next action is `inspect the original delivery; do not resend.`; no automatic resend is added.

### Extension-owned impact guardrails

Risk and impact remain extension policy, not core schema inference. Script-aware pilots use the same
bounded observed-scope impact in a pre-effect script refusal (`data.impact`, alongside `next`) and their
interactive confirmation. Safe Cancel is the first action and is explicitly selected through the existing
`client.popup.reveal` mechanism, including when a popup is reused; no new client primitive is added.

- `pi.new` refuses required runtime/account choices before chooser publication, policy cursor writes or
  spawn. Layout context never overrides script interaction. Known provider conflicts keep the exact
  alternative while saying nothing launched; ordinary interactive errors keep their inline wording.
  A Helpers placement failure **after** observed spawn instead returns the original outcome/host/agent,
  `membership` evidence, `state:"indeterminate"` and one read-only `next` action, never a recovery popup
  or pre-effect rejection. Interactive recovery popups remain unchanged. Deferred Pi launches name the
  script-aware `agents.finish_launch` → owner-fenced `pi.finish_launch` chain; it finishes only the
  already-spawned host. Cached interactive popup requests are omitted on script receipt reads, never
  replayed. Other launchers' finish handlers retain their own interaction behavior.
- `agents.send` requires an explicit mode in script interaction (`auto` is explicit). Auto starts when
  evidenced idle; otherwise it selects only a declared native `settle` mode. If neither is available or
  capabilities are unknown, scripts refuse with a next action before local admission rather than leave
  an unsent entry requiring a human choice. The same check runs in composer preflight before its initial
  admission. Ordinary interactive Auto still retains its one local inline-choice row, with no popup or
  automatic later send. Script `agents.send` caps_rev mismatches still refuse before publication/native send.
  Agent/script guidance recommends explicit `mode:"auto"`; omitted script mode remains a refusal.
  A synchronous definite literal-send rejection (`outcome:"rejected"`) for a script or uniquely bound agent
  caller removes only its still-unadmitted tentative local record: the caller receives the refusal/next action,
  not a recipient Failed/Send again row. A kind or `sent:false` alone never proves rejection. Owner-typed
  composer rows, command reports and any admitted/uncertain attempt retain their existing evidence.
  A rejection label conflicting with a dispatched/unknown/native-request receipt or prior correlation is
  reported as indeterminate, retaining the delivery and producer claim with a do-not-resend next action;
  it cannot erase an attempt or recommend another send. No sender outbox, delivery deduplication or
  automatic retry is added.
- `tabs.close` distinguishes removing a tab, stopping its unshared live programs, and opening a replacement
  shell for a last tab. Scripts preserve main's chooser-free behavior: an idle-shell default close may stop
  it and open a replacement; `keep:true` keeps programs running but still replaces a last tab; explicit
  `stop:true` retains its existing action. Only a busy-program choice that main would ask refuses before
  effects. These successful script calls are not dry runs. Interactive default closes still disclose every
  intended stop (including idle shells) and last-tab replacement before confirmation, with safe Cancel.
  The same observed layout version fences the confirmation and script alternative; a moved/replaced
  selection refuses instead of closing a different tab.
- `workspaces.add` reuses the current Git-worktree membership check before mkdir/list mutation. Its
  structured duplicate refusal points to `workspaces.open`, explicitly disclosing focus change
  and a shell if tabs are missing. A failed list write after an observed mkdir is indeterminate, with the
  created-directory evidence retained, never a clean pre-effect rejection or an automatic filesystem undo.
- `workspaces.remove` reuses the existing owned-layout plan: remaining listed owners keep their layouts.
  Generic interaction replaces rendering-profile inference. Broader worktree removal supplies the same
  impact/guard in script refusal and UI confirmation; Cancel is explicitly revealed. The ordinary next
  action is `only_this:true`: unregister this listing while retaining every layout/view/program and focus.
  Existing `confirm:true` remains an explicit broader action, but scripts must also supply the exact
  observed `_remove_guard`; a bare confirmation cannot bypass fresh scope checks. Simple owned-layout
  removal semantics are otherwise unchanged; no second ownership planner is introduced.
- `agents.restart` reports the observed selected scope as a **request** for guarded stop/resume, not a promise
  every selected agent will qualify. Script refusal precedes restart reservations/jobs; interactive Cancel
  remains visible beside the existing action, with current model/account and safety details preserved.
  Authorization, native idle checks, revocable consent, protected continuity and no replay are unchanged.

There is no universal `--yes` or permission implied by an impact report. Effects already sent remain
partial/indeterminate as reported, never relabelled into a clean rejection. Other raw primitives remain
recovery mechanisms rather than guarded workflows.

### Command attribution and undo (D24)

A forwarded command receives flat `command.invoke {name,args,caller,author,actor,principal,initiator,label,invocation,interaction,deadline_ms?}`.
Hello may include diagnostic-only `{diagnostic:{connection:<u64>}}`. Forwarded callbacks may include
`diagnostic:{connection:<u64>,request:<bounded label>,ts_unix_ms:<u64>}` for the invoking core request;
`request` is numeric text or a bounded hash for a string wire id, never its raw contents. Python
`Extension.command_diagnostic()` returns only that bounded envelope metadata, not anything from `args`.
These optional locators are not invocation proofs, identity or authority. Older peers ignore/omit them.
The optional `deadline_ms` is the remaining callback budget in whole milliseconds at forwarding time, already
limited by the command's own expiry and every ancestor's expiry (zero means no whole millisecond remains).
It is an observation, not an extension of the proof's lifetime; transport/scheduling consumes budget too.
Older clients/SDKs ignore unknown fields and older cores may omit it. The Python SDK's
`Extension.command_deadline()` returns a local monotonic deadline anchored at request receipt, or `None`
when omitted or outside that callback. An explicit `command_deadline(default_ms=30000)` assumes the documented
older-core default when omitted, still anchored at receipt rather than after slow callback work; it cannot know an
older core's custom/ancestor deadline. Event callbacks and detached threads do not inherit it.
Python SDK request-slot and send-lock admission plus RPC reply waits share the remaining callback budget.
The budget is revalidated after lock contention and immediately before a write; the wire deadline is reclamped
at send admission. A dedicated send lock serializes writes; the pending/reply-table lock is never held across
socket I/O, and each pending entry is registered **before** its write so an early reply is not lost. An admitted
write itself is outside the cancellation guarantee and can still stall, but cannot block lookup/delivery of an
already-arrived reply for another request. Without an observed receipt, a begun write's failure/expiry is
indeterminate and never replayed. The shared reader socket's timeout is not changed. Nested `command.invoke` and resource effects
receive `deadline_ms` no greater than that remaining budget or their own requested deadline. Expired callbacks
send no new requests. `Vqro.budget(local_deadline, cancel=event?)` can further shorten a thread's RPC scope (and
cancel requests not yet sent), never extend its proof; detached work inherits neither budget nor authority.
A sent effect cut short remains indeterminate and is never automatically replayed. A reply already received
remains evidence even if worker scheduling consumes the last budget before it is examined.
`caller`/`author` identify its immediate actual invoking connection; `actor` is that connection's known principal,
`principal` its effective principal, and `initiator` its original logical invoker. `label` is diagnostic only;
`invocation` is an opaque live callback proof. Extensions read context from this core envelope, never `args`.
They return the proof in the **`invocation`** request field on workspace writes/reverts, nested commands and
resource effects. `on_behalf_of` is exclusively a target principal; it is never interpreted as a proof.
Breaking prototype change: an old `on_behalf_of:<proof>` is checked only as a literal target principal and normally
returns `forbidden` (no exact delegation). Upgrade callers to `invocation`; core never retries it as a proof.

A valid proof propagates the invoking call's **effective principal** and **original initiator separately**, only
inside that live callback. If A represents B, the extension's write records its own actor, effective B, initiator A.
No standing B-to-extension row is needed for this scoped propagation; it grants no standing ability to represent B.
Forged, cross-connection, completed, expired or revoked-parent proofs fail `forbidden`. Nested scopes revalidate
their ancestors and never outlive them. Commit prepare rechecks proofs/delegation after preceding adopted commits.
Proofs are never retained in history or broadcast; they do not restrict otherwise ordinary raw recovery (D8).

History, entries and effect records use the five canonical author fields above. Default `vqro.revert`/TUI `u`
selects the latest transaction whose effective principal matches the presser's, after preceding admitted commits,
across windows/restarts—not another principal's latest change. Unknown clients must configure a connection identity
or name an explicit transaction. Old unattributed/free-claim history is explicitly revertible, not guessed to be
owner history. Explicit other-principal revert stays ungated except protected principal-config ownership, records
the reverter and preserves original attribution. CAS rules and latest-transaction behavior (including reverting a
revert) remain; this is not a new undo stack. Operational inbox state never enters global undo.

The Python SDK propagates proofs automatically within the command-handler thread, including nested calls, without
mutating caller dictionaries. Event callbacks and detached worker threads do not inherit them. Complete user writes
before replying: an explicit proof used after reply/timeout is rejected, rather than silently reattributed. Detached
work without a proof is autonomous. A write validated/admitted while the command was active keeps its attribution if
commit completion outlives the callback, disconnect or receipt, with the usual no-replay durability rules.

Active proofs are ephemeral: at most1024 entries and8MiB encoded attribution metadata, nesting32; full admission returns
`overloaded` before callback dispatch. Scope expiry follows the requested command deadline and all ancestors. Proofs
are retired on callback completion/error/cancellation; expired entries are pruned on admission. They do not resume
across core restart, and this mechanism does not make native execution effects reversible.

Forwarded invocations default to a 30-second deadline. `deadline_ms` may override it from 1 to 300000 ms; built-in
commands are local and are not timed by this forwarding deadline. Expiry returns `timeout` with
`data.outcome: "indeterminate"`: the handler may already have run and is not cancelled. No resend occurs. Late
replies are ignored; timeout/cancellation removes the pending call entry. The Rust `Peer::call` helper independently
has a 60-second default; callers needing longer waits use `call_with_timeout` with an appropriate local deadline.

## Safe-mode recovery (D21 revised)

`vqro.safe_mode {on}` is a built-in command (`command.invoke`): entering/re-entering stops all extensions and
provider transport links, clears the session allowlist and rejects unapproved provider registration. Backend-owned
terminals are not killed. `vqro serve` has no in-process backend: herdr/tmux are declared provider extensions. Explicit in-process
adapters used by tests/embedders also remain stopped in safe mode and have no chooser entry. Leaving restores ordinary enabled declarations
and reopens the explicitly configured embedder adapter. Repeated leave does not restart it. Entering safe mode
preserves failed-extension status and last-exit diagnostics.

`vqro.safe_mode.allow {name,on}` temporarily starts/stops one declared extension while safe mode is on. It never
writes `extension/<name>.enabled` or history; an explicit allowance may override a saved disabled value for this
session. Healthy repeated allowance is idempotent, not a provider restart. Unknown names fail `not_found`; use
outside safe mode fails `conflict`. Provider owner removal immediately fences old generations/streams, closes
links and rejects late registration. Snapshot fields `safe_mode_allow: [name]` and `provider_extensions: [name]`
are session-only; `safe_mode {on,allow,provider_extensions}` events keep clients current.

The Rust client opens a built-in recovery popup when safe mode is on, also reachable through the prefix menu:
provider/backend and UI groups, descriptions, checkboxes, Enable selected and Leave safe mode. Classification uses
`extension/<name>.kind: "provider"` or remembered authenticated registration owners. Managed processes receive a
fresh `VQRO_EXTENSION_TOKEN` for each supervised lifetime and send it in `hello.extension_token` alongside their
name. A name alone is a label, not supervision proof. Safe-mode provider admission requires a still-running,
allowed lifetime; registration rechecks it after asynchronous waits. Credentials are not persisted or published,
and are stripped before auto-starting hc services so terminals do not inherit them. Provider
entries may also declare `default:true`; that default-backend migration is independent of this chooser. Recovery
works without any extension, retains the prefix inside the popup, and ignores extension themes while in safe mode.
Snapshots/reconnects preserve unapplied checkbox choices and do not reopen a dismissed chooser; a new safe-mode
transition opens it. Failed declarations show their retained last-exit reason.

## Contributions (D17)

Extensions contribute `menu/*` and `binding/*` entries carrying `owner`; clients hide them while that extension is
disabled, removed, not explicitly allowed in safe mode, or when their command is unavailable.

Contributions are reconciled on activation (helper behaviour, `extensions/vqro_ext.py` `contribute`). An extension's
first contribution of a run is its whole declared set, so entries it owns (`owner` = its name) under `menu/`,
`binding/` and `view/` that are not in that set are deleted in the same compare-and-set transaction. A new
version that drops an item leaves no ghost. On a conflict the helper reloads and retries. Entries of other owners and
other namespaces are never touched. Extensions that contribute over several calls opt out (`exclusive=False`) or
reconcile later with their full set (`exclusive=True`). Other runtimes should follow the same rule.

- `menu/<id>`: `{where: "pane"|"tab"|"tabbar"|"status"|"stack"|"stack_child", label, icon?, command, args?, input?, prefill?, pick?: "resource", when?,
  order?, icon_after?, group?, hint?}`. Optional display-only `hint` uses explicit menu disclosure (pick-one option
  behavior differs; see Panels below); it never affects the command/args, grouping or order. `icon` (see Icons) is drawn before the label; an empty label shows the icon alone;
  `icon_after: true` draws it right after the label with no space, for compact inline buttons (`+◆`; clients
  without it draw the icon before). `input` makes the client prompt for text (passed as `args.text`); `pick` makes it offer a choice (`args.picked`);
  `when` is matched field by field against the invocation context. `group` (also on a row's `menu` items): a menu
  draws a thin rule where consecutive items' `group` differs, e.g. a pane's own items, then an agent's (`group:
  "agent"`); clients without it draw no rule. **Pane, tab and row menus are right-click menus: they hold only actions
  the mouse can finish** (close, zoom, split, move, pick from a list, stop with a confirming click), never one that
  then asks for typing (`input`); put those on keys and in the command list (human decision, batch 5). Clients
  show a right-click menu without the "type to filter" line until something is typed; opened from the keyboard,
  long menus keep it. **State-dependent items:** a panel's content may carry `menu_context: {key: scalar}`
  (published live, so it changes without transactions); clients add each to that pane's context as `menu.<key>`,
  so an item can show only while it applies (`when: {"menu.agent_working": true}`). Clients without it never
  match such a `when`, so those items stay hidden.
  Generic `where:"stack"` is the Stack title menu; context includes `layout`, `layout_version`, `stack_path`,
  `stack_id` and `occurrence`. `where:"stack_child"` is an entry title menu, adding `stack_entry_id`, child
  path and the child's occurrence. Non-leaf title contexts have `occurrence:null`, never a guessed descendant;
  the stable container/entry fields are the structural target. A leaf title has the canonical selector above.
  Older clients that do not know these surfaces never show their entries; they do not remap them to pane/tab.
  Context examples are in `tests/fixtures/client/stack-occurrence.json`.
- `binding/<id>`: `{key, command, args?, where?, label?, priority?, input?, prefill?, pick?, hidden?, when?, repeat?}`. `key` is a prefix key
  (`"n"`, `"Left"`, see Keys) or a gesture (`"mouse.right"`, `"mouse.middle"`) with `where` = `"pane"` or `"tab"`.
  `"mouse.drag"` with `where: "tab"`: a left press on a tab chip released over another chip of the same bar runs
  the command with the pressed tab's context plus `drop_index` (0-based, the chip it was dropped on); clients
  without drag support simply never run it. `"mouse.link"` with `where: "pane"`: Ctrl-click (press and release on
  the same cell) on a link the client found in a terminal pane (see Links) runs the command with the pane's
  context plus `link`.
  `repeat: true` (prefix keys, like tmux's `-r`): after the binding runs from the prefix, for a short window
  (the TUI: 600 ms, renewed by each use) a key whose binding also has `repeat` runs again without the prefix; any
  other key ends the window and goes where it would have. Clients without it need the prefix each time.
  `input`, `prefill` and `pick` work as for menu items; `hidden` keeps a key out of the prefix menu (it still works).
  `when` (prefix keys) is matched against the focused pane's context exactly like a menu item's: a binding whose
  `when` does not hold is not a candidate there, so the key falls through to the next binding for it by the usual
  rank (priority, then defaults, then id), or does nothing and says so. It is checked before any `input` prompt, so a
  pane-specific key never asks for text it cannot use. The prefix menu lists what each key does on the focused pane.
  Example: the agents extension binds `p` to `agents.prompt` with `when: {"resource_kind": "agent"}`; a keymap
  profile's `p` (priority 10, no `when`) still wins everywhere when selected.
- **Keys without the prefix** (D29): `scope: "pane"` makes a binding act without the prefix while a pane it matches
  (`when`, against the focused pane's context, e.g. `{"view": "agents-r2"}`) is focused and nothing is being typed;
  `scope: "composer"` while typing in that pane's composer (e.g. `M-s` to send as steer:
  `client.composer {action: "send", set: {mode: "steer"}}`). They rank like prefix keys (priority, then lowest id;
  `client.none` unbinds, so keymap profiles override them), beat the panel's own keys, never apply in terminal panes
  (their keys belong to the program), and never appear in the prefix menu. The prefix key always comes first.
  `tests/fixtures/client/contributions.json` checks the resolution.
- `prefill` explicitly supplies an input's initial text: a string, or `{"context": "field"}` to read a string
  from invocation context. Without it, inputs start empty; pane/tab titles and option `value` never implicitly
  become input text. Missing/unknown context fields or unsupported values produce empty input. Options may
  override their parent row's explicit prefill. For example pane rename asks for `{"context":"title"}`, while
  tab rename uses `{"context":"tab_title"}`; ordinary agent prompts provide none.
- Clients add `args.context` when invoking from a place: `{layout, layout_version, path, view, kind, resource,
  resource_kind, live, title, tab_title?, zoomed?}` for a pane (`zoomed`: whether this window shows the pane zoomed,
  from clients that support `client.zoom`; menus use it for Zoom / Unzoom) (`resource` is the view's `resource` field, for terminal views
  and any other view that names the resource it shows, such as agent panels; `resource_kind` is that resource's
  `kind`, or null), `{layout, layout_version, tab_path, tab_index, tab_title}` for a tab. A pane context invoked at a
  position over a link in a terminal (a right-click menu, `mouse.link`) adds `link` `{kind: "url"|"path", text,
  line?, column?}` and `link_kind` (for `when: {"link_kind": "url"}`).
  `tab_title` is the current/innermost tab's title, or null when none exists. Use `layout_version` as `expect`.
- Optional generic `args.context.action_id` is an opaque client-minted user-action identifier (nonempty string,
  at most256 UTF-8 bytes), not authority or an RPC request id. Implementing clients reuse it for duplicate
  events/retries of the SAME action, never re-mint it on timeout; a distinct chooser selection is a new action.
  An opting-in producer reserves on `(core-authenticated caller, authoritative current epoch, command name,
  action_id)` before effects; identity is never taken from caller/epoch fields supplied in the body. Correlation
  is bounded and epoch-scoped; absent/unknown metadata retains today's behavior, and other owners may ignore it.
  The first caller gets the ordinary factual reply. Persisted completions and duplicates are redacted historical
  projections only (outcome, known created IDs, bounded error kind); duplicates add a summary notice, never
  original message/configuration text or replayed popup/focus. Partial/readyFalse and popup-after-spawn results NEVER
  settle. Retention A+: pending/unknown/partial records are never age/count evicted within their epoch; only
  settled records expire after10 minutes or oldest-settled count pressure at256 current-epoch actions. If all
  slots are unresolved, new actions refuse before effects. Settled expiry/eviction or epoch change ends
  correlation, not native authority: no indefinite exactly-once claim or automatic retry. The field stays inside
  the existing args context; no outer RPC field or automatic SDK nested propagation is implied.
- Client-side commands (mechanism, never sent to the core): `client.menu {where}`, `client.prefix`, `client.palette`,
  `client.zoom` (toggle: the focused pane fills this window; per window, not workspace state; moving focus leaves it).
  Rust and OpenTUI label the zoomed pane's title control Unzoom, with Esc back when room permits. Esc leaves zoom
  after any active popup, search or composer editing state has been dismissed. Tiny-pane recovery offers Zoom and
  Details in the title when they fit; unframed Stack children and narrow frames keep body controls instead.
  Details is a read-only client-local panel; it never changes or submits the retained draft.
- More client-side commands, so bindings can reach what the prefix keys do: `client.focus {dir: next|prev|left|right|
  up|down|last}` (directions pick the adjacent pane; `last` returns to the pane focused before this one, if it is
  still shown), `client.tab {to: next|prev|<n>}` (n counts from 1, in the tab group
  holding the focused pane), `client.quit` (this UI only), `client.none` (does nothing: binds a key to nothing),
  `client.layout {name?}` (show that layout in this window only; without a name, the shared default). A
  client answers an unknown `client.*` command with a message and never sends it to the core.

## Clients and profiles (D29)

A client is any process that renders the workspace over this protocol; it is not a supervised extension. It says
what it renders in `hello {client, version, build?, profiles, features}`:

- **`base`** (every interactive client): the snapshot/event cache with resync fencing; the layout tree (splits,
  tabs) of the layout this window shows (its own, starting from `workspace/active`; see "Several layouts"), named
  in every invocation's `args.context.layout`, with the reply hint `layout` and `client.layout` moving only this
  window; `panel` views with the base panel features (`items`, `pages`, `tree`, `toolbar`,
  `badges`, `description`, `menu`, `input`, `options`, `select`, `chips`, `icon`, `wrap`); unknown row types as plain
  items; `menu/*` entries; prompts (`input`, `prefill`) and pick-one `options`; command invocation with
  `args.context` and the reply hints `popup`, `close`, `focus`; `ui.notify`; semantic styles over a built-in palette;
  a labelled placeholder for a view kind it does not render; and **recovery**: an always-visible entry point (the
  badge), the shared recovery content (prefix recovery rows reachable whatever the keymap, restart rows for failed
  extensions, the safe-mode chooser), themes and icon sets ignored in safe mode.
- **`terminal`**: terminal views (attach, credit, repaint on gap, ordered input and paste rules, key encoding,
  resize per the provider's owner rule). A viewer sends no query responses.
- **`keys`**: the prefix key with the `C-g` fallback, binding precedence and `client.*` commands.
- **Optional features** are the other ids (`badge_color`, `icon_names`, `list_detail`, `embedded_views`, `filter`,
  `current_when`, `facets`, `sort`, `columns`, `spinner`,
  or a third party's `x.<owner>.<name>@<major>`). Content using one must keep a fallback: a row's or view's
  `fallback` (below, "Fallbacks"), or a scoped enhancement (as `list_detail`) so the plain content remains;
  otherwise clients without it show the panel's "missing" notice. A view kind is a feature too: a client claims
  `x.acme.canvas@1` to render that kind. Clients never tailor shared content per client: several clients view
  one workspace.

The Rust TUI treats key repeats as navigation or text editing, never as presses on rows, options or buttons.
Keymap binding presses, including prefix bindings and their repeat window, are deliberate actions rather than
control-fence entries; each press gets its own action identity. Mouse/Enter activation of on-screen controls stays
fenced, including menu choices backed by binding declarations and nested row/composer activation.
All command controls share one client-local pending fence keyed by surface, control/row identity, command and
arguments: popup rows, tab/status buttons, chips, title/row/cell actions and composer Send cannot submit the same
pending invocation twice. Different controls/commands are independent; local `client.*` commands remain local.
Only that request's matching definitive reply releases its entry; timeout, I/O loss or an explicitly unknown/
indeterminate outcome does not. Reconnect clears lost replies and reports that nothing was resent. A composer's
non-clearing pending Send derives its read-only draft/controls and one status line from this same fence, not a
second send gate. Closing and explicitly reopening a popup starts a deliberate new occurrence; late replies cannot
close or navigate that newer occurrence. Recovery remains available. This is Rust client input mechanism, not
producer-side idempotency, native authority or a replay guarantee; no backend or agent-specific rule is added.

The shared definitions are executable fixtures: `tests/fixtures/client/panels.json` (flattening, `requires`),
`views.json` (view-kind fallbacks), `contributions.json` (menus, key and gesture precedence), `recovery.json`
(prefix recovery rows, safe-mode chooser) and `window.json` (which layout a window shows, its invocation context,
`current_when` marks). The Rust model (`src/ui_model`) and every bundled client are checked against them.

`vqro ui [<client>]` starts a client (the core too, if needed). Without a name, or with `tui`, it runs the built-in
terminal client, which is always present so recovery never depends on an optional client. Other clients are
described by `<extensions dir>/clients/<name>.json` = `{name, kind: "client", title?, summary?, argv, profiles?,
features?}`; a relative program in `argv` is resolved in that directory, and the client gets `VQRO_SOCKET`.
`vqro ui --list` lists them. Bundled: `text`, a plain Python base client for scripts, agents and screen readers;
in the repository only, `opentui`, a trial terminal client on OpenTUI (`extensions/clients/opentui`, needs Bun).

## Keys

- **Prefix.** `doc/settings/tui.prefix` names the prefix key (default `C-g`). It must have Ctrl or Alt, or be a
  function key; anything missing, unparsable or unsuitable means `C-g`, never "no prefix". Clients apply it live,
  show it in their prompt, and send it to the program when it is pressed twice.
- **Key names** (tmux-like): modifiers `C-` (Ctrl), `M-` (Alt), `S-` (Shift; named keys only, since a character
  already carries Shift: `O`, `%`), in any order, then a character or one of `Up Down Left Right Home End PageUp
  PageDown Insert Delete Tab BackTab Enter Esc Backspace Space F1`..`F12`. Matching is case-insensitive for names
  and modifiers (`C-space` = `C-Space`), exact for characters. A key that doesn't parse never matches.
- **Display labels.** `doc/settings/tui.key_labels` is `"full"` (default) or `"short"`; missing, non-string or
  unknown values use full names. The native TUI formats `C-g`, `M-x`, `S-Tab`, `C-S-Left` as `Ctrl-g`, `Alt-x`,
  `Shift-Tab`, `Ctrl-Shift-Left` by default, including the prefix prompt/menu, status hints, help and panel key
  hints. Short mode restores compact notation. `BackTab` displays as `Shift-Tab`, `Esc` as `Escape`, and paging
  hints use `PageUp/PageDown` in full mode. This works with all extensions off and in safe mode; it does not
  change stored keys, matching or bytes sent to programs. Editable configuration values retain their syntax.
  Settings exposes the choice through the generic `settings.set` Interface select. Extensions embedding key ids
  in text read this same workspace option and use `vqro_display.key_labels(text, setting)`; Settings' Keys page
  and key-profile labels do this without new RPC or rich-text fields. Native and Python formatters share the
  test table `tests/fixtures/key_labels.json`. Unknown/future key tokens stay literal; formatting never writes
  bindings or profile state. Other clients may retain their own presentation, ignoring this native TUI option.
- **Precedence.** When several visible bindings share a key (or a gesture and `where`), the highest `priority`
  wins (an integer, default 0), then the client's own defaults, then the lowest entry id. A winning binding to
  `client.none` unbinds the key, so a profile can remove a key without deleting another extension's entry.
- **Client defaults** are bindings at priority 0: `:` `client.palette`, `o`/`O` `client.focus` next/prev, `1`-`9`
  `client.tab`, `u` `vqro.revert`, `R` `vqro.layout.reset`, `!` `vqro.safe_mode`, `q` `client.quit`.
- **Recovery survives any keymap.** The prefix menu (prefix key, the clickable `vqro` badge, or `client.prefix`)
  lists the winning binding of each key, then any recovery action (commands, undo, reset layout, safe mode, quit)
  that no key reaches any more, without a key. Safe mode hides every extension's bindings.
- **Live feedback.** While the prefix menu is open a client may ask the terminal for richer key reports (the TUI
  uses the kitty keyboard protocol when supported) to show held modifiers in the prompt; after a key runs it
  echoes it (`Ctrl-g z → zoom pane` by default). Held modifiers use dimmed full words (`Shift-`, `Ctrl-`, `Alt-`)
  or compact labels according to the display choice; key names
  also accept these long forms (`Ctrl-a`, `Shift-Tab`).
- **Keys sent to programs** are encoded like an xterm (`src/tui/keys.rs`, `encode`): cursor keys, Home and End as
  `CSI A`..`F` (`SS3` in application cursor mode, DECCKM), with modifiers `CSI 1;m X` where m = 1 + Shift + 2·Alt +
  4·Ctrl; Insert, Delete, PageUp/Down and F5–F12 as `CSI n~` / `CSI n;m~`; F1–F4 as `SS3 P`..`S` / `CSI 1;m P`..`S`;
  Ctrl combinations as control bytes and Alt as an ESC prefix. Keys legacy bytes can't distinguish (Shift- or
  Ctrl-Enter, -Tab, -Backspace, Ctrl-Shift-letter, Ctrl-1, Ctrl-;) are sent the legacy way (Shift-Enter is Enter;
  Ctrl-1 nothing), **unless the focused program asked for extended keys** in its output: xterm modifyOtherKeys
  (`CSI > 4;n m`, n ≥ 1) gives `CSI 27;m;code~`; the kitty keyboard protocol with its "disambiguate" flag
  (`CSI > 1 u`, also `CSI = … u`, popped with `CSI < u`) gives `CSI code;m u`, also for Alt combinations and Esc.
  The client tracks these requests from each terminal's output (kept across a reattach repaint; RIS resets them).
  A viewer that starts later (a restarted UI, another client, a new view) relies on the backend to repeat the
  current modes in its attach history: herdr-core's first paint does, as `CSI = 0;1u` `CSI = flags;1u` and
  `CSI > 4;n m` (measured on hc 0.1.21; tested end to end by `tests/e2e_tui_keys.py`, UI restart). A backend
  that doesn't repeat them leaves later viewers on legacy keys until the program sets its modes again; the core
  does not reconstruct them (D14). pi-tui pushes kitty flags 7 unconditionally and accepts `CSI 13;2u` as
  Shift-Enter even without a reply to its `CSI ? u` query.
  While the focused program has asked, the TUI asks the outer terminal for "disambiguate" reports so such keys
  reach it at all; this needs an outer terminal with the kitty keyboard protocol (Ghostty, kitty, WezTerm, foot,
  recent iTerm2); with others Shift-Enter stays Enter. Only "disambiguate" is emulated: other kitty flags (event
  types, alternate keys, all keys as escape codes) are not, and the client does not answer the kitty query
  `CSI ? u`, so programs that probe before enabling keep their legacy behaviour. Programs inside the vqro-owned
  tmux server talk to tmux, which consumes their mode requests: there extended keys depend on tmux and arrive
  the legacy way. The prefix key always works and is never sent on unless pressed twice.

The bundled `keys` extension owns keymap profiles (`vqro`, `tmux`, `screen`; tables and gaps in
`extensions/keys.py`). Applying one with `keys.profile {value}` replaces its `binding/keys.*` entries (priority 10)
and sets the prefix; the active profile is `doc/keys/profile`, and the list is live data `keys`
(`{profile, profiles: [{label, value}]}`) for the settings page.

## Live view content and popups

Script-aware handlers should check the explicit callback interaction **before** publishing a chooser,
creating a confirmation job/reservation, or starting effects that depend on that choice. They refuse with
structured `kind`, `outcome:"rejected"`, `next:{text,argv?}` instead. Do not publish a chooser and return
an error afterwards. The generic returned-popup refusal also covers undeclared handlers and reports
unsupported/effects unknown; it cannot prove that nothing happened (see Commands). Ordinary interactive
popup behavior is unchanged.

- Optional client feature **`terminal_notice`** renders a terminal view's `notice: {text, style?}` as one
  read-only line above its stream, without writing terminal output/input. Any extension can provide it through
  `view.publish`; `notice:null` clears it. Styles are semantic palette names. Malformed/empty notices are ignored;
  unknown fields/styles degrade normally. Clients without this optional feature (including the OpenTUI trial)
  ignore the field and keep the terminal usable. No outer `requires` is needed just for an optional notice.
  Terminal kind/resource/requirements/fallback bindings come from persisted workspace entries, not live
  presentation fields; publishing a notice cannot rebind attach or input, including a resolved fallback terminal.
  This includes every ancestor fallback/requirement along the pane's terminal-selection chain: live content
  may neither replace nor activate a terminal selection. Panel-only live fallback/presentation remains dynamic.
  Fresh mouse presses, wheel and motion must be within the stream's inner rectangle, not the notice row;
  a terminal-owned drag/release may still clamp to the stream edge to finish its existing gesture.
- `view.publish {view, content}`: live content merged over a view's entry (e.g. `{"items": [...]}`). Not saved,
  not in history; broadcast as event `view.content`; cleared when the publishing connection disconnects, so a
  panel falls back to its entry (typically "not running"). Snapshots include `live`. A different live author cannot
  overwrite or clear the publisher (`conflict`), matching command-registration collision hygiene. Verified same-
  extension replacement connections may take over; late old disconnects do not clear the replacement. Live encoded
  sizes and the total are cached: each publish encodes only its candidate, not all other live content.
- **Read-only panel references (`embedded_views`).** A panel's ordinary `items` (including nested `children`)
  may contain `{type:"view", view:"source-id", readonly:true, text:"fallback"}`. Declare `embedded_views` in
  `requires`. The client displays the source panel's current ordinary items in place, without another writer or
  publication; source entry/live changes and removal invalidate the containing panel. Only declared panel views
  or undeclared live fragments with an `items` array are eligible; terminal sources never attach. Source toolbar,
  pages and detail panels are not embedded by this initial capability. Missing/unsupported sources, cycles and
  reference nesting beyond eight show `text` (or a built-in unavailable placeholder). Rust bounds ordinary
  composition work to 2048 nonessential declared row nodes, including parent rows, reference nodes and nested
  children even when collapsed. Explicitly `essential:true` rows and the ancestors needed to reach them are exempt
  from that ordinary budget, wherever they occur. Budget is allocated from the tail of each sibling list; retained
  source blocks and children keep their original display order, preserving later content and parent-owned tail
  controls rather than spending the budget on older content. A separate absolute backstop of 8192 expanded nodes
  (including required rows and reference nodes) protects against pathological repeated-source fan-out; it reserves
  one slot for a single root-level, nonessential, noninteractive dim text line. Ordinary omission adds `Earlier
  items not shown`; hitting the absolute backstop stops expansion and uses `Panel too large to show completely`
  instead, never a developer/warning row or a second disclosure. Badge/prefix recovery remains independent. Both
  fixed bounds protect expansion, not viewport fitting, and do not scale with pane height. These are only client
  backstops: producers still bound their own bytes, paging and publication sizes, and must not rely on client caps
  as their retention policy. Referenced rows are always read-only: commands/args/input/options/menu,
  interactive chips and detail panels are not imported; text/description/detail and nested children/badges remain.
  Control text is escaped and text fields are bounded to 8192 characters. Parent-owned controls/context remain
  separate. `readonly:false` does not enable interactions. References do not create effects, persistence, backend
  lifetime or resource-retention promises. Older clients reject the declared capability gracefully rather than
  silently showing an incomplete composition; the badge/prefix recovery path remains independent.
- A command's reply may ask the invoking client for UI: `{"client": {"popup": {"view", "width"?, "reveal"?: "row-id"}}}`,
  `{"client": {"close": true}}`, `{"client": {"layout": "name"}}` (show that layout in this window; applied
  before `focus`), or `{"client": {"focus": {"view": "view-id"}}}`. These fields may be combined.
  Per client and temporary; clients refuse terminal views as popups. Extensions must declare the popup's
  `view/<id>` with its renderer kind; publishing live content alone does not declare a popup. A popup view the client doesn't know yet
  (the command wrote it, and the entries event travels apart from the reply) waits for the following events, up to
  2 s or the user's next key, then opens; otherwise the client says `popup: no view <id>`. Asking for the popup already shown keeps the user's
  filter, page and selection in it, unless `reveal` requests a row: after opening (including the late-view
  path), reveal that row in the popup with the same expansion/selection semantics as `client.panel reveal`
  below. If the row is not yet present, show `finding <id>…` and retry on content updates until found or the user
  acts in the popup (key or click), which cancels the wait and reports `no row <id>`. Closing or replacing the popup,
  or another reveal, drops the pending reveal. There is no timeout for the row. Published view/live events and command
  replies have no core ordering guarantee: clients must not assume content published before a reply arrives before it.
  The Rust TUI applies already-queued incoming notifications before handling a reply; it does not wait for future events.
  Rust TUI and OpenTUI support this;
  older clients ignore `reveal`. `focus` leaves zoom and focuses an already
  visible view after the command's layout changes; it never opens a view or changes another client's focus.
  Missing/hidden targets are ignored. Older clients ignore unknown reply fields. Extensions choose what to show;
  the focus mechanism is independent of resource/view kind. A drop-down, prompt or picker opened from a popup is
  drawn over it, anchored at its row; the popup stays visible underneath and takes input again when that closes.
  The prefix key cancels it and opens the prefix menu. OpenTUI keeps a fitting popup title on the border;
  longer titles wrap inside the dialog with the same height budget as option-menu context. Only height-budget
  overflow replaces context with an explicit `…`. Popup sizing measures wrapped body rows, including ordinary
  description text; a height-clipped body shows `…` beside the close hint rather than implying complete context.
- Panels: `{title?, items: [row]}` or `{title?, pages: [{title, items}]}`. Rows:
  `{type?: "item"|"toggle"|"header"|"separator"|"text", text, id?, detail?, detail_style?, description?, checked?,
  style?, disabled?, spinner?: true, badges?: [{text, style?, spinner?: true, priority?: "status", icon?, hint?}], children?: [row], expanded?, command?, args?, input?, prefill?, pick?,
  menu?: [menu item], icon?: an icon (see Icons) before the text, in the icon column, icon_style?}`, plus `chips`
  rows (`{type: "chips", chips: [{text, icon?, checked?, style?, command, args?, input?, prefill?, options?}]}`, wrapping; a
  chip with an icon and empty text is the icon alone) and `select` rows (`{type: "select", text, value, options: [{label, value, hint?}], command}`);
  anything with `options` opens a pick-one menu and adds `value` to its args. The declaring item may carry
  optional `options_title` and `options_description` strings: Rust TUI and OpenTUI show these as non-selectable
  context above the choices (description dimmed), wrapping to available cells (an over-height context ends with
  `…`). Absent `options_title`, `text` is the heading; absent/empty context uses no extra lines. These fields are
  independent of the row's own `description`. Older clients may ignore them.
  Each option may also have an optional string **`hint`**; this applies anywhere `options` is accepted (rows, chips,
  composer controls), and menu items accept the same field. It is display-only, never command arguments, search
  text, ordering, defaults or the selected value. Producers keep hints to about six words. Empty/nonstring hints
  are absent. Rust pick-one options show the focused option's hint inline in dim, clipped to the same row at
  narrow widths; other hinted options show a warn `?` after their label. This focused-option behavior is specific
  to pick-one options, not panel-row focus or ordinary menus. Clicking an option's `?` focuses it without choosing;
  inline explanation cells are display-only too. Enter or clicking the choice label still selects the exact original
  value. Picker width accounts for all hints so changing focus does not resize it. Pick-one borders omit `Esc close`
  text (also without hints); Esc still clears a filter or closes as usual. Long pickers retain literal `?` filtering;
  hint prose never becomes a search label. Focus, filtering and explanation never invoke an option.

  Ordinary contributed Rust menus retain explicit disclosure: a small `?` at the title/border starts hidden on
  each new menu. Click it, or Tab/Shift-Tab then Enter, to toggle; `?` toggles except in a type-to-filter list, and
  F1 toggles in either case. Their hints are dim, inline when they fit, otherwise one indented line below. A hint is
  flattened/clipped with `…`, never wrapped into a paragraph; explanation lines are not actions and choice indices
  stay unchanged. An ordinary menu without hints has no chip and retains its rendering.
  The text client offers `?  hints` after a hint-bearing choice/menu listing; standalone `?` toggles that last
  listing without choosing or invoking. `do ROW` lists option/chip choices, `menu PLACE` lists menu entries, and
  `set ROW ARG` lists a composer's option-bearing control without selecting it. Existing value/number selection
  and `set ROW ARG VALUE` remain unchanged, including a literal `?` option value. Without a hint listing, `?` keeps
  its usual help meaning. Older/unaware clients, including paused OpenTUI, ignore `hint` and show labels only;
  no new `requires` is needed. `options_description` continues working unchanged. For example,
  `{options_title: "Send again: “Keep the existing tests.”?", options_description: "This message may already have been delivered.",
  command: "example.confirm", options: […]}` names the subject even in a narrow confirmation. Context is display
  data, never command arguments; choice order and the default first choice are unchanged. An option with `input` (e.g.
  "custom…") prompts for text instead, passed as `text`. The TUI makes every pick-one list with more than 10
  rows (option menus, row/pane menus, the resource picker) searchable: typing filters it (case-insensitive
  substring), the title shows "n of m", arrows/Enter/clicks act on the kept rows, Esc clears the text before
  closing. Client-only; extensions need nothing new. `toolbar: [row]` pins rows above the
  list. Clients handle `client.panel {action: expand_all|collapse_all|filter|clear_filter}` for the panel it came
  from, and, for pane-scoped keys, `down|up|first|last|end` (`end` also resumes `follow`), `toggle` (open/close the
  selected row), `activate` (as Enter) and `next|prev` with `match: {field: value}` (the next/previous selectable
  row whose item has those fields, e.g. `{"role": "user"}` for "next message from a person"; no wrap).
  `client.panel {action: "reveal", row: "row-id", panel?: "view-key", pane?: "list"|"detail"}` finds a row
  anywhere in that panel's published tree, including collapsed/folded ancestors and `child_table` groups;
  expands every ancestor, selects its visible row and clears manual scrolling to bring it into view. The default
  panel is `context.panel` (using `context.panel_view` for its content). Rust and OpenTUI fall back to the focused
  panel when `context.panel` is absent, so prefix bindings can invoke `client.panel` directly; a focused non-panel
  supplies no fallback. An explicit `panel` targets a view already
  shown in this window, either a pane leaf or the current popup (whose state is `@popup`). It does not open hidden
  panels. An unknown id or a panel not shown produces only a message, leaving selection, expansion and scroll
  unchanged. It switches pages if necessary, and clears only filters or facet choices that hide the target
  (a facet returns to All); each such change is reported, never silent. Search highlighting and column sorting
  remain unchanged. List/detail pane choice follows the other actions. Rust TUI and OpenTUI support reveal,
  including aligned `child_table` rows. The text client ignores it. Panels list needed features in `requires`.
  Unknown types render as plain items, or as their `fallback` (Fallbacks). Selection, expansion, page, filter and scroll are client
  state. Styles are semantic names resolved through the theme (below): `bold`, `dim`, `muted`, `warn`, `error`, `ok`,
  `accent`, `plain`, and the meaning roles `heading`, `control`, `link` (underlined), `info`, `you`, `agent`,
  `other_agent`, `changed` (Themes, Meaning roles); unknown names render plain, so a client without a role shows
  plain text and needs no `requires`. A badge may also carry `color` (a theme colour value) to show a
  colour as data, e.g. a swatch (feature `badge_color`; clients without it show a neutral badge). Use styles for
  everything else, so extensions follow the theme.

  A passive **terminal transcript row** uses `{"type":"terminal", "text":"Saved output",
  "transcript":{"command":"./check", "shell":true, "output":"captured output\n", "cut_bytes":0}}`.
  It belongs inside an ordinary `kind:"panel"` view opened with the existing `client.popup` reply hint;
  it is not a terminal view, resource, emulator or input destination. Keep the inline source row unchanged;
  an extension may open the popup from a View action/menu. Never put the raw command in the row's root
  `command`: that field is an executable UI action. The nested `command` is the raw recorded main argument,
  before inline display clipping; only `shell:true` adds the synthetic `$ ` prefix. Other tools can supply
  a path/pattern/main argument without a shell prefix. The panel title is producer-supplied, including
  exit/duration only when reported; optional nested `exit`/`duration_ms` are metadata, not inferred facts.

  Rust renders wrapped command and output, client-owned Copy command / Copy output actions and a row menu,
  scrolling (wheel, PageUp/PageDown, Home/End), and ordinary popup Esc close. The text client prints the plain
  retained command/output and notices; it does not claim clipboard support. Old clients and OpenTUI retain
  the unknown row and draw only its short, control-free `text` caption. No new capability or `requires` is
  needed for that caption-only degradation; do not attach an explicit `fallback` to this shape. An extension
  needing richer fallback negotiation must separately use the ordinary feature/fallback contract.

  Output accepts only passive SGR mapped to semantic palette roles: red/bright red → `error`, green → `ok`,
  yellow → `warn`, blue/cyan/magenta → `accent` (bright variants use the same roles), bold, dim and reset.
  Black/white/default foreground use plain text; background/indexed/RGB groups are ignored. All other
  escapes and control-string payloads (including OSC clipboard/title, bells, cursor/erase commands) are
  stripped, never forwarded. LF, per-line CR overwrite, backspace and 8-cell tabs are projected with
  wide/combining/emoji cell handling before wrapping; this is deliberately not full VT emulation.
  Plain-text grapheme handling uses the existing stdlib approximation described under Formatted text.

  `cut_bytes` is a nonnegative integer count of **omitted output bytes**, not a retained-byte threshold;
  `command_cut_bytes` separately reports omitted command bytes. Positive counts get explicit notices:
  exact `M bytes not shown` uses `cut_bytes`; `Command: M bytes not shown` separately scopes command
  omission. Each is one short fact, not a retained-size threshold or rounded completeness claim. A missing
  field does not certify a complete original recording.
  Producer storage/publication caps remain unchanged. Clients parse at most 64 KiB of combined command/output,
  4,096 logical lines and 65,536 projected cells; Rust retains at most 8,192 wrapped lines. Additional client
  limits are disclosed separately and cannot hide producer cut notices. Source/copy/layout caches are bounded.

  Rust's client-owned actions use `client.copy {part:"command"|"output"}` with the current panel/view/row
  context (and detail-owner context when applicable). Selectors are allowlisted and valid only for the targeted
  transcript row; missing, invalid or stale targets refuse rather than copying another selection. The producer
  must not duplicate command/output in action arguments. Copy uses the same bounded, normalized plain projection
  as display: no ANSI/control payloads, synthetic `$ `, title, notices or visual wrap breaks. Command copies
  preserve recorded LF/tab whitespace (display expands tabs); output copies reflect projected progress cells.
  It cannot recover omitted data. Literal `client.copy {text}` and ordinary row copies keep their existing semantics; combining
  `text` and `part` is refused. Clipboard notices report only that OSC 52 was sent, never that it arrived.
  Rust popup footers advertise Enter selection only when declared rows have an actual command/chip/tree/fold
  Enter mechanism. A sole readable transcript uses its existing `↑↓ scroll`; other passive scrolling lists use
  `Wheel scroll`, empty/pinned-only readers just `Esc close`. Read-only popups do not promise `Enter select`
  or `/ filter`; separate Copy controls remain available. This changes hints only, not activation or copy policy.
- **`spinner`** (optional client feature): `spinner: true` on a row or badge draws a small animated glyph before
  its text, in that row's/badge's palette style. Frames, in order: `⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏`; TUI and OpenTUI advance
  them on a client-local 100 ms redraw tick. Incoming content and ordinary redraws do not advance the animation.
  The tick is armed only while a spinner glyph is actually visible on screen, not for hidden tabs, collapsed or
  filtered rows, offscreen content, or fully covered glyphs. With none visible there is no spinner timer/wakeup.
  Nothing is published or transacted per frame. This is a presentation hint, not a claim about runtime state.
  Clients without the feature, including the text client, ignore the field and show the same static text; no
  `requires` or separate fallback is needed for the hint.
- `ui.notify {text, style?}`: a transient message every client shows briefly (event `notify`). Not state.
  **Producer copy guidance:** one short headline; minimal option/action labels. Put explanations behind an optional
  hint or collapsed Details toggle, with minimal words even in hints (about six). Keep required risk/confirmation
  subjects visible. This generalizes the short-headline/collapsed-Details rule in
  [restart UI copy](../recipes/agent-restart.md); it does not hide mandatory warnings or alter invocation semantics.
- Status-bar menu items may name a live `view`; clients take the label, icon and style from its content
  (`{label, icon?, style}`), hiding it while the label is empty. Or they may name a field of the window's own
  context with `label_context` (`layout`, `layout_title`: the shown layout's `doc/layout/<name>.title`, else its
  name), so each window shows its own value; `label` stays the fallback for clients without it.
- **Per-window marks (`current_when`).** Several windows share one panel's content, so a row can't say which
  layout is "current" for everyone. A row with `current_when: {"layout": name}` reserves a two-cell marker
  gutter before its content. A window showing layout `name` draws `* ` there, with only the marker in the
  `accent` role; other windows draw two spaces. The label retains its original style. The gutter stays reserved
  whether current or not, so changing layouts never shifts the label or its wrapping. The marker remains outside
  the truncatable label. Repeated appearances of the same layout get the same current marker. The Rust client
  follows a declared current row in panels shown in panes (including the sidebar), when it changes or
  navigation ends. Popups retain their existing start position and independent cursor; current markers
  remain visible there but do not move the selection band. In pane panels, keyboard navigation temporarily moves
  the selection band independently; Enter activates the selected row, and Esc or leaving the panel returns
  the band to current. A row-body click selects and invokes its command; carets retain their expansion-only
  action. A tab-row command that transfers focus out of the panel therefore returns its neutral band to the
  existing layout row, not a new current-tab target. A collapsed current row uses its nearest visible ancestor;
  a current row hidden entirely by a filter has no neutral band or implicit activation target. Following never
  expands ancestors or clears filters; explicit reveal actions retain their existing behavior. Panels without
  `current_when` keep their independent selection. The marker remains useful while navigating and is not the
  selection band. A collapsed row may additionally declare `current_when: {"layout": name,
  "layouts": [descendant_name, ...]}` when its descendants are not published. The generic Rust window matcher
  ORs the optional layout-name list with the row's own `layout`; a collapsed parent's `*` then also means
  “you are inside it.” Unknown members and non-string list elements are ignored. Older clients ignore
  `layouts` and retain the own-layout mark. The sidebar publishes at most ten distinct descendant layout names
  on collapsed places (the normal listed-worktree limit), in published order, excluding the parent's own name.
  Names past that cap are not represented: no current band is inferred from labels or paths, and following does
  not expand the place; explicit expansion restores the individual declarations. Open places keep only their
  own condition and the children's specific marks. The plain text client uses the same reserved `* ` marker
  without colour; older clients may retain independent selection while still marking current.
  This is client-local state (`current: true` in
  client models), not published state or a badge. Clients without the feature ignore it (`current_when` in
  `requires` if a panel depends on it).

### Fallbacks (D29)

New row types, components and view kinds are progressive enhancements: every client shows something correct.
- **Rows and chips.** A row may carry scoped `requires: [feature]` and `fallback`: a row, a list of rows, or
  `"drop"`. A client that doesn't know the row's `type` (base types: item, toggle, header, separator, text, chips,
  select; namespaced types like `x.acme.table` need their feature) or lacks a scoped feature shows the fallback
  instead, applying the same rule (at most four levels). Without `fallback` the row stays a plain item, as before.
  Fallbacks apply before flattening, so filtering, selection and counts see what is shown; a fallback row without
  an `id` inherits the original's (`<id>~<n>` for list entries). A chip's fallback is a chip or `"drop"`.
- **Stand-ins (`requires_absent`).** The other direction: a row or chip with `requires_absent: [feature]` stands in
  for an enhancement placed elsewhere (a toolbar ⚙ chip for `title_actions`). A client with any of those features
  drops it; older clients ignore the field and show it, so nothing is drawn twice. Every candidate reached is
  checked, the declared one and each `fallback` within the four-level limit.
- **Views.** A view may carry `fallback: "<view id>"`. A client that can't render the view (unknown kind, or
  unmet outer `requires`) draws the first renderable view along the `fallback` chain (at most four steps, no
  cycles), else its labelled placeholder. Usually the fallback is a `panel` the extension publishes live, or a
  `terminal` running a program that draws the same thing. The pane keeps its identity: `args.context.view` stays the
  original id, with `shown_view` naming the view drawn. Popups and embedded references follow fallbacks too.
- Manifests declare a kind as `works_with: ["ui/<kind>@<major>"]`, never `needs` (the fallback is mandatory).

### Message blocks and folding (D29)

- **`message` rows** (feature `message`): `{type: "message", text, title?, body?, format?: "markdown", style?, fold?,
  copy?}`. They show a framed block: a heavy rule with `title` (else `text`), then `body` (markdown or wrapped) on a
  `┃` margin, then a closing rule. The frame is drawn in the row's `style`, default `heading`. Use it to set apart
  messages from other senders; ordinary messages stay plain text rows. A message row is selectable; Enter folds or
  unfolds it, and `copy` is what `client.copy` takes. Clients without the feature show the row's `fallback` (give
  one: today's plain rows), else a plain item with `text`.
- **`look: "card"`** (feature `card`) on a `message` row: the block sits on the palette's `card` colour across the
  row's whole width, with a padding line above and below and one clear column at each side. Its frame is not drawn
  (the title line shows bold, in the row's `style`) unless the row also says `frame: true`, which keeps the frame on
  the card. Use it to set apart entries by who wrote them (the agent pane: your messages on cards, the agent's
  replies plain, other agents' messages framed on cards). Clients without the feature, and unknown `look` values,
  draw the framed block; where a frame would mislead (your own messages never get one), give the row
  `requires: ["card"]` and a `fallback` (plain rows). The text client claims it and prints a card as its sender line
  and body (no background); the TUI and the OpenTUI client draw the background. For nested rows, the TUI fills
  from the row's indent, leaving the indent columns on the pane background; OpenTUI still fills the whole row.
  The Rust TUI renders all message variants with only the left `┃ ` margin on header/body/fold lines, in the
  existing row style: no horizontal strokes, corners or closing row. Card fill/padding remains; `frame` does not
  restore box strokes. In the Rust TUI, optional display-only `sender.verification` of `"matched"` or absent `sender`
  keeps that bar style, while `"claimed"`, `"unknown"` and every other explicit/malformed sender value use palette
  `dim` for the bar only (title/body styles unchanged, extra sender keys ignored; never authority).
  OpenTUI's paused renderer is unchanged.
  Shared model:
  `message_look(item, features)`; conformance: `panels.json` (`looks`).
- **`fold: N`** (feature `fold`) on a text row (wrapped or markdown) or a message: the client shows the first N
  lines and then "▸ M more lines". Enter, Space, → or a click on that line unfolds; "▾ less", ← or Enter folds
  again. Unfolded is client state per row id, initially the row's `expanded`. A folding text row is selectable.
  Clients without the feature show the whole text.
  Text rows may optionally set **`fold_style: "inline"`**: a two-cell `▸ ` marker precedes the first folded line,
  all body lines are indented by those two cells, and only the first N lines are shown. When more text remains,
  the last shown line is clipped as needed to end with `…`. Unfolding shows `▾ ` and the whole text at the same
  indent. Neither state adds a separate "more lines" / "less" row. Clicking the marker, or pressing Enter,
  toggles the same per-row fold state; a body click does nothing in the Rust TUI unless the row has its own
  `command` (see Copy and search).
  Rust TUI supports this optional presentation; unknown `fold_style` values
  and older fold-capable clients keep the ordinary fold-line presentation. OpenTUI supports numeric folding of
  wrapped/markdown text and message bodies using the ordinary “more lines” / “less” disclosure row. Its state is
  local per row ID, initially the row's `expanded`; Enter/Space toggle rows without their own command, Right/Left
  unfold/fold, and a disclosure-line click toggles. Message titles, frames and card padding stay outside the body
  line budget. OpenTUI does not implement the optional inline presentation: `fold_style:"inline"` and unknown
  values fall back to its ordinary disclosure row.
- Search and filter also match a message's `title` and `body`. `tests/fixtures/client/panels.json` checks
  selectability and matching. The Rust TUI implements both features; the text client too (`expand <row>`); the
  OpenTUI client supports numeric message folding with the ordinary disclosure row described above.

### Toolbar parts, frame status, inline buttons, the way back to the latest (D29)

- **Available, not used by bundled extensions yet** (kept as generic; reconsidered at the next cleanup pass if
  still unused): chips `align` and `short` below and panel `title_actions`. (`requires_absent`, under Fallbacks, is
  used: the agent pane's ⚙ stand-in for clients without `composer_buttons`.)
- **Chips `align: "right"`**: in a chips row (a toolbar's, typically), these chips sit at the right end of the
  line when all fit on one; otherwise every chip wraps in order. Buttons go left and filters right, on one line.
- **Chip `short`**: a short label (an icon, "/") used when the row's chips don't fit on one line.
- **Status items** (optional feature `status_chip@1`): an ordinary panel item may carry
  `display_hint: "status"`, `text` (the condition headline), `short` (optional, at most 16 characters),
  `style: "warn"|"error"`, an optional ordinary `command` + `args` action, and collapsed `children` (Details).
  An optional single `actions:[{label, command, args?}]` supplies the button label (e.g. Open testing); existing
  `text` labels are accepted too. With none, the button says Open and uses the item's command/args.
  If both forms are supplied, they must name the same action. No count field or duplicate inline copy is needed.
  Collection, ordering, counting, lifting and activation use the **same feature-resolved items as ordinary rows**:
  resolve `requires`, `requires_absent` and `fallback` first (Fallbacks, above), using this client's advertised
  features. A status item resolving to an ordinary fallback stays inline; an ordinary row resolving to a status
  fallback is eligible for lifting, with the inherited row id and the fallback's headline/action. Dropped items
  never contribute to the count or supply an action.
  Rust and OpenTUI lift these items from the current page's item flow into **one** bracketed control in the
  pane's top border, immediately before `title_right`. Unframed Stack children use the right side of the existing
  child title row, without moving its caret or status dot. The same whole-condition fit rule applies to both
  placements; a condition that cannot fit remains inline rather than disappearing. Its glyph resolves through the active icon set
  (`blocked` / `error`, fallback `⚠` / `✗`) and semantic palette; no producer colour or glyph is required.
  In the Rust TUI, an item's own `icon` resolves through the same icon set instead, with `icon_style` then `style`
  for its glyph ink; only an absent icon uses the severity glyph fallback. An own icon without a style uses
  neutral ink, not invented warning/error ink.
  For Stack input qualification, a lifted optional condition is represented by the painted title control,
  not a missing body row. Inline warning/error context, explicit `essential:true` requirements and the
  complete composer surface remain protected; lifting alone must not pause typing.
  Errors precede warnings; within a severity the last declared item is newest. Producers order items accordingly.
  The headline (or valid `short`, at most 16 Unicode code points, in narrow panes) may be followed by `+N` for
  additional conditions. Let B be the title's available label budget in display cells, **excluding the brackets**
  and after reserving borders, other controls and status text. Lift only if
  `width(glyph) + width(" ") + width(condition) <= B`, with the chosen condition shown **whole**. Try the headline
  or a valid short form (clients may prefer short in narrow panes); if neither fits, keep the item inline.
  Append ` +N` only if it also fits B; otherwise omit the count. Never ellipsize/truncate a condition to lift it,
  and never replace a fitting condition merely to make the count fit. Clicking it or invoking pane-scoped
  `client.panel {action:"status"}` runs the one item's action; several
  items open a small client-local Status panel, with each headline, action button and collapsed Details.
  Esc closes that panel. The bundled keys extension provides **prefix B → Status** on panel panes in every
  profile, including the prefix-menu entry; plain Enter remains row activation. With no status-presence field in
  `when`, the shortcut is also visible on empty panels and does nothing there. This binding is extension policy,
  not a client/core default. Actions retain the originating pane context, not a new core view's identity.
  The text client puts all status items and their numbered `do` actions in its heading/status area.
  No core API, transaction or persisted view is added. Unsupported clients ignore the hint and show the ordinary
  inline item with its ordinary action and children; do not publish a duplicate inline copy. A single item with
  no declared action opens Status with its Details already expanded (if present); no command is executed.
  Do not put the entire panel behind `requires:["status_chip@1"]` merely to use the hint.
- **Panel `title_right`** (and `title_right_style`, a semantic style): a short status at the right end of the
  pane's frame, e.g. an agent's "● idle".
- **Panel `title_actions`** (feature `title_actions`): `[{text, command, args?, input?} | {text, menu}]`. Small
  `[text]` buttons in the frame's top border, before `title_right`: no line of their own (an agent pane's ⚙). A
  click runs the command in the panel's context, or opens `menu` (entries as a row's `menu`: `{label, command,
  args?}`). For a key: `client.panel {action: "title", index?}` (the first by default). Entries without a label, or
  without a command or menu, are skipped; in a frame too narrow to show them they are not clickable. For clients
  without the feature, add the same button as a toolbar chips row with `requires_absent: ["title_actions"]`
  (Fallbacks), and keep the commands in the pane menu too (recovery, D15).
- **Lazy children** (feature `lazy_children`): a row with `has_children: true` shows an expander before its
  `children` are sent, and `on_toggle: {command, args?}` runs, in the panel's context with `open: true|false` added
  to its args, whenever the user opens or closes the row (expander click, ←/→, Enter on a row without a command).
  The panel then publishes the row with or without its `children`. Open state stays the client's own until a new
  publication explicitly sets `expanded: false` on an `on_toggle` row: that clears its local override on every
  page and detail panel, including unselected pages, so a refused opening never leaves an empty open expander.
  Page identity still follows its title across publication changes. Reconciliation does not invoke `on_toggle`; optimistic opening
  still works while awaiting publication. Collapsing a large place this way really shrinks what the panel publishes,
  which a window-local collapse can't. Clients
  without the feature ignore both fields and draw a plain row without children, so give it another way to open
  (e.g. an "Expand here" menu entry). The Rust TUI implements it.
- **Row `actions`** (feature `actions`): `[{text, command, args?, input?}]`. These are drawn right-aligned in the
  row as `[text]` buttons, before its detail and badges. A click runs the action in the row's context. Put the same
  entries in the row's `menu` for clients without the feature.
  In table overflow regions, declaration order supplies priority: prefer the first declared action inline
  before `+N`, dropping only columns allowed by their declared width priorities and preserving retained
  column minima (including the default fill minimum). If no first action fits, retain `+N` for all actions.
  Count only hidden actions; the overflow menu remains the complete row menu, including visible actions.
  Clients never infer action importance or State widths from labels.
  Optional row `suffix_position: "after_text"` puts its badges, detail and actions immediately after the text
  (left-to-right: text, badges, detail, actions), instead of at the far right. Any other/absent value retains the
  right anchor. The text keeps today's minimum room; when space is short this becomes the same placement and
  truncation as the right-anchored row. With `columns`, after-text means after the last padded cell, keeping
  suffixes aligned across the table. Action hit rectangles use the drawn positions. This adds no feature or
  `requires`; older clients and the text client ignore it and keep their existing placement/readable fallback.
  It does not affect `chips` rows (which have their own `align`). Rust TUI and OpenTUI implement it.
- **"↓ Latest · End"**: the client draws it at the bottom right of a following list (`follow: true`) scrolled away
  from its newest rows. A click or End goes back and follows again. Panels need nothing for it.
- Clients without these show chips in order with their full labels, the plain title, and no buttons (the menu
  stays). The Rust TUI implements them all; OpenTUI also draws `title_actions`. The text client does not draw
  title buttons.

### Formatted text and bottom-pinned rows (D29)

- **`format: "markdown"`** on a `text` row (feature `markdown`), or a message's body: a fixed subset:
  - `#` to `######` headings (`heading`, bold); paragraphs; `-`/`*` and `1.` list items (nested by two-space
    indents, continued by indented lines); `**bold**`; `*italic*` / `_italic_` (italic attribute, retaining the
    surrounding heading/bold style); `` `inline code` `` and fenced code blocks (`muted`). Code stays literal.
  - `[text](url)` shows the label, and bare `http://` / `https://` URLs show themselves, in the underlined `link`
    role. Bare URLs omit trailing sentence punctuation/unmatched closing brackets as terminal link detection does.
    The TUI and OpenTUI currently style these only: markdown links do not gain a click effect or bypass `links.open`.
  - `> quote` lines have a dim `│ ` bar and dim text, wrapping inside that bar; consecutive quoted source lines
    remain separate lines. A line containing `---` is a full-width `border` rule.
  - GFM pipe tables: a header followed by a pipe separator row (at least three dashes per cell, optional `:` at
    either end) and pipe-delimited body rows. Outer pipes are optional; escaped pipes and pipes inside inline code
    stay within their cells. `:---`, `:---:`, `---:` align left, centre, right (default left), including headers.
    Missing cells are empty; excess cells are ignored. Headers are bold, vertical separators and the rule below
    the header use `border`. Columns take their natural display widths, at least three cells each; each has a
    space on either side (including the outer margins). Only inner column separators (`│`) are drawn, with no
    outer vertical bars or `├`/`┤` ends on the header rule (`─┼─`). When too wide, shrink the widest column first
    (leftmost on a tie), down to three cells, cutting cell text at grapheme boundaries with `…`, measured as a
    whole string (including emoji presentation/ZWJ sequences), without wrapping or horizontal scrolling. Controls
    inside table cells are removed. Clients may disagree on cell widths for rare scripts/sequences outside the
    shared fixture, but cuts never exceed their column under the client's own width function and padding never
    underflows.
    If even that cannot fit (`6 * columns - 1` cells), show the table's literal source lines instead, clipped at
    the pane edge. Table selection copies the drawn aligned cells/separators, not the source pipes/markup.
  Everything else is shown literally. Shared layout (`tests/fixtures/client/markdown.json`): word wrap by display
  width, list markers `•`/`N.`, code lines indented two and cut with `…`, one empty line between blocks except items
  of one list. Rust, Python and TypeScript models check every fixture case; the TUI and OpenTUI draw these semantic
  styles. The text client keeps displaying the source text. Older clients keep quotes, `_em_`, links and `####`
  literal. The fixture's `since: "markdown-v2"` tags identify the extended cases, not skipped coverage.
  A client without `markdown` ignores `format` and shows the raw text;
  add `wrap: true` so that fallback wraps. `y`/copy actions still use the row's source `copy`; drag selection uses
  rendered text (Copy and search). At most 64 KiB per row; split long transcripts into rows.
- **`pin: "bottom"`** on a top-level row (feature `pin`): that row and its children are drawn below the scrolling
  list, in order, never scrolled away (at most half the panel) and never hidden by the filter; they stay selectable.
  Clients without the feature show them where they are, so producers put them at the end of `items`.

### Composer and multi-line prompts (D29)

- **`multiline: true`** on anything with `input` (feature `multiline`), with optional `max_bytes` (default 16 KiB,
  at most 64 KiB): clients with the feature open a multi-line editor; others their one-line prompt.
- **A composer row** (feature `composer`): `{type: "composer", id, text, command, args?, placeholder?, prefill?, rows?
  (1-12, default 3), max_bytes?, submit?: "Enter" | "C-Enter", autofocus?, clear_on_submit?, controls?: [select | chips row with an
  `arg` | button], send_button?, send_label?, fallback?}`. `send_button: false` hides the drawn Send (Enter still submits).
  Optional `send_label` is a nonempty string (default `Send`) labeling the submit button and editing key hint; it
  changes neither keys nor the invoked command. Older clients may ignore it. A
  **`button` control** (feature `composer_buttons`) is `{type: "button", text?, icon?, style?, command, args?,
  input?}`: one `[icon text]` button on the control line, in order; a click or Enter runs `command` in the panel's
  context and the draft stays. Clients without the feature skip unknown control types, so put the same command in
  a stand-in with `requires_absent: ["composer_buttons"]` (Fallbacks) or the pane menu. `text` describes it for base clients; give a `fallback` (an item with `input` and
  `multiline: true`) so they can still send. Clients draw the draft (or placeholder) and a control line: each
  control's choices (a select opens its options; a chips row shows each chip, the checked one is the default) and
  Send. Choices and the draft are client-local per row `id` until Send, which invokes `command` with `args`, the
  controls' values (by `arg`) and `text`; by default the draft clears only after a successful command reply.
  **Queue-first opt-in:** `clear_on_submit:true` clears the editor immediately on submit, before a reply, and
  leaves it editable for another draft. The command owner publishes its actual queue/outcomes through live content;
  clients never invent a shared queue or infer delivery from an OK reply. Replies cannot erase a newer draft.
  The bundled agents extension records literal `agents.send` (including CLI `vqro run agents.send`) and
  message-box submissions in the same bounded live ledger. Send replies carry `delivery`; read
  `agents.delivery_status {resource,delivery}` before considering another send. It returns the retained
  `stage` and corresponding `outcome`, without sending or changing the target. The ledger records the
  core-authenticated submitting principal, never a body-supplied identity. Only that principal or the current
  configured workspace owner may look up or act on a retained delivery; absent/undeclared identity does not
  authorize a lookup. Other principals receive the same unknown/not-retained error as a missing id, without
  delivery metadata. This scopes these commands, not the deliberately shared workspace/live publications.
  Passing an existing `delivery`
  to `agents.send` or `agents.compose` is a status lookup only, even while the original request is in flight.
  Unknown/pruned ids refuse with an indeterminate outcome, never a new native send or proof of non-delivery.
  No durable deduplication is promised across extension restart or ledger pruning. A deliberate new delivery
  uses a new id; `agents.send_retry` creates one only for rejected/unknown entries (unknown requires explicit
  duplicate-risk confirmation), and returns status without resending an already admitted entry.
  Retry keeps the visible queue-row identity while retiring the prior retained attempt and minting a new native
  delivery id. `agents.send_edit` opens a prefilled popup composer (text focused, cursor at the end).
  Only locally held Waiting-for-mode entries offer **Save**, which replaces the local row without a native send.
  Failed/unconfirmed entries offer **Send again**, replacing the same row using `replace_delivery` with current
  principal/resource/session/inventory fences. Already handed-off/accepted/native-queued rows offer no Edit;
  a changed/delivered target refuses with a next step and leaves the edited draft in the popup. A resend's earlier
  attempt may still arrive: replacement is not cancellation or evidence of non-delivery. Retired/stale replacement ids
  refuse rather than becoming fresh submissions. Cancel sends nothing and leaves the main draft untouched.
  **Local queue dismissal:** `agents.queue_dismiss {resource, states?:["failed","not_sent","unconfirmed","settled"],
  preview?:bool, confirm?:bool, selection?:[{delivery,revision}]}` clears only local reporting rows owned
  by the submitting principal or current owner. Defaults remain `failed`, `not_sent`, `unconfirmed`: rejected,
  rejected/cancelled, and unknown reports respectively, excluding OK command reports. For **message rows**, echoed
  or positive native admission/observation evidence is never dismissible, even after placement loss changes the
  label to unknown; Waiting and delivered message rows remain. **Command reports** are different from pending
  native work: settled native failures may be cleared despite earlier acceptance; explicit `settled` selects only
  settled command reports, including Compacted/Done/No change, never message rows. OK command pin retirement on
  same-pane submission or after600s remains separate from explicit Clear and bounded history pruning.
  Unsettled No answer command reports may be cleared even after observed progress, but only through the existing
  Cancel-default confirmation: **may still finish in Pi — clear anyway?** (generic runtime wording when not Pi).
  Cleared commands retain bounded operation correlation while retained; unsettled cleared reports are hidden
  and may leave bounded reporting with a counted gap. Eviction never cancels native work or replays input.
  A late actual native result updates retained history only, never repins or resends. Cleared final reports may be
  pruned as bounded history. Clearing reporting does not release native mutation fences or guarantee ledger capacity.
  Preview returns `would_remove` and ready-to-invoke `apply_args`, containing exact delivery ids and monotonic row
  revisions (opaque decimal strings). Scripts must pass `apply_args` unchanged; `confirm:true` without a snapshot
  refuses. New, missing or changed matching rows cause atomic stale refusal, including delivery meanwhile, ABA,
  command-only reporting changes or pin retirement; nothing is partly cleared. Direct failed/not-sent clearing
  without an earlier preview remains one locked operation. Identical observations or already-retired pins do not
  churn revisions. Unknown selections get one Cancel-default question. Results list `removed` and a one-line
  `message` with a next step. Header **Clear** keeps failed/not-sent/unconfirmed defaults. This command never sends,
  replays or calls `agent.queue`; `agents.clear_queue` retains its separate native queue-clear meaning. Clearing
  message reporting does not prove non-delivery; a later native user message can still appear.
  Local command/loading refusals happen before ledger admission and show one input-local line, not a queue row
  or failure chip. Explicit core/provider `outcome:"rejected"` is no-effect evidence even without an SDK `sent:false`
  flag; an error kind alone still is not.
  Losing current placement evidence does not erase the retained native ACK: status can report
  `outcome:"accepted",stage:"unknown"`, and that entry remains ineligible for Retry. Positive admission
  from asynchronous receipt/echo observation is retained just like a synchronous ACK; a weaker reply,
  timeout or disconnect cannot erase it or enable a fresh-send Retry.
  A failed post-send `ui.notify` cannot change the native send outcome: the reply retains its delivery and
  native evidence, adding `notification:{outcome:"failed",kind}`. Likewise a failed final composer publication
  adds `publication:{outcome:"failed",kind}` without erasing the ledger's admission. A local SDK error's
  `sent:false` applies only to that failed RPC, not to an earlier native send; “not sent” requires proof that
  the send itself was not admitted. Coordination uses its own existing `coord.inbox.get {delivery}` and
  submission/operation deduplication; CLI forwarding does not add a second notification or replay.
  No per-message reply/unknown status is retained in this composer's footer or command bar: outcomes belong to
  the owner's live queue entry and can change with late evidence. On a failed queue-admission transport, retain
  individually addressed submitted-text copies for explicit `client.composer {action:"recover", submission?}`;
  never automatically restore or resend them. Each reply settles only its own copy, in either reply order.
  Successful admission (including a failure reply identifying its published queue entry) releases that copy;
  a pre-admission failure retains it as unconfirmed. Per composer, at most 16 copies / 256 KiB of source text
  are retained. Full recovery admission refuses the next send whole, leaving its draft untouched. Recover with
  no id chooses the only copy or lists explicit Edit targets; `forget {submission}` removes only that local
  copy, not a queued send. Disconnect preserves copies as unconfirmed. This is bounded local recovery, not
  durable send history. Other composers keep the following default behaviour.
  Sending is client-local, with no wire change: on submit immediately show **Sending…** in the composer's dim
  hint/controls line, retaining the draft, target and control values. That composer is read-only until the reply;
  repeat Enter, Send clicks and `client.composer send` are refused with “still sending…”, never another invoke.
  Other panes, navigation and recovery keys remain live; the UI does not wait synchronously. An error ends
  Sending, retains the unchanged editable draft and shows the error. A disconnect, core restart or reply timeout
  ends Sending and retains the editable draft with **Outcome unknown — not resent**; late replies from the old
  connection cannot clear it or apply reply hints. Nothing automatically replays a send. Sending is not a claim
  of sent/delivered/accepted: only the command's actual reply reports the outcome (D10). If an OK reply supplies
  a nonempty string `message`, `notice`, `status` or `outcome` (in that order), show that text in place of Sending
  until the next keypress in that composer. Unknown outcome strings remain readable as supplied, not promoted
  to delivery claims; a popup-only reply has no fabricated send status. Draft identity includes the detail owner
  and row, independently of which detail is selected: navigating away and back preserves the draft, cursor and
  pending guard, and an offscreen reply settles that same draft. Filtering, folding, page changes and routine
  content publication do not close a declared input box. The publisher MUST change the composer row ID when
  its target session/incarnation changes. Routine command/argument fence revisions for the SAME target keep
  the row ID and the local draft; submission uses the current declaration's arguments, with the publisher's
  normal identity/admission checks unchanged. A client must not guess target identity from arbitrary arguments.
  Removing a composer row or its occurrence retires its input identity: preserve a nonempty draft or pending/
  unconfirmed send copy-only under its old occurrence/detail-owner/row/send identity, and report once that
  the draft/outcome was retained. Recovery offers explicit local Copy, never automatic send or draft transfer.
  A newly declared row (including a later same-ID replacement) starts fresh from its own declaration, not the
  retired draft. Replies may settle the exact retired input, but cannot clear a newer draft or apply popup,
  focus or close hints. This retention is volatile client-local input state, not a durable archive or native
  delivery claim; nothing is replayed. Retired recovery is **Copy-only** until explicitly removed or the window
  closes; no old command arguments, selected mode or submit token transfer to another input. Report pending
  send outcomes as unknown rather than claiming rejection.
  The Rust TUI uses ONE inset `╶──╴` boundary in the `border` role above a surface-filled draft; no lower or
  control-line rule. Draft text uses `text`, the placeholder uses `dim`, and a single dim controls/status line
  follows the draft (including Send when present); its key hint appears only while editing. Active compact
  Stack inputs use the same boundary/fill; an unusable tiny input retains explicit read-only recovery, not a
  fake editable surface. Heights, copy and hit regions exclude boundary chrome from draft text.
  Composer option pickers float at least two rows clear of their whole input surface. Logical row/detail-owner
  identity resolves against fresh painted geometry after resize/Stack movement. When no complete owner or
  safe choice viewport exists, a modal refusal retains Esc/recovery and blocks choice activation; resizing
  never replays a refused key. No producer field or new capability is needed. Other clients may present the
  same controls differently.
  Keys while typing
  (`tests/fixtures/client/composer.json`): Enter sends (`submit: "C-Enter"` swaps), Shift-Enter (where the terminal
  reports it), Alt-Enter and Ctrl-J add a line, arrows/Home/End move, Backspace/Delete edit, Esc leaves with the
  draft kept, Tab moves to the controls; a paste is inserted (refused whole over `max_bytes`); the prefix key always
  wins. **Input history** is volatile client-local state per input identity (occurrence/detail-owner/row),
  not workspace state, a transcript or delivery evidence. After local submission guards pass, before invoking
  the command, record trimmed nonempty submitted text, suppress consecutive duplicates and retain the newest
  100 entries. Send arguments remain literal and unchanged. Each entry is bounded by the existing input limit
  (at most 64 KiB); oversized submissions (including oversized prefills) refuse whole before invocation,
  recovery admission or history mutation, and history recording independently rejects source text over 64 KiB.
  No new disk persistence or transcript reads. Another client/window, client restart, or a
  new input identity starts with empty history; hiding/folding preserves it. Session/incarnation replacement
  never transfers history or drafts. Unknown/rejected outcomes do not remove submission history.
  Up/Down move through visual rows first (hard lines in the line-oriented text client). At the top visual row,
  Up on a nonempty draft first moves to the hard-line start; Up from column zero, an empty draft, or while
  already browsing recalls the previous entry. At the bottom visual row, Down recalls the next entry while
  browsing; otherwise it moves to hard-line end. Up recall positions the cursor at text start, Down recall at
  text end. First recall snapshots the unsent draft and cursor exactly; Down past the newest entry restores
  both. Oldest/newest boundaries are no-ops. Recall over the current input limit refuses whole without changing
  draft, cursor or browsing position. Successful typing, deletion or paste exits browsing: the displayed edited entry
  becomes the new draft and the saved draft is discarded; refused/ignored edits preserve the saved draft and
  browsing position, and stored entries never change. Esc leaves editing
  with displayed draft and browsing position kept. Recall changes text only, never controls, targets or send
  arguments, and never invokes a command. Tiny/paused input guards apply before recall; scoped bindings and
  recovery prefix keep precedence. This matches installed Pi's editor navigation/storage semantics, except
  Pi also seeds history from session user messages on initial render; vqro does not seed from conversations.
  On the row: Enter, Space or `i` starts typing; Left/Right walk the controls. `autofocus: true` starts
  typing when the pane gains focus. The text area starts at one visual row and grows with the draft up to `rows`.
  Graphical/terminal composers soft-wrap words by display width, breaking oversized words only between graphemes;
  hard newlines always start a row. Beyond `rows` the draft viewport follows the cursor. Clicks position the cursor
  in that visual layout; Up/Down move by visual rows when wrapped (otherwise the existing hard-line movement),
  while Home/End remain hard-line operations. Copying joins soft wraps without inserting newlines or changing
  draft whitespace. The line-oriented text client does not need a visual draft layout. The
  key hint names the new-line key that works: Shift-Enter when the terminal reports it (the Rust TUI asks for
  keyboard disambiguation while a composer or multi-line prompt is being typed in), else Alt-Enter; Ctrl-J always. While typing,
  the wheel and PgUp/PgDn scroll the rows above the composer (the conversation); scrolling stops `follow` until a
  key is typed or the view is back at the end.
- **`client.composer {action, panel?, row?, ...}`** (client-local): `focus` (start typing in the panel's composer),
  `set {arg, value}`, `send {set?: {arg: value}}` (set values, then send the draft),
  `previous` / `next` (recall submitted text independent of cursor position, never send; the text client exposes
  `history <row> up|down` for these actions),
  `edit {text}` (copy text into an empty input and focus it, no send), `recover {submission?}` (explicitly edit
  a queue-first submission whose admission reply was not confirmed; omitted id opens its local chooser),
  `forget {submission}` (discard only that recovery copy, never cancel/retry input). Edit/recover refuse to replace a nonempty
  newer draft, a closed input or text over its limit. TUI/OpenTUI resolve a popup's declared view or `@popup`
  to its displayed input state, not an invisible second editor. Successful Edit/recover transfers keyboard
  focus to that input (leaving a history popup for a pane); refusal leaves existing drafts and overlays alone.
  A command can return the same arguments in `client.composer` as a reply hint; it acts only in the invoking client and grants no authority. Bindings use
  send (for example, send as steer).
- While typing in a composer every key edits the draft: `/`, `[`, `]` and Tab-to-detail are text, not panel keys.
  `follow` tracks the last selectable list row, never toolbar or `pin: "bottom"` rows; a selection on a pinned row
  (the composer) stays there while the list keeps its end in view.

### Copy and search (D29)

The Rust TUI supports mouse text selection in every panel, including sidebar panels, list/detail panes and
popups (client behaviour, not a new extension feature). Press-drag-release selects the visible rendered text,
with a reverse highlight; release copies it through the same OSC 52 path and status notice as terminal selection
when `doc/settings/tui.copy_on_select` is on (default). A double click selects a word, a triple click a line
(joined across plain-text wraps). In the Rust TUI, a plain left press-and-release anywhere on a **closed row
with children and no own `command`** (including lazy parents) opens it without row selection, focus, scroll-mode
or editing changes; dragging still selects text and never opens it. A closed panel disclosure paints a blank
two-cell gutter; an open one paints ▾ in the same hit area. An opened parent's body stays a selection surface:
it closes only through that disclosure target or the keyboard. Stack layout header triangles are unchanged.
**Passive text/message folds** (`fold: N` without children) and **passive text rows** (`type: "text"` with no own
`command` and no nonempty `actions`), including read-only log text, keep body clicks inert: no row selection,
activation, folding or copy. A row with its own `command` keeps click = select + run even when it has children
(for example sidebar workspaces, tabs, panes and agents). Inline `actions` and `menu` entries do not count as the
row's own command. The existing disclosure targets still toggle: the two-cell gutter (blank when closed, ▾ when
open), inline-fold marker, or the unchanged non-inline "▸ M more lines" / "▾ less" line. A `type:"header"` with
children is a structural group: always open regardless of `expanded` or saved open state, with no disclosure or
click/keyboard toggle; its children retain their existing depth (no extra indent) and `child_table` layout.
An expander click changes only open state:
no row selection, list/detail focus change, activation, scroll-mode change or editing change. Inline buttons, chips and cell actions keep
their ordinary click behaviour. Double-clicking a commandless foldable or passive text row selects/copies only
the word without selecting or highlighting the row; triple-click line selection and drag-select/copy are
unchanged. Right-click still selects the row for its menu (including non-focusable passive text), and keyboard
behaviour is unchanged. A selected text row (plain or markdown, including parents and folds) whose whole
laid-out body has more than one line is highlighted across its full drawn width on every drawn line, including
indent, marker columns and blank cells. It remains a card when folding or viewport clipping shows only one
line. A genuinely one-line body keeps its previous span-only selection look, including untouched trailing
blank cells. Selection adds no padding lines and never changes wrapping or height; there is no selection
gutter or thin bar.
Right-click row menus capture the target row id as context `row` and its list/detail
scope as `panel_pane`, plus the owning list row id as `panel_detail_owner` for a detail menu. Row-targeting
client commands use that identity rather than a selection normalized by a later redraw. If the owner is no
longer the displayed detail (even if it still exists in the list), or the owner/child has disappeared, the menu
item refuses with a message; it never acts on a different or hidden owner, switches selection, or falls back
to another selected row. Non-foldable text rows with
actions and all other non-foldable rows keep their ordinary click behaviour. These click rules are TUI-only;
OpenTUI parity is separate. A drag never activates the row it
started on. Copy uses the rendered text, not source markdown or a row's `copy` override, omitting
panel borders, scrollbars, message frames and ordinary row icons/buttons. Plain-text wraps join with spaces
(or no space within a split word), paragraphs and rendered markdown lines with newlines. Selection is limited
to the current visible pane. Unrelated row updates and spinner animation preserve selections and in-progress
presses/drags; a live tail does not scroll the selected text away. Rendered lines retain their panel row identity,
so another row growing above them does not cancel selection. A change to a selected rendered row ends the
selection with `selection ended: the text changed`. A cancelled press still consumes its
release, without copying stale text or activating a replacement row. Dragging does not autoscroll.

The Rust TUI rebases a panel's reader anchor before clamping its line offset to
`max(0, measured_content_height - effective_viewport_height)`. Collapse, removal and a taller viewport cannot
leave fitting rows hidden above an obsolete offset, including an empty list. A geometry clamp does not request
Latest or resume following; surviving row/intra-row anchors remain stable where the resulting offset is valid,
including on growth and unchanged content. Sidebar, ordinary panels, detail panes and popups share this path.
Other clients may ignore mouse text selection. Ctrl-C is not a copy binding; an outer terminal's own selection
can usually be reached with Shift-drag when mouse capture is enabled.

- **`client.copy {text?}`** (client-local): copies `text`, or the selected row's `copy` field (else its `text`), to
  the clipboard through the terminal (OSC 52). Terminals report nothing back, so the notice says what was sent
  ("sent N characters … some terminals ignore it"), or that the terminal did not report support and nothing was
  sent (OpenTUI checks). Bind it as a pane key (`y`); give rows a `copy` field when their shown text is not what to
  copy (a whole message, a tool's output).
- **`search: true`** on a panel (feature `search`): `/` searches instead of filtering. Each typed change jumps to
  the first match; Enter keeps the search, `n`/`N` step to the next/previous match (wrapping), Esc ends it; the
  status line shows `/query  2 of 5  n/N  Esc`. Matching is the filter's (text, detail, description, summary,
  tags; case-insensitive) over every selectable row on the page, **collapsed rows included**: showing a match opens
  the rows around it. Toolbar and bottom-pinned rows are not searched; an active filter still applies. Clients
  without the feature filter on `/`, which still finds things. `client.panel {action: search | search_next |
  search_prev}` do the same from bindings. `tests/fixtures/client/panels.json` (`state.search`) checks the matches.

### Optional list with detail (`list_detail`)

Any panel, or individual page, may carry `list_detail: {requires: ["list_detail"]}`. Its ordinary `items`
remain a complete plain-list fallback. A selectable row may carry `detail_panel: {title?, requires?, toolbar?,
items: [row]}`. Selecting it shows that content beside the list at wide widths, or below it at narrow widths.
These are ordinary rows/actions, not an extension-specific client screen. `list_detail` enhancement requirements
are scoped inside that object: an unknown requirement disables the enhancement, not the fallback list. Do **not**
put this optional feature in the outer panel's mandatory `requires` if older clients should retain the list.
Older clients ignore the extra objects; row `menu` actions can provide the same controls in the plain list.

- Selection, pane focus and each pane's scroll are per-client state. Detail scroll/selection resets when the
  selected row id changes, not on a status refresh. List clicks select without running the row command; clicking
  a toggle's checkbox, or Enter/Space on the list, explicitly activates it. Detail actions activate normally.
- Tab/Shift-Tab switches list/detail focus. Within either pane arrows retain normal tree/chip semantics.
  **The focused pane is a full panel:** `[`/`]` select the focused pane's own `pages` (the detail's, when it has
  them; otherwise the outer pages); PgUp/PgDn moves by the visible selectable-row count; Home/End selects
  first/last; `/` filters the focused pane; `f`/`s` cycle its facets and sort (below). The focused pane shows its
  matching `n of m`, visible row range and a scrollbar; scrolled groups retain a readable header.
  `client.panel {action, pane?: "list"|"detail"}` acts on the named pane, by default the focused one.
- `/` filters over text, detail, description, optional `summary` and string `tags: [...]`. Header rows
  with expanded children form groups and remain when descendants match. Headers/toolbars do not count as results.
- Text rows may use `wrap:true` (feature `wrap`) for plain word-wrapped paragraphs and `focusable:true` for
  keyboard reading/scrolling; they remain inert unless they explicitly carry a command. Styles stay semantic.
- A panel may carry `follow: true` (feature `follow`, e.g. a log tail): while the reader's selection is on the last
  row, or before they move, new rows keep it on the last row; moving up or scrolling by hand stops following,
  returning to the end resumes it. Clients without the feature show the same rows from the top.
- Mouse wheel scrolls the detail text independently. A keyboard activation after manual scrolling first reveals
  its selection rather than invoking an off-screen action. The prefix menu remains reachable inside popups and
  while filtering, regardless of extension failure.

Illustrative row (inside an enhanced panel/page):
```json
{"id":"record-a","text":"Record A","description":"One-line summary","tags":["example"],
 "command":"example.open","detail_panel":{"title":"Record A","requires":["wrap"],
 "items":[{"type":"text","text":"A short explanatory paragraph.","wrap":true,"focusable":true},
          {"text":"Open","command":"example.open"}]}}
```

### Compact panel chrome (optional)

Panels, pages and nested `detail_panel` objects may declare these generic rendering hints. The active page
wins over the panel, including an explicit disabled value. Unknown values are ignored. Do not require these
features for a usable fallback: older clients retain the ordinary page bar, facet lines and list/detail footer.
Rust TUI and OpenTUI support them; the text client ignores the chrome and keeps readable rows/tree/actions.

- `compact_header: {title: string}` (feature `compact_header`) adds one row **below the page tabs**: title,
  an editable text-filter field (`/`, or click), and one matching/total count. With no filtering it shows the
  total alone; with filtering, `matching/total`; when scrolled/paged, `matching · first–last` instead. Counts
  exclude headers, separators and pinned rows. The header replaces the separate active-filter line.
- `compact_facets: true` (feature `compact_facets`) replaces expanded facet/count lines with one selected-value
  dropdown per facet (`Label: value ▾`), and one Sort dropdown (including given order). Each uses the ordinary
  menu overlay and `client.panel facet/sort` actions. At widths below 96 cells controls wrap at two per row;
  otherwise they wrap when needed. `/` filters; `f` opens a facet chooser (facet, then value), so every facet
  remains keyboard-reachable without new shortcuts; `s` cycles Sort as before.
  `client.panel {action:"compact_menu",index}` opens the indexed control (zero-based, facets then Sort),
  with the usual `pane` targeting. Facet/sort/text changes preserve the selected row identity while visible; otherwise the
  first visible row is selected. Choices remain local to the client, never transactions.
- `list_footer: false` (feature `list_footer`) hides only the list/detail count/range/help footer; it does not
  hide the global badge, prefix/recovery controls or scrollbars. A compact header can own the single count.
- Nested detail headers honor existing `title_right` and semantic `title_right_style`, reserving room for the
  badge without painting over the title. Unknown style names use the ordinary palette fallback.

Row badges retain declared left-to-right order. Width-constrained packing reserves the final badge first;
leading badges and label/detail text may truncate or drop before later badges. An optional badge
`priority: "status"` reserves that badge before informational badges, row detail, inline actions and preview
room: shorten/drop the preview first. Column priority/min-width declarations determine which cells drop;
producers put low priority on time so it drops before the preview. If the full badge cannot fit, optional badge
`icon` supplies its one-cell fallback through the existing icon resolver (including active sets and text fallbacks).
Missing/invalid/wider icons use neutral `…` clipping, never an invented `blocked` state or an agent-status dot.
The compact glyph keeps the badge's semantic style. A badge hint still retains one explicit `?` control.
Multiple status badges reserve space last-first, retaining declared display order.
This is producer-declared importance, not client lifecycle policy; semantic `style` alone does not imply
importance. Absent or unknown `priority` values retain existing packing. Older clients ignore this optional
hint. Text clients retain their ordinary readable badge text without width-constrained packing.

Below60 available columns, Rust ordinary item/toggle rows with a declared tree body move inline `actions`
to the end of that opened body. A group-local table's valid `max_width` also counts as available row width.
Closed bodies add no action lines; producers retain the complete actions in the row's `menu`. Rows without a
declared body keep their ordinary rendering; the client never invents a body or changes an activation policy.
Action bars reuse chip packing/wrapping, preserve the original row id/action index/command/args/input, and do
not create model rows or change counts. Text rows gain no new inline-action behavior. This is optional client
presentation, not a new `requires` flag; older clients retain their existing inline rendering.

Collapsible “More” sections need no new widget: use ordinary tree rows with `expanded:false` and readable
children. Every action and warning must remain available in the ordinary fallback. None of these hints changes
selection activation, explicit toggles, confirmations, safe mode, extension naming or lifecycle policy.

### Facets, sort and columns (D29)

Any panel, page or `detail_panel` may declare these; they are per-window view state like the filter (never saved,
never sent to the extension), applied by the client model (`rows_for`) after element fallbacks: facets and the text
filter, then sort, then tree expansion, then `pin`. A page's declaration wins over its panel's. Each degrades to the
given rows in clients without the feature. Fixtures: `tests/fixtures/client/panels.json`.

- **Facets** (feature `facets`): `facets: [{key, label?, values?: [{value, label?}]}]` on the panel; rows carry
  `facets: {key: value | [values]}`. The client draws a line `Show: All n · value n …` above the rows (after the
  `toolbar`) and shows only rows whose `facets[key]` equals (or contains) the chosen value of every chosen key, AND
  the text filter. Groups stay while a descendant matches. A count is the number of rows that would show if that
  value were chosen, given the text filter and the other keys' choices; headers, separators, toolbar and `pin:
  "bottom"` rows don't count (and pinned rows are never hidden); rows without the key count only under All.
  Without `values`, values are collected from the rows in first-seen order. `f` cycles the first facet (All, each
  value, All); `client.panel {action: "facet", key, value?}` chooses one (no value: All).
- **Sort** (feature `sort`): `sorts: [{key, label?, desc?, default?}]` on the panel; rows carry `sort: {key: string | number}`.
  The given order is always the first choice. Sorting is stable and per sibling list (top level, and each node's
  children); `header` and `separator` rows stay put and split runs, so groups survive. Numbers come before strings,
  strings compare case-insensitively, `desc` reverses keyed rows, and rows without the key stay last. The client
  shows `Sort: <label>` in the same line; `s` cycles; `client.panel {action: "sort", key?}` chooses (no key: given).
  Optional `default:true` selects that sort only when a panel/page is first shown. At most one should be marked;
  if several are marked, the first true value wins. Absent/unknown values keep given order. Later choices,
  including an explicit Given choice, remain client-local and are not reset by republishing content. Older
  clients ignore this hint; publish rows in the desired initial order when their fallback must match.
- **Columns** (feature `columns`): `columns: [{label?, width?: cells | "fill", align?: "left"|"right",
  min_width?, priority?}]` on the panel; rows carry `columns: [text…]`. Widths are terminal cells (wide CJK and
  emoji characters take two): a number is fixed, absent is the widest cell or label (at most a third of the width),
  `"fill"` columns share the rest; one-cell gaps; long cells are truncated with `…`; badges still go at the right
  edge. A cell is always drawn on one line: a line break shows as `⏎` (`\r\n` once, trailing breaks dropped) and
  any other control character as a space, before sizing and truncation; the full value stays in the row's data,
  so put it in `detail` or a copy action when the whole text matters (a multi-line command). A table row's
  `description` stays its second line but starts under the first shown `"fill"` column (else the widest) with `↳ `,
  so it reads as that row's note, not as stray text between rows; with under 12 cells left there it starts at the
  row's usual description indent. **Columns degrade by width:** while a column with `min_width` (a non-negative integer) would get less, the
  shown column with the lowest `priority` (a number) is dropped, the rightmost first among equals; that may be the
  short column itself. Columns without `priority` are never dropped, so a short column with nothing left to drop
  stays short. A narrow pane thus keeps a readable title rather than squeezing every column. A header line shows when any column has a label. `text` stays required and is what clients
  without the feature show, so write it as a readable join (`"command · agents.abort"`). A row may add
  `column_styles: [style|null…]`, parallel to `columns`: a semantic style per cell (e.g. `["ok", null, "link"]` for
  ✓, a plain name and a path), drawn over that cell's text only; missing or `null` entries keep the row's style. It
  needs no feature: clients without it (today the text client) draw every cell in the row's style.
  **Uncertainty hints** (optional feature `column_hints` for column anchors only): rows can add
  `column_hints: [string|null…]` parallel to their cells. A cell carries its plain value; the client draws ONE
  warn `?` immediately after the first valid hinted cell. If no column hint exists, the first badge `hint`
  wins, then the row's `hint`. Badge and row hints need no feature flag: they add display-only explanation,
  not state or actions. Use a short single-line hint (about six words); controls/newlines become spaces.
  Clicking the mark or its independent keyboard focus stop + Enter toggles ONE dim line below that row.
  Ordinary row focus/selection never opens it; changing selection or retiring/replacing its target closes it.
  A non-focusable structural header can still expose a hint control without becoming a toggle/action row.
  Message rows do not generate row-hint marks: producers retain their literal uncertainty text and use Details.
  Hints never change values, callback arguments, authorization, search/sort or delivery/acceptance facts.
  Individual `chips[i].hint` is currently ignored; use a chips row's own `text` + row `hint`, or picker option hints.

  A column-hinted row declares `requires:["column_hints"]` and an element `fallback`: the same row without
  `columns`/`column_hints`, whose required `text` retains the literal uncertainty (e.g. `11:14 alice?: preview`).
  Rust advertises `column_hints`; older clients that support columns but lack this feature still take that
  fallback, as does the text client. Rust also retains the declared readable fallback if its chosen anchor
  column cannot fit. Clients never parse names/bodies or move a mark to invent a different uncertain value.
  Row/badge hints are optional enhancement data; OpenTUI may ignore them. Text listings expose optional
  explanations through their existing explicit `?` disclosure. Keep the state itself readable without hints.

  **Cell actions** (optional feature `column_actions`): a row may carry
  `column_actions: [action | [action…] | null…]`, parallel to its `columns`. An action is an ordinary
  `{text, command, args?, input?, prefill?, pick?, options?}` action. Left-clicking that cell runs it through the
  ordinary row-action path, with that row selected and in its panel's context. An array opens a small
  mouse-positioned menu, labelled by each action's `text`, without a filter line. Hit rectangles cover the
  visible cell (including its padding), never column gaps, dropped columns or adjacent detail/badges/actions;
  the rest of the row retains its usual click behaviour. Missing/null entries are plain cells. Rust TUI supports
  panel and `child_table` columns; OpenTUI supports both as well. Clients without `column_actions`, including
  the text client, ignore it
  and show plain cells; it is optional enhancement data, not a required feature unless the panel needs it.
  **Column sorting** (optional feature `column_sort`): a column spec may add `sortable: true`. Clicking its label
  in the client-drawn panel header cycles ascending → descending → given order; the sorted label shows `▲`/`▼`.
  A `child_table` instead marks its ordinary header child with `table_header: true`; only that row's sortable
  cells become controls. Sort state is client-local, per panel or child-table group id. Only data rows carrying
  `columns` reorder; headers, non-data rows, toolbar and pinned rows stay put. Each row's entire subtree moves
  with it, preserving row identity, hit targets and selection. Ties keep given order. Rows may supply
  `column_sort: [number|string|null…]`, parallel to `columns`; absent that array, cell text supplies the values.
  An explicit array's null/missing entries sort last in either direction. Two numeric values (including text
  that parses as a finite number) compare numerically; numeric values come before text, which compares
  case-insensitively. A column click replaces the panel's `sorts` choice; choosing a `sorts` entry clears column
  sorts. Without `column_sort`, clients ignore these fields and retain the ordinary header and given order
  (unless another supported sort is selected). Rust TUI and OpenTUI support panel and child-table headers;
  the text client ignores column sorting.

- **Group-local tables** (feature `child_table`): a tree item may declare
  `child_table: {columns: [column-spec…], max_width?: positive-cell-count}`. Its immediate children carrying
  `columns: [text…]` share that schema, overriding panel columns; deeper descendants and unrelated rows are
  unaffected. Column sizing and narrow-width dropping follow `columns` above, reserving room for row actions,
  detail and badges. `max_width` bounds the entire child row, including its indent and actions, to keep actions
  adjacent to a compact table in a wide pane; it is clamped to available width. Absent/invalid bounds use available
  width. Empty/invalid schemas are ignored; unknown fields are ignored. Headers are ordinary child rows with
  column cells (not automatically inserted), so they scroll and fold with their group. A `table_header` row's
  `detail`, when supplied, labels the allocated inline-action region. Table cells and inline actions are rendered
  for ordinary rows and `text` rows alike; text disclosure markers participate in the shared column prefix.
  Published row types, ids, copy and activation semantics are unchanged. This is an **optional rendering enhancement**: retain readable row `text`, and do not add it to
  panel `requires` unless the panel genuinely cannot function without alignment. A panel whose table is essential
  can declare `child_table` in `requires` using the usual required-feature guard.
  **Client coverage:** Rust TUI and OpenTUI render it, including per-cell styles and ordinary sibling pager
  rows (pagers are not aligned as data cells). The text client does not advertise `child_table` and ignores its
  layout metadata, showing the ordinary readable tree rows and its existing menu/copy/open mechanisms where
  supported. Conversation panels remain usable: no unsupported-panel notice just for an optional inline table.
  Alignment and bounded action placement deliberately degrade in those clients. This is a rendering-only
  extension, not a new conversation/tool-specific primitive.

Illustrative panel:
```json
{"facets": [{"key": "kind", "label": "Show"}], "sorts": [{"key": "name", "label": "name"}],
 "columns": [{"label": "kind", "width": 9}, {"label": "name", "width": "fill"}],
 "items": [{"text": "command · agents.abort", "columns": ["command", "agents.abort"],
            "facets": {"kind": "command"}, "sort": {"name": "agents.abort"}}]}
```

### Client rendering under load

The TUI coalesces background invalidations to a 60 fps frame budget; input-triggered UI changes remain immediate
and keyboard input takes priority over queued background work. Output of the stream just typed into, within 100 ms
of the input (the program's echo or answer to a key), is drawn at once like the key itself, not held for the
frame budget (typing echo: about 23 ms before, about 6 ms after; `tests/latency_typing.py`). Total fps can therefore exceed 60 while typing.
All resource events and terminal bytes are still consumed in order: drawing is coalesced, not protocol data.
Merged panel values and flattened rows are reused while content and page/filter/expansion remain unchanged;
entry/live/snapshot updates invalidate caches. Selection/scroll, current geometry, theme and icons stay fresh.
The default sidebar separately batches derived publications at most twice/second in the extension, not core,
and publishes one bounded tree page rather than every off-screen resource. Page choice is shared extension
state (not history); filtering applies to that page, while its popup resource chooser lists the full inventory.
See `research/tui-scale.md` for the opt-in private probe, measured floor and non-enforced placeholder budgets.

## Themes

The active theme is the entry `doc/settings/theme` = `{name, palette: {token: colour}}`. Clients read it live and
draw their own chrome with it; terminal content keeps the colours its program set. Every client has a built-in
default palette, so it looks right with no theme and no extensions. A token the theme leaves out, or whose colour
the client can't read, keeps its default; unknown tokens are ignored (a theme may carry tokens for other clients).
An empty palette means the client's own default. In safe mode clients ignore the theme (recovery, D15).

Colours: a name (the 16 ANSI names such as `cyan`, `darkgray`, `lightblue`), `#RRGGBB`, a 256-colour index
(number or numeric string), or `default` for the terminal's own colour.

| Token | Used for | TUI default |
|---|---|---|
| `text` | ordinary text; `plain` and `bold` | `default` |
| `muted` | secondary text: inactive tabs and pages, labels, `text` rows, status message; `muted` style | `gray` |
| `dim` | details, descriptions, disabled rows, hints; `dim` style | `darkgray` |
| `accent` | focus and selection: open page, checked chip, scrollbar thumb, vqro badge; `accent` style | `cyan` |
| `ok`, `warn`, `error` | the matching styles, badges and toasts | `green`, `yellow`, `red` |
| `prompt` | keyboard modes: prompt line, open vqro badge, filter | `magenta` |
| `border` | unfocused borders, rules, separators, scrollbar track | `darkgray` |
| `border_focus` | the focused pane, popups and menus | `cyan` |
| `selection`, `selection_text` | the selected row; unset `selection` means reverse video | unset |
| `badge`, `badge_text` | neutral badge and unchecked chip fill; text on any filled background | `darkgray`, `black` |
| `surface` | fill of plain chips and inactive tab chips | `#282830` |
| `card` | background of card blocks (`message` rows with `look: "card"`): a little lighter than the pane, below `surface`; `default` means the terminal's own background. A theme without a readable `card` uses its `surface`; with neither, a card derived from its `background` (5% toward white on a dark background, toward black on a light one; light means `2126*r + 7152*g + 722*b >= 1275000` on 0–255 channels, with resulting channels rounded half up); else the client's default | `#202026` |
| `background` | informational: the theme's base background (`#RRGGBB`). Clients don't paint it (the terminal's background stays); they derive `card` from it when a theme has neither `card` nor `surface` | unset |
| `tab_active`, `tab_active_text` | the active tab (bold) | `blue`, `white` |
| `tab_bar` | background of the whole tab bar row and the gaps between tab chips | `235` |
| `heading` … `changed` | the meaning roles below | below |

### Meaning roles

One meaning each, so colour says what a thing is (the human's choice, colour batch 3). Each is a palette token and a
style name (text and badges). A theme that leaves a role out, or gives a colour the client can't read, uses its own
fallback role when it sets that one readably, so a theme written before the roles stays one coherent palette;
otherwise the client's built-in role (conformance: `tests/fixtures/client/roles.json`).

| Role | Meaning | Used for | Fallback | TUI default |
|---|---|---|---|---|
| `heading` | structure | section headers, markdown headings, popup and detail titles, message frames | `accent` | `cyan` |
| `control` | you can act on it | buttons, selects, plain chips, ▸/▾ expanders, folds, row actions, "Latest", status and tab-bar buttons | `accent` | `lightblue` |
| `link` | it opens something | paths, URLs, [open]; always underlined | `accent` | `lightblue` |
| `info` | in progress, neutral state | a working agent, a running tool, toasts, live status segments | `accent` | `lightcyan` |
| `you` | written by you | your messages' labels and edges | `accent` | `lightyellow` |
| `agent` | the agent of this pane | its messages' labels; agent rows | `muted` | `lightmagenta` |
| `other_agent` | another agent | other agents' messages and rows | `accent` | `lightgreen` |
| `changed` | uncommitted work | git ±N | `warn` | `yellow` |

`ok` (done, succeeded), `warn` (blocked, needs you) and `error` (failed) keep their meaning; `accent` is for focus
and selection only. A colour never carries meaning alone: keep the symbol or word (✓ ✗ ● ▸, "working").

### Tab bar

A layout `tabs` node draws as a one-row tab bar. Its look is the shared setting `doc/settings/tabs`
`{numbers?: "subscript"|"superscript"|"plain"|"none", position?: "after"|"before", chips?: bool, program_titles?: bool,
marks?: bool}`,
written by the tabs extension (`tabs.settings`) and read by every client (renderer-independent model:
`ui_model::tabbar`; conformance: `tests/fixtures/client/tabbar.json`, `tabtitle.json`, `tabmark.json`).
- **Name** (`program_titles`, default on): a tab that still has its automatic name, the command of the one terminal
  it shows (`zsh`), shows that program's own title (`resource.title`, from
  OSC 0/2) instead, cut to 24 characters with `…`. Renamed tabs, named resources and tabs showing several panes keep
  their names. Clients derive it on every draw and never write it back (it changes too often for transactions).
- **Ended tabs:** the tabs extension sets a tab's `state` to `ended` when all its programs ended, or `gone` when
  one was removed (and drops it when they are live again). Clients draw such a tab dim (inactive chip: `dim`
  text; active chip: its fill with the terminal's dim attribute; the text client appends `(ended)` or `(gone)`), the title
  unchanged; unknown `state` values give no hint (`ui_model::tabbar::tab_state`, `tabstate.json`). Titles saved
  with the former ` [gone]`/` [ended]` suffix are stripped when the extension reconciles. Close ended tabs
  (`tabs.close_ended`) closes them as before.
- **Marks** (`marks`, default off): an inactive tab shows one mark after its name: `blocked` (⚠, `warn`) while any
  agent there waits for you (its `status.state` now); `error` (✗, `error`) or `done` (✓, `ok`) when one reached
  that state since the tab was last shown; `activity` (•, `accent`) when a program title changed since (against
  `seen_of`, remembered when the tab is shown). The most urgent wins. Finishes are latched from resource events
  and from adopted snapshots against the cached record (`reached`: a status turning into `done`/`error`; a
  resource seen for the first time latches nothing) and kept until the tab is shown, because a backend may report
  them only for a moment (herdr-core clears the status when the reporting command returns to the shell). All of
  it is client-local and never written. Icon names `blocked`, `error`, `done`, `activity` let an icon set restyle
  them. Output and bells of hidden terminals are not visible to clients (their streams are closed); a backend
  activity fact would add them. Conformance: `tabmark.json`, `tabreached.json`.
- **Label** for tab *i* (1-based) titled *t*, padding included. After the name (default): ` t₁ `, ` t¹ `, ` t 1 `.
  Before it: ` ₁ t `, ` ¹t `, ` 1 t `, or the flat ` 1:t ` with `chips: false` and plain numbers. `none`: ` t `.
  Numbers past 9 use more digits (`₁₀`).
- **Overflow:** keep the active tab visible, clipping its label only when necessary; counted `+N` chips on hidden sides open a tab choice through the existing menu mechanism when space permits, and only drawn chips receive hit regions (contributed buttons remain fit-only; conformance: `tabstrip.json`).
- **Chips** (default on): one `tab_bar` cell between labels; the active label on `tab_active`/`tab_active_text` in
  bold, others on `surface` with `muted` text. Off: labels touch, inactive ones in `muted` on the bar.
- **Fallbacks:** missing setting means subscript numbers after the name, in chips; an unknown `numbers` value reads
  as `plain`, an unknown `position` as `after`; a non-boolean `chips` keeps the default; a client that cannot draw sub/superscript digits may show plain ones.
- `menu/*` items with `where: "tabbar"` follow the labels after one gap. The bundled extensions keep only `+` (new tab)
  there: `+` (new tab) and the compact new-agent `+◆` (`icon_after`); their other actions live in the tab menu
  (`where: "tab"`), prefix keys and the command list.
- Dragging a tab chip onto another of the same bar runs the `mouse.drag` tab gesture (bundled: `tabs.move`, from the
  gestures extension); see `binding/<id>`.

### Links

Clients find plain URLs and file paths in the text of terminal panes (renderer-independent model `ui_model::links`;
conformance `tests/fixtures/client/links.json`), reading a row joined with the rows the terminal wrapped into it.
- **URL:** `http://`, `https://`, `file://`, `ftp://`, up to whitespace, a quote, `<`, `>`, `|` or a backtick;
  trailing `.,;:!?` and closing brackets without an opener in the link are left out.
- **Path:** a token with a `/` (`src/main.rs`, `/etc/hosts`, `~/x`, `./run.sh`), or a bare `name.ext` followed by
  a line (`main.rs:12`); a trailing `:line` or `:line:column` becomes `line`/`column`. Never checked against a file
  system (a client may run elsewhere).
- Ctrl-click runs the `mouse.link` pane gesture; a right-click menu gets the link in its context. Opening is an
  extension's choice: the bundled `links` extension sends URLs (and folders) to the platform opener (`xdg-open`,
  macOS `open`, Windows `os.startfile`/ShellExecute), with no shell added by this extension, and opens files in
  `$VISUAL`/`$EDITOR` (else `vi`) at `+line` in a split beside the pane
  (`panes.split {argv, cwd}`). `links.open {link?, with?: "system"}` accepts a link argument or the context's link;
  `with: "system"` sends an existing file or folder to the platform opener instead of an editor split. Absolute
  paths need no pane context for system opening. Relative paths keep the same resolution: the terminal's
  `resource.cwd`, else the layout's folder, else the extension host's home. Paths are checked on the extension host;
  missing paths return `not_found`. Omit `with` for the default behaviour; unknown values return `invalid`, never
  fall back. `doc/settings/links` `{opener?, editor?}` (argv lists) overrides the programs; a configured opener
  receives the target as one appended argument, with no shell added by this extension. A configured opener or OS
  file association may itself use a shell. Windows' default passes the literal target to `os.startfile` (no shell
  added by this extension), returns `{opened: target, with: "startfile"}`, and has no child exit to reap;
  synchronous `OSError` reports `unavailable` and names `doc/settings/links.opener`. Nothing opens without the user's
  click or menu choice (including a row action); agent tool output never opens anything by itself.

The bundled `themes` extension publishes its themes as live data `themes` and applies one with
`themes.apply {name}`; settings shows them on its Theme page.

## Icons

Extensions ask for icons by name; the active icon set says how each name looks (D20). An icon (row `icon`, chip
`icon`, menu item `icon`, a status segment's live `icon`) is one of:

- a string: one or two characters, drawn as is;
- `{name?, nerd?, text?}`: `name` is an icon name, or a list of names tried most specific first (an agent that
  is working: `["working", "agent"]`); `nerd` and `text` are the extension's own glyphs.

The active set is the entry `doc/settings/icons` = `{name, width?, glyphs: {name: glyph}}`. Clients resolve an
icon to: the set's glyph for the first name it has; else the icon's own glyph, `nerd` or `text` by the client's
`icons` setting (`doc/settings/tui.icons`: `auto`, `nerd`, `text`; fonts can't be detected, so `auto` trusts
terminals that bundle Nerd Font symbols, Ghostty and WezTerm, or `VQRO_NERD_FONT=1`; `nerd` falls back to `text`);
else nothing. With no set, or an empty `glyphs`, every icon looks as the extension drew it. Unknown names, and
glyphs a client can't use (empty, control characters, wider than two cells), fall back the same way, so sets and
extensions can evolve independently. In safe mode clients ignore the set (recovery, D15).

Width is in terminal cells by Unicode width (UAX #11, as `unicode-width` measures it): most Unicode and Nerd Font
glyphs take 1, emoji 2. A set's glyphs share one icon column of `width` cells (1 or 2; default 1), widened to its
widest glyph; clients pad narrower glyphs to it and put one space after, so text after icons lines up across a list.
An own glyph wider than the column widens only its own row. Inline places (status bar, tab bar, chips) need no
column: the glyph, a space, the label. Panels whose rows rely on named icons, or icons on chips, list
`icon_names` in `requires`.

| Name | Marks |
|---|---|
| `repo`, `folder` | a workspace that is a git repository, or a plain folder |
| `worktree` | a git worktree of a workspace |
| `terminal`, `agent` | a terminal; one whose program reports agent status (OSC 7501) |
| `working`, `blocked`, `done`, `error` | an agent's reported state (tried before `agent`); `blocked` also counts waiting agents |
| `add`, `filter`, `refresh` | actions: add (a tab, a workspace), filter a list, refresh derived state |
| `settings`, `sidebar` | the buttons that open them |

The names are an open set: an extension may use others, and a set may leave any out. The bundled `icons`
extension publishes its sets as live data `icons` (`{data: [{name, title, description, credit, width, glyphs}],
preview, names}`) and applies one with `icons.apply {name}`; settings shows them, with the `icons` setting, on its
Icons page.

## Default extensions

Bundled agent restart is extension policy, not a core lifetime guarantee: `agents.restart` and
`agents.restart_all` open owner confirmations; `agents.restart.confirm/confirm_idle/cancel/report/finish/move_inbox` manage
that frozen selection through public resource/command/view primitives. Pi owns native guarded stop, exact-session
resume and original-view CAS binding via `pi.restart.prepare/authorize/inspect/cancel`, `pi.restart`, and
`pi.restart.finish`. Busy/queued/unknown agents wait; no turn is interrupted automatically and no input is
replayed. A source reservation is exclusive across jobs; only that attempt may release its admission.
A missing native guard is capability-qualified, never inferred from runtime age: the explicitly confirmed external
path must drain local input, then use a synchronous native `get_state` command response on the ordered bridge
channel. Cached publications are not this barrier. Without that capability or current idle/empty-queue evidence,
it refuses before stop; another route can still race the final read/stop gap. The report names the path and
preserves typed rejected/no-effect evidence separately from an uncertain stop. A capability-qualified older bridge
can instead arm `pi.restart.arm` for ONE later live bridge publication with `settled.seq == previous + 1`,
idle/not starting and empty queue/requests, with no owned in-flight send. It means **the agent's bridge reported
its turn finished with nothing queued**. The bridge is a coalesced level: this is not native-edge-bound queue
or quiescence evidence. Snapshots never qualify; snapshot replacement/gaps/reconnect/identity changes disarm. `pi.restart.confirm_idle` is an independent per-agent live-owner
confirmation, recorded as human principal/time/resource authority in the protected attempt, never native proof.
Bulk cannot supply that confirmation. No quiet timer, synthetic model input or caller-supplied event proof is used.
`agents.restart.admission {action:"enter",resource,lease_ms?}` returns an opaque actual-caller-bound lease;
`{action:"leave",resource,lease}` releases only that caller's lease. Lifetime is bounded by the holder deadline
and 30 seconds. Active leases plus retained unreported records share at most 256 total/32 per actual holder;
at capacity, new admission refuses plainly rather than dropping uncertainty. The agents extension publishes generic
`data/agents.restart.admission` live revisions (`instance`, monotonic `revision`) on release/cancel, lease capacity
release/expiry and target-cache update. Consumers subscribe through existing `view.content` names filtering;
these revisions only wake a fresh admission check, never prove drain, idle or grant. Coordination keeps positively
unstarted durable input pending and fences its same target/sender/mode lane until reoffer; no timer/polling retry.
Coordination, agents CLI and composer join this one counter,
then invoke native effects under their own original connection/actor. Expiry/disconnect releases the counter
but DISARMS the restart, retaining per-sender unreported uncertainty that blocks later arming until its holder
reports or a new matching consecutive live idle/empty bridge settlement resolves it. Snapshot observations may
only raise that future baseline, never resolve uncertainty. A late leave checks absolute expiry even if cleanup
has not run; it cannot validate the old drain. Each producer uses an absolute local SDK dispatch budget, checked
again before its physical write, not only a relative deadline computed earlier. Raw recovery **sends made directly through
resource.invoke are not held**. A reply overlapping the publication reopens sends while the watch awaits a new
publication; no quiet timer supplies evidence. SDK `on_snapshot(fn)` invalidates local observations before cache
or cursor replacement; callbacks receive replacement resource facts for future baselines ONLY, must be local-only,
no I/O, and failure aborts replacement. Arming takes cache → admission locks and refuses a pending replacement,
including reentrant snapshot callbacks. A human close holding the cut suppresses ordinary overlap reopening;
closed replies require the exact block owner and blocked state at return as well as physical stop dispatch.
The human-close marker is scoped: an unstarted timeout/failure disarms/reopens and clears it on every exit;
a successful consumed cut or already-issued uncertain stop remains fenced.
For legacy routes, only managed Pi may call `agents.restart.admission {action:"stop",resource,reservation}`.
No arbitrary native payload is accepted. Current exact identity/generation, closed admission, and revocable
human/publication watch are validated together at the physical write under a local lock. Generic SDK
`Vqro.guarded_call(method,params,guard)` holds that local-only context through the one `sendall`, never through
response waiting or a retry. The native stop actor is **extension:agents**, not forged Pi; core forwards the live
effective principal and original initiator. Pi retains the protected journal, positive exit, spawn and binding.
Consumed authority still revokes before write; after a begun write, unknown effects remain fenced and duplicate
stop dispatch is refused. These legacy observations are not an atomic native quiescence guarantee.
Physical endpoint/host/epoch change; protected notice continuity reserves exact incoming/outgoing source
relations before stop and appends scoped, fresh-spawn-attested lineage. Original launch receipts remain immutable.
Both legacy routes use those same owner/reservation/witness/readback boundaries without upgrading their weaker
idle evidence. A disarmed or aborted legacy restart carries nothing; native stop actor remains agents while Pi
writes only protected metadata/witnesses. Only never-attempted fixed typed notices follow the attested successor
in the existing inbox with original content/attribution/expiry; current Off/pause and explicit rearm still win.
It grants no general messaging, transfer or initiator authority. Recovery reads the protected Pi journal and
already recorded immediate spawn witness, never replaying effects or fabricating late witnesses. Native restart,
notice continuity, ordinary inbox and pane outcomes are separate. Existing `coord.handover` moves only exact
ordinary pending intent under a still-live owner's authority; later completion offers an explicit owner inbox-move
action, never retained callback authority. See
`extensions/agents.md` and `extensions/pi.md` for qualification and loss/recovery limits.

On first run the core declares the extensions listed in `<extensions dir>/defaults.json` (`VQRO_EXTENSIONS_DIR`,
default: the per-platform extensions directory, `~/.local/share/vqro/extensions` on Unix and
`%LOCALAPPDATA%\vqro\extensions` on Windows) and records `doc/vqro/defaults`, so removing one sticks. Bundled:
`tabs`, `panes`, `gestures`, `workspaces`, `sidebar`, `themes`, `icons`, `keys`, `settings`, `logs` (`extensions/`, helper
`vqro_ext.py`), and two backends as provider extensions (D21; human decision 2026-11-17):
- `herdr`: `vqro-herdr --name herdr`, `kind: "provider"`, `default: true`. Terminals in herdr-core, reached with
  `$VQRO_HERDR` (JSON argv, e.g. `["ssh","box","hc","connect"]`, or a single literal executable), else `hc connect`.
  `--hc PATH` with repeated `--hc-arg ARG` passes literal prefix arguments before `connect`; PATH lookup uses
  platform-native path splitting. A legacy whitespace command string must be converted to JSON argv.
- `tmux`: `vqro-tmux --name tmux`, `kind: "provider"`, `enabled: false`. Terminals in a private tmux server owned by
  vqro, never the user's tmux sessions.

`vqro serve` runs no backend in process; `--fake` adds the in-process fake for tests. A bare `vqro-*` program in a
default stays bare in stored state and resolves on each start: executable sibling of the running `vqro`, then
platform-native `PATH` search (including `.exe` on Windows). Likewise a literal `python3` program (in extension and
client `argv`) means "a Python 3 interpreter", resolved on each start: `VQRO_PYTHON` (one program path) on every
platform; on Unix the override must pass the version check below, otherwise the first executable `python3`
reporting Python 3.11+ walking `PATH`, then `/opt/homebrew/bin` and `/usr/local/bin` (only directories not
already on PATH). Each candidate runs an isolated `-I -S -c` version probe with a two-second timeout, within a shared
five-second search/probe budget (filesystem, spawn/reap and scheduler delays are not hard wall-clock bounds).
Results (including failures) are cached per absolute candidate path for the core process lifetime. Relative PATH
entries/override paths are anchored to the selecting process's cwd; a bare override searches PATH only. The same
absolute path is probed and launched, without resolving away virtualenv symlinks. Core discovery runs on a blocking
worker, never under the core mutex; Python extensions remain `starting` meanwhile. Before spawning, reconciliation
re-reads the current declarations and generations instead of carrying launch arguments across discovery. The core
caches the final discovery result until restart. A bad explicit
override fails without silently falling back. No candidate reports what was found and how to install Python
3.11+ or set `VQRO_PYTHON`. On Windows, which has no python.org `python3`, the first found walking `PATH` of
`py -3`, `python`, `python3`, skipping `WindowsApps` directories entirely (their executables may be Store stubs).
No candidate means an actionable discovery failure for extensions and UI clients, not a retry through bare `python3`.
Windows selection remains native PATH discovery without executable/version probes. An unavailable program reports
`failed` and an actionable diagnostic; hello/snapshot `backend_notice` and the built-in status bar expose unavailable backends.
`entries`, `provider` (and compatibility `adapter`), `extension`, and `safe_mode` event data also carry the current
`backend_notice` (string or null). Null clears a previous notice; absent fields from older cores leave it unchanged.
Before the configured default provider registers, a successfully started extension has a three-second notice
window: `connecting to <extension name>…`. This is not readiness; routing still rejects unavailable operations.
Registration by the current supervised generation clears or replaces that notice, including a registration
that is not ready or disconnects. Retained registrations from a previous generation do not suppress a fresh window.
Expiry or an observed startup/exit failure reports the ordinary unavailable notice immediately (automatic crash
retries do not reopen the window). Explicit restart or a changed declaration can start a new window. The notice
predicate and expiry timer share one absolute deadline captured at spawn, not at the supervisor task's first poll.
The core emits an `extension` event on expiry, so clients need not poll; scheduler delays can still delay delivery.
The status bar prioritizes this recovery warning over contributed status buttons, including when an alternative
backend is connected but the configured default is unavailable.
Only unchanged installed defaults with an old absolute program path are normalized; custom/edited entries stay intact. `defaults.json` is versioned (`version`; entries may carry
`since`). Each entry is offered once per state dir: all on first run; later, only entries newer than the recorded
version and not already recorded by name in `doc/vqro/defaults.installed`. This is how existing installs gain new defaults
(here herdr, tmux, the split Pi launcher, and `coord`, which moved to `since: 7` after workspaces had applied v5 without it).
An entry that exists is left as it is, and a removed default stays removed, even when its `since` later moves. Client options live in `doc/settings/tui`, the theme in `doc/settings/theme`, the icon set in
`doc/settings/icons`, the tab bar look in `doc/settings/tabs`.

The bundled workspaces extension also exposes `doc/settings/workspaces.open_shell_when_empty`
(default true), **Open a shell in an empty Scratch**, through `settings.page.workspaces`.
On activation and backend availability it starts one shell in empty `main` (Scratch), including headless
core starts. It leaves a nonempty Scratch or a valid selected workspace alone. Only the unchanged built-in
recovery placeholder counts as an empty tab; arbitrary user panels are retained. Only automatic startup
uses the extension-owned CAS claim `doc/workspaces/first-shell`, removed atomically with placing its terminal.
A definitely rejected automatic spawn releases the claim; an uncertain or observed-but-unplaced spawn
keeps it across restart and warns instead of replaying. The notice directs the user to prefix n for a new
shell. Explicit `tabs.open` (prefix n) and `workspaces.main` never take or wait on this automatic claim.
When Scratch has a tab the bootstrap clears any moot spawn claim with CAS. Automatic placement is fenced
by the version of the empty layout read before spawn. On conflict, a now-nonempty Scratch wins: the extension
stops its own never-shown shell and releases the claim, never adding an extra tab to the user's layout.
A stop intent is recorded before kill; an uncertain stop retains the claim and a visible notice across restart,
even with nonempty Scratch, and is never replayed. Prefix n is never suppressed by this automatic policy.
No backend means no shell, with a visible notice; recovery remains usable without this policy.

Settings' **Backends** page offers a mouse-pickable **Default backend** selector over declarations
whose `kind` is `provider`, including disabled declarations (marked as disabled). A pick changes only
`default` flags in one version-checked, undoable workspace transaction; it does not enable a provider.
All known provider declarations are CAS-fenced together, so enabled providers follow the usual declaration
restart mechanism. Selecting **None** clears the explicit preference, not the core's normal first-backend
fallback. Re-selecting an already-canonical choice is a no-op. The command is `settings.default_backend`
with `{value: "<extension id>"}` or `{value: ""}` for None.

Extensions may add a page to Settings by publishing live content `settings.page.<name>` = `{title, items}` (ordinary
rows whose commands are their own, over their own state); Settings lists such pages after Interface and drops a
page when its publisher stops. The sidebar uses it for the same options as its Show popup (one tree, any level
hidden; worktree limits), stored in `doc/settings/sidebar`.

## Extensions

### Public names over stable declarations (`extension-names@1`)

The core advertises `ability/vqro.extension-names@1`. A client explicitly selects canonical public names with
`hello.features:["extension-names@1"]`; hello reports `extension_names:"canonical"|"legacy"`. Omission is legacy.
Projection is fixed by the first hello or non-hello work (omitted hello selects legacy). A pre-hello subscription
therefore rejects a later canonical opt-in; changing projection requires a new connection. This is identifier
routing, not authority or display-label policy. Rust `client::extension_names_hello` and Python
`extension_names_hello` opt in explicitly. Python `Extension(public_names=True)` exposes `public_name` separately
from `name`, which remains its authenticated backing identity. Unaware SDKs keep legacy facts.

One ordinary versioned entry, `doc/vqro/extension-names`, holds
`{version:1,entries:[{id:"public-name",backing:"stable-name",aliases:["old-name"]}]}`. There is exactly one
canonical ID per backing declaration; canonical, backing and alias spellings are reserved to that backing.
The backing spelling is an implicit alias. No alias chains/cycles, case folding, owner transfer or forwarding.
Rows are bounded to 256, aliases to 16 per row, names to 128 ASCII bytes (`A-Z a-z 0-9 . _ -`), encoded document
size to 64 KiB. Canonical IDs are lowercase kebab-case beginning with a letter, without consecutive/trailing
hyphens. Duplicate aliases, collisions with another declaration/backing, unknown schema fields/versions and
conflicting duplicate extension operations reject atomically. These mapping restrictions do not retroactively
invalidate unrelated legacy declarations.

Adding/changing a mapping requires its backing declaration in the resulting transaction, including installation
at that explicit stable key in the same transaction. An unchanged mapping survives deliberate declaration removal
as a non-running tombstone. It reserves names, but lookups return absent/not installed; neither reads nor defaults
recreate the declaration. Invalid already-persisted metadata falls back to backing names for recovery with an
`extension_names_error` diagnostic; new invalid writes reject all-or-nothing.

Both projections accept either spelling for `workspace.get`, extension-key writes, built-in enable/disable/restart
and safe-mode allow. They address the same entry, exact version and lifetime. Restart checks declaration presence
under its action lock, even if a removed runtime is still retiring; a declared but not-yet-reconciled runtime reports
`unavailable`, never a fabricated restart or an installation. Keys normalize against the committed
index at ordered queue head, before authority checks. Multiple operations addressing one backing reject, even if
identical; a just-added public spelling becomes available after adoption (same-transaction installation uses the
stable key). `preconditions:[{key,expect}]` supplies at most 1024 read-only version fences, with 0 meaning absent;
these normalize identically and check at queue head, without changes/history/version increments or restarts.
Conflicting duplicate fences reject. They allow migration to fence declarations without no-op sets.

Lifecycle and dependency diagnostic replies project under the same lock/index cut as their action or observed
facts. Copied capabilities/status/user/provider names are never re-projected by an outer reply handler with a later
index. Legacy snapshots/lists/events retain backing extension names. Canonical projections substitute one public
`extension/*` key and one extension fact row, with matching manifest `name`/`title`; compatibility facts expose
`public_name`, `backing` and `aliases`. Apply/revert/history change keys, lifecycle target names, safe-mode extension
sets, dependency providers/users/suggestions receive the same projection. Snapshot projection uses the captured
entries/index/sequence cut; each event retains its emission-time index, including backlog. On an index transition,
canonical subscriptions receive `missed` with reason `extension_names_changed`, even when entries are filtered;
backlog crossing a transition also requires resnapshot. Legacy subscribers retain ordinary events. Normal cursor,
epoch, lag and snapshot fencing apply. Retained index fences are charged inside the byte-bounded log. Broadcast
holds only weak fence references; if the charged fence was evicted, canonical delivery reports `missed` with
reason `extension_name_fence_evicted` rather than retaining an uncharged generation or reinterpreting its event.
Retired runtime events whose backing spelling now names another declaration also require canonical resnapshot.

Only recognized extension-reference fields project. Opaque document/command/keymap/menu payloads, argv/source
paths, capabilities, operational keys/owners/claims, actors, principals, receipt bytes and on-disk immutable audit
records are never rewritten. Public names are not accepted as supervision identity: `VQRO_EXTENSION`, tokens,
`Owner.name`, generations and `ext:<backing>` custody remain stable. Command aliases are direct registrations of
the same handler by extension policy, not core prefix substitution. Old registrations/keymaps remain valid.

Manifest lookup/cache stays backing-keyed. A manifest name is accepted only if it resolves to the same backing;
its source bytes remain unchanged and its name/title/dependency suggestions project per client. Index-only changes
refresh metadata without changing declaration versions or restarting healthy consumers. Fact rows follow committed
declarations even before supervisor reconciliation; removal clears session allowances, and cached manifests alone
never count as installed dependency providers. A real declaration path
change retains ordinary single replacement/generation invalidation; native backend work is never replayed.

Migration is explicit external policy: preview a versioned snapshot/defaults ledger, validate recognized artifacts
and conflicts, bind approval to the exact preview operations/preconditions and snapshot epoch, then apply the
complete index/bookkeeping/approved declaration changes as **one** CAS-fenced
transaction. Ordinary revert is the undo unit. Application values and entry presence restore exactly; unchanged
declarations keep their versions and operational files/claims stay byte-identical. Modified entries get normal
fresh undo versions, append-only history and sequence; undo never restores old versions or old workspace-file bytes.
Intervening edits conflict normally. File installation/rollback and canonical command registrations are separate
policy/artifacts, not effects hidden in this transaction. Downgrade to an unaware core requires undo first.

| Method | Result |
|---|---|
| `extension.list` | `extensions`: per declaration, runtime facts and static manifest metadata (below); no process ids |

Declared by `extension/<name>` entries `{argv, enabled?, cwd?, kind?, default?, description?, manifest?}`. `kind: "provider"`
marks a backend or runtime provider (the safe-mode chooser groups by it). `default: true` makes the backend that
registers under that name the provider for spawns that name none. Without one, the first backend to register is
used; a runtime bridge never is. A declared default that has not registered rejects unnamed spawns as unavailable;
registration order must never route them to a different backend. Other `argv[0]` values are resolved by the platform's process
launcher (`PATH` on Unix; `CreateProcess` search on Windows, where a `.py` file is not directly executable and
`python3` is often absent). The bundled `defaults.json` names `python3`; the core resolves that literal program through
the interpreter selection described above for supervised extensions and UI clients. Terminal-host argv launched by
`pi.py` and `tier1.py` still require a host-side `python3` or explicit launcher configuration (`../windows.md`). Started with `VQRO_SOCKET`,
`VQRO_EXTENSION`, `VQRO_EXTENSION_TOKEN`, and `VQRO_EXTENSION_LIFETIME=stdin`. Stdout/stderr are drained through
bounded pipes into `<state>/ext-<name>.log`, with one `.log.1` backup, each at most 1 MiB. Rotation works during a
single long-lived generation and across overlapping replacement cleanup; there are no child-held log file descriptors.
All log filesystem work runs off the core mutex on blocking workers, with one bounded chunk per pump and no
unbounded output queue. A log failure discards diagnostics but continues draining the child; logs are not durable
evidence. Shutdown drains briefly, then abandons pipes a descendant keeps open. Removed extension names' files are
retained for manual diagnosis; the per-name bound is not a global disk quota.
Crash budget: 3 exits in 5 minutes, then `failed` until the entry changes or `vqro.extension.restart`.
On Windows, supervised extensions and the herdr stdio connector start without allocating a console
(`CREATE_NO_WINDOW`); redirected stdio alone does not suppress a console under a detached core.
This does not affect interactive UI clients or backend-owned terminals. Extension authors launching
local background helpers can use `vqro_process.background_kwargs()` with `subprocess`/asyncio: the
no-console creation flag is per launch, not inherited by grandchildren. Intentional external UI
launches keep their own behavior.

### Static manifests and observed facts

A manifest is a UTF-8 JSON object with required string `name` matching the declaration name. Every other field
is optional; unknown fields are retained for forward-compatible consumers and ignored by this UI. It is the same
metadata object a future registry can list; it does not install packages, execute code or resolve dependencies.
Bundled files are `<extensions dir>/manifests/<name>.json`. A declaration may override the path with
`manifest: "path/to/manifest.json"` (relative to the core's extensions directory, or an explicit core-host path).
Reading metadata never starts the extension, so disabled, failed and safe-mode declarations remain discoverable.

Fields:
- `title`, `summary` (one line), `description` (short plain-language paragraph: purpose and what turning it off loses),
  `version`, `kind` (open names such as `provider`, `runtime`, `interface`, `management`), `author`, `license`, `homepage`.
- `requires: {protocol?: integer, client_features?: [string]}`: informational compatibility requirements, not an
  authorization grant or an automatic dependency resolver. `client_features` are UI needs (`ui/vqro.<feature>`).
- `provides: [capability]`, `needs: [capability | {cap, suggest?, why?}]`, `works_with: [capability | {cap, suggest?,
  without?}]` (D29): what the extension offers, what its main purpose requires, and what it merely works better with.
  A capability is `kind/name[@major]` (major defaults to 1): `command/<command>`, `view/<view>` (a trailing `*` names a
  family, `view/agent-*`; a family in `needs`/`works_with`, such as `data/settings.page.*`, is met by any provider of
  a member, `data/settings.page.sidebar`, in the needed major; a provider of several members counts once, and the
  core's own commands and built-ins below count as members), `data/<live data name>`, `doc/<workspace key>`, `ability/<name>` (`vqro.terminals`,
  `vqro.agents`, `vqro.resource.forget`; third parties use their own namespace) and `ui/<client feature>`. `suggest`
  names a provider to offer for enabling or installing; any provider of the capability satisfies the need. The core
  provides `command/vqro.*` and the spec-defined shared settings `doc/settings/tui`, `doc/settings/theme` and
  `doc/settings/icons` (their readers always have a fallback); `doc/settings/tabs` is provided by the tabs extension. Declarations are static: actual commands and live data
  stay authoritative. `scripts/check_manifest_deps.py` checks the bundled ones against their source.
- `contributes: {commands?: [string], keys?: [string], menu_items?: [string], panels?: [string], settings?: [string]}`:
  human-readable summaries, not registrations. Actual commands/capabilities remain authoritative.
- `settings_command?: string`: its own settings command, enabled in the catalogue only while running and available.

Files must be regular files and at most **32 KiB**; cached manifest records (including source/diagnostics) have a
**1 MiB** aggregate budget. Malformed, mismatched, unreadable or oversized metadata reports `manifest_error`, never
blocks normal extension execution. No program is run to discover a version. File stamps are checked during
reconciliation and `extension.list`; unchanged parsed values are reused. Snapshots contain the last observed cache
without filesystem I/O. This is not a file watcher or a registry/install mechanism.

**Dependency facts (D29).** `extension.list` and snapshot `extensions` also carry `dependencies` (null without a
manifest): `{status: "ok"|"degraded"|"missing", needs: [row], works_with: [row], used_by: [{name, cap, hard,
display_status}]}`. A row is the declared entry plus `status`: `satisfied` (a provider is running, or the core provides
it), `off` (providers are declared but none runs; `providers: [{name, display_status}]`), `missing` (no declared
provider; show `suggest`), `version` (only another major is provided) or `invalid`. `ui/*` rows resolve against
connected rendering clients' `hello.features` instead: `satisfied`, `lacking` (`lacking_in: [client]`) or `unknown`
(`unknown_in`: clients that declared no features); they never affect `status`. `status` is `missing` when a non-UI
need is unmet, `degraded` when only `works_with` rows are. Events do not carry these facts: refresh with
`extension.list`. Resolution only reports. `vqro.extension.enable|disable` never cascade; their replies add
`needs_unmet: [row]` (enable) or `breaks: [{name, cap}]` (disable: enabled users whose need no running provider meets
any more) so the caller can tell the user. Safe mode, the recovery chooser and built-in commands ignore dependencies.

`extension.list` and snapshot `extensions` export `manifest` (object or null), `manifest_source` (display-only
core-host path or null), `manifest_error`, `enabled`, raw `status`, `display_status` (`running`, `off`, `failed`,
`starting`, `stopped-by-safe-mode`, `provider-not-connected`), `safe_mode`, `allowed_in_safe_mode`, `running`, `generation`, `spec_version`, `crashes`, `crashes_total`, `crash_window_seconds`, `last_exit`, `last_exits`, and `failure`. Unknown
statuses should display as text. `provider-not-connected` means a declared/observed provider extension's process
is running but no provider authenticated to that extension is connected and fully synced; raw `status` remains
`running`. A provider may register under a different name. Settings displays process and readiness separately,
and an available settings command remains usable to repair a disconnected provider. `generation` is an ephemeral supervisor counter (changes on launch/stop, resets
with a core), not an execution-lifetime guarantee. Process ids stay internal. Last-exit evidence survives disabling
or safe entry even when the display badge is off/stopped-by-safe-mode. Logs remain core-host files at
`<state dir>/ext-<name>.log`. The bundled `logs` extension reads these core-host files and presents a bounded
in-app tail (`logs.open`) through a generic panel fallback. Settings reports the path and offers **View log** while
that command is available; disabling the viewer does not stop core log collection.

`crashes` counts unexpected exits still in the current restart-budget window (300 seconds), excluding a budget
cleared by explicit restart/spec replacement. It is computed when facts are serialized, so a healthy run ages
old exits out even without another exit. `crashes_total` separately counts unexpected exits since this
declaration's runtime was created in this core: budget resets preserve it; removing the declaration or
restarting the core resets it. Intentional stops are not crashes. `last_exit` remains historical. A crash-budget
`failed` state stays latched until restart/change, even when recent crashes age out; there is no automatic
cool-down retry. `failure` is null or `{kind, reason, at_ms, crashes, window_seconds}`: the frozen cause/time and
recent count at failure (`kind`: `crash_budget`, `startup`, `shutdown`; unknown kinds remain displayable).
`last_exits` retains at most three `{at_ms, reason}` records independently of the budget window; timestamps are
epoch milliseconds. Explicit restart/spec replacement clears the current `failure` and recent budget, not the
historical exit list/total. Removing the declaration/core lifetime ends these ephemeral facts.

Settings shows local failure/exit times, frozen failure counts and recovery instructions beside the existing
Restart action. The native failed-status badge opens built-in recovery; its prefix menu contains explicit restart
rows even if Settings is broken/off. Disabled or safe-mode-disallowed entries are labelled as clearing failure
while remaining stopped; restarting never enables a declaration or bypasses safe-mode admission.

Settings uses these same public facts and generic panel features for every declaration, including itself; it has
no Pi-specific child row or always-on exception. If explicitly allowed to run in safe mode, its on/off controls
use `vqro.safe_mode.allow` session choices rather than editing normal enabled declarations (D21). Turning Settings
off stops that page, not built-in recovery.

**Lifetime channel (all platforms):** a managed extension's standard input is a pipe reserved for lifetime,
not application input or the JSON-RPC connection. Only the launching core holds its sending end open;
it sends no data. EOF means that core has ended, including a crash or forced termination where cleanup
code cannot run. The extension **must monitor this channel independently of RPC and command work and
exit promptly on EOF**, even if it has not connected to `VQRO_SOCKET` yet. It must not keep using a dead
core's socket or reconnect/replay automatically. Wrappers must preserve the channel through to the
extension. This contract requires no process ids, signals or platform-specific parent-death facilities.

`extensions/vqro_ext.py` starts the lifetime watcher on import when the marker is `stdin`; EOF exits the
whole Python process, including blocked command/startup threads. Its existing socket-EOF exit remains
an additional disconnect path. Without the marker (for example a manually launched helper/client), it
does not consume stdin. Other runtimes must implement the same EOF rule. Standard input must not be
repurposed, and ordinary helper subprocesses should not inherit the marker unless they also receive
and follow a suitable lifetime channel.

Explicit stop/replacement and crash-budget behavior are unchanged. Noncompliant programs that ignore
the lifetime channel can still outlive a crashed core; vqro does not promise to enforce this contract
through an external process supervisor. This channel governs **vqro's extensions only**, not backend-owned
terminals, agents, or their process-lifetime guarantees (D14/D15).
