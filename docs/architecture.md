# vqro: architecture

Status: **implemented working prototype, and fluid**, revised 2026-11-20. This replaces the 2026-11-16
in-process-adapter architecture. The living contracts are `spec/core-protocol.md` and the implemented wire section
9 of `spec/provider-v0.md`. Earlier sketches are historical, not alternative APIs.

vqro is one lean, standardized layer of workspace primitives over backends and agent runtimes (D14). Humans and
agents use the same public operations. Coordination is workspace behavior composed from those primitives, not a
second authority system. No contract is called stable before two implementations exercise it.

## Execution and ownership

```text
Clients (built-in Rust TUI; Python text; optional OpenTUI trial)
  render terminal streams and declarative panels; own local focus/selection/scroll
                    |
vqro core: transactions/history/undo, commands/bindings, resource identities,
  provider registry, bounded events/live content, capability routing and effect outcomes
          |                                      |
supervised extension processes           external providers over core protocol
  tabs, panes, settings, sidebar, ...       vqro-herdr, vqro-tmux, runtime bridges
                                                 |
                                backends own terminals/programs/persistence
                                runtime bridges use backend-owned execution
```

The core **does supervise its own extensions** (D15): process start/stop, lifetime channel, crash budget and
replacement on declaration changes. It does **not** host workspace terminals, agent processes or their lifetime
guarantees. A core/provider restart reconnects to facts; it never replays agent input or invents a backend's
capabilities. Explicit in-process adapters remain for tests/embedders, not the normal `vqro serve` architecture.

## What exists now

| Area | Implemented | Main code |
|---|---|---|
| Core transport | Owner-only opaque local endpoint, bidirectional JSON-RPC, bounded framing/queues/pending calls, protocol shutdown | `src/rpc.rs`, `src/server.rs`, `src/shutdown.rs` |
| Workspace | Validated durable candidate-first transactions, history/revert, D24 original-invoker attribution, serialized bounded commit admission | `src/store.rs`, `src/commit.rs`, `src/invocation.rs` |
| Providers | External backend/runtime registration, generation/source fencing, inventory chunks, capabilities, forwarded effects and credited streams | `src/provider.rs`, `src/provider_wire.rs`, `src/provider_client.rs` |
| Identity/facts | Indexed active identity map with durable monotonic id counter; batched inventory replacement; observed availability and explicit retirement | `src/provider.rs`, `src/core.rs`, `src/resource_admission.rs` |
| Backend implementations | `vqro-herdr` over hc framing; `vqro-tmux` over its separate native server; fake backend/provider fixtures | `src/bin/vqro-herdr.rs`, `src/bin/vqro-tmux.rs`, `src/adapter/`, `src/tmux/` |
| Structured agent integrations | Backend-owned Rust Pi RPC bridge and Codex app-server adapter; declared native capability subsets and shared item streams; draft contracts remain unqualified | `src/bin/vqro-bridge-pi/`, `src/bin/vqro-bridge-codex.rs`, `src/provider_client/`, `src/bridge_tokens.rs` |
| Terminal-agent integration | Claude Code hooks/native admission and Pi pull plugin; per-launch tier-1 wiring without changing the user's runtime configuration | `src/bin/vqro-claude-hook.rs`, `integrations/pi/`, `extensions/tier1.py`, `extensions/tier1_run.py` |
| Coordination policy | Default replaceable `coord` extension: inbox, grants, pause/resume, handover and retained evidence over generic protected operational state; draft contract remains unqualified | `extensions/coordination*.py`, `src/operational.rs` |
| Extensions | Supervised declarations, static manifests, versioned defaults, live replacement/crash diagnostics and empty-start safe-mode recovery | `src/ext.rs`, `src/manifest.rs`, `extensions/` |
| TUI | Terminal VT rendering, layouts/tabs/splits, generic panels/list-detail, menus/popups, mouse, themes/icons/keymaps, recovery prefix and reinstall re-exec | `src/tui/` |
| Workspace opinions | Tabs/panes/gestures/workspaces/sidebar, theme/icon/key catalogues, Settings, capability-driven agent controls, Pi launcher, tmux server controls | `extensions/*.py`, `extensions/manifests/` |

The native tmux server's lifetime is independent of its provider/core; explicit confirmed controls stop it. It is
not the human's default tmux server. Herdr-core likewise owns its terminals. Backends declare exactly what they
natively support; raw input, exit codes, history/repaint and capability parameters are not emulated.

## State and observation

- Workspace entries are authoritative vqro-owned configuration/layout. Changes go through transactions, with
  validation, persistence and undo. User-triggered extension writes carry actual writer plus proven original
  invoker (D24); autonomous extension updates remain outside default user undo.
- Resource facts are backend observations. Identity is `(provider, instance, ref, incarnation)`. A durable
  monotonic `next` prevents id reuse after retirement or restart; retired records themselves are discarded.
  Views/layouts retain their ids and are never silently rebound to a new execution lifetime.
- An inventory/sync chunk admits its facts, writes one identity candidate, then publishes. A failed write exposes
  no new id; a replacement/closure observation can still fence old routes. Rename-with-unconfirmed-durability is
  adopted and reported, not replayed. Credential expiry follows the same retirement batch.
- Live view content is derived, bounded and not in history. Per-view charges and the total are cached; a publish
  does not re-encode every other live view. Different live authors cannot replace/clear each other's publisher;
  replacement connections of the same verified extension retain their namespace.
- Events use `(epoch, seq)`, count/byte-bounded replay and explicit `missed` recovery. Idle subscribers terminate
  on peer close without needing another event. Clients resnapshot after gaps rather than synthesizing history.

The provider registry holds up to 1024 names under an aggregate registration-metadata budget. Disconnected runtime
records leave when no active identities, retained resources or pending facts need them. Source tokens still fence
late old connections; host-bound resume credentials are independent of a registry record. Backends/disconnected
runtime resources remain visible while their facts are still relevant. See the protocol for exact limits/events.

### Slow commit diagnostics

Completed admitted commits taking more than one second from submit offer a fixed-size diagnostic record
**after** receipt completion and release of request/byte permits. The 1 Hz per-committer limit counts records
accepted by the handoff, not failed offers: a failed offer does not advance the rate-limit clock. The
producer only uses nonblocking `try_send`: full/unavailable handoffs are dropped and counted with rate-suppressed
slow completions in the next accepted record's `suppressed` field (fast commits do not clear it). One process-wide
detached diagnostics thread formats and writes the best-effort `vqro: slow_commit` core-log line, at most once
per second, with at most one queued record and one in flight. There are no per-line tasks and no commit/shutdown
join: a blocked log sink cannot hold up the committer. Output can be lost on sink errors or process exit.
There is no timeout, retry, payload or policy change.
Fixed fields report monotonic milliseconds for total, queue (submit to dequeue), blocking persistence, adoption,
after-adopt hook and receipt send; `other_ms` covers residual preparation/scheduling. Persistence includes nested
`temp_sync_ms`, `rename_ms` and `dir_sync_ms`, accumulated on the blocking writer thread, including recovery
backup/parent barriers. On Windows, rename includes the write-through move and directory fsync remains absent.
Normally `active=none` and `slow` names the largest exclusive component, separating the I/O substages from
other persistence work. If an attempt is abandoned/unwinds within persist/adopt/hook/receipt, its unfinished
interval is charged to that stage before receipt/permit cleanup, and `active` and `slow` name it (even if another
completed component was longer), rather than misclassifying it as `other`. Active persist includes dispatch/pool
scheduling and the pending writer wait; I/O subtimes are unavailable until the blocking writer returns. This is
phase evidence, not proof a particular fsync was executing, and introduces no new cancellation or replay.
The line is bounded to 400 bytes including newline; durations saturate at u32::MAX milliseconds. All named
key=value measurements remain; there is no truncation. `ts_unix_ms` is a u64 count of wall-clock milliseconds
since the Unix epoch, captured once from SystemTime before admission/core locking and formatted only on the
detached writer, with no calendar code or dependency. It is not log emission, socket delivery or caller
acknowledgement time; latency measurements remain monotonic. Pre-epoch clocks map to zero (as in the store's
existing wall-clock helper); exceptionally large values saturate at u64::MAX.
`conn` is the server's existing numeric connection id; `req` is the existing JSON-RPC numeric id (fractional ids
use bounded scientific notation), or `h:` plus the first eight SHA256 hex digits of a decoded string id's UTF-8.
Raw string ids, keys, values, authors and payloads are never carried into the diagnostic. Internal commits without
a request use `conn=none req=none`. A method-bearing wire message with `id:null` parses as a notification,
not a mutation request, so it does not produce a workspace commit carrying that id. These are correlation
hints, not authority: connection numbers reset on restart and short hashes can collide. The immutable serde-skipped
Caller identity is copied through submit/submit_operational into the bounded Request, Trace and fixed handoff;
it does not enter workspace state or change wire replies. Receipt timing
is the committer's one-shot completion, **not** socket delivery or caller acknowledgement. Errors/retirement are
also timed after dequeue; no record is offered until the attempt completes and releases its permits. These
diagnostics add no workspace locks, awaits or changes to durability/order/results.

### Slow send diagnostics

Composer submit-to-command-reply spans above one second offer a bounded, payload-free line to a detached
writer. The TUI uses `client-timing.log` next to the existing state-directory logs, not interactive stderr or
`serve.log` (the core holds that file open). Like `bridge-timing.log` and the flight recorder, every operation is
bound to one verified private directory handle (`src/diagnostic_files.rs`; user-only files, no link following).
It reuses `ext_log`'s existing 1 MiB rotation: the current file and
one `.log.1` backup retain at most 2 MiB in total. A stable, empty `.log.lock` file applies the existing portable
file-lock convention across TUI processes, so rotation/size admission is serialized even across processes:

```text
vqro: slow_send_client send=h:<16 hex> total_ms=N reply_ms=N other_ms=N slow=reply|other suppressed=N ts_unix_ms=N
```

Agents carries a hash of the opaque per-submit `context.send_id` in the existing optional causal
`correlation` envelope (`vqro-send:<64 lowercase SHA256 hex>`), not in the semantic delivery id. Every logging
boundary independently hashes that complete correlation string again; `send=h:<16 hex>` is the first eight
bytes of this additional SHA256 digest in Client, Agents and Pi. A valid-looking wire value is never trusted
as evidence of prior hashing, and none of its hex characters are copied to a log. No digest is derived from
message text. Delivery allocation, deduplication, receipts and no-replay fences are unchanged.
Raw ids, command args, errors, output and session paths are absent.
All three send lines include `ts_unix_ms`: producer observation wall-clock milliseconds since the Unix epoch,
captured before the detached handoff, not when the writer eventually appends. Pre-epoch clocks map to zero;
values saturate at u64::MAX. Durations and rate limiting remain monotonic. The TUI's composer uses this same
client span (there is no second TUI timing format). Existing commit/snapshot timestamps remain submit times.
The owned core lifecycle lines are `vqro <version> listening on <endpoint>[ (safe mode)] ts_unix_ms=N` and
`vqro: stopping core (<reason>) ts_unix_ms=N`; these timestamps describe those lifecycle observations, not a
claim that shutdown completed or that a crash will leave a stop line.
Durations saturate at u32::MAX milliseconds; lines are at most 512 bytes including newline. A one-second
per-layer limit advances only on records accepted by a nonblocking one-record handoff (plus one in flight).
Full/closed handoffs and rate suppression count toward the next accepted `suppressed`; contended reporter
locks drop diagnostics. Logging errors/exit can lose records. No writer joins, per-record tasks, timers, waits,
retries, replay or outcome changes are added to sending. A blocked sink cannot block UI/native progress.

Agents writes through the SDK's existing extension logger (`ext-agents.log`), using the same hashed diagnostic
id and threshold. Its additional format is:

```text
[agents] slow_send_agents send=h:<16 hex> delivery=h:<16 hex>|none total_ms=N snapshot_ms=N inventory_ms=N lock_wait_ms=N lock_hold_ms=N second_snapshot_ms=N invoke_ms=N notify_ms=N other_ms=N slow=<stage> suppressed=N ts_unix_ms=N
```

Snapshot stages include the SDK fresh/cache-lock/RPC wait; inventory includes target validation and inventory
locks. `lock_wait` and `lock_hold` distinguish the shared rendering/reconciliation lock. Invoke is the full
resource RPC round trip; notify is the synchronous UI notice. Compose, nested literal send and send-mode share
one span, including errors and mode-choice replies, never duplicate records. Direct send and legacy mode actions
start their own span. Missing/unusable client ids get a fresh random diagnostic id. `delivery` separately hashes
the existing semantic delivery id, or is `none` before a native send (for example a mode-choice reply). Python also uses a bounded
one-record handoff and detached writer, with the same accepted-record rate limit; sink failures never change
command outcomes.

Pi writes only to bounded `bridge-timing.log` on the **execution host**, not bridge stderr (which can
share a repainting PTY). The directory is `VQRO_BRIDGE_TIMING_DIR` when explicitly supplied, otherwise the
host's per-user platform default (`$XDG_STATE_HOME/vqro` or `~/.local/state/vqro` on Unix,
`%LOCALAPPDATA%\\vqro\\state` on Windows). Pi deliberately ignores `VQRO_STATE_DIR`: a core-host path is not
evidence of filesystem sharing. A private diagnostic override also works with no core running. No core
connection, terminal-history read, runtime stdout/stderr capture or stderr tee is involved.

All Pi processes selecting that host/root share one active file, one `bridge-timing.log.1` backup (1 MiB each,
2 MiB total independent of agent count), and a stable empty `bridge-timing.log.lock`. This reuses the client's
portable interprocess locking plus `ext_log`'s process mutex and bounded rotation, without changing extension-log
defaults or rotating `serve.log`. New Unix files/lock are explicitly 0600; new directories are 0700.
The parent-approved legacy permission-repair rule permits **tightening only** on a verified owned, regular,
single-link file through its opened handle: Unix intersects existing permissions with 0600, never adding a bit.
Windows creation supplies an explicit TokenUser owner and protected user-only DACL. Existing Windows ACLs are
never replaced or broadened; entries granting access to other ordinary users are refused. SYSTEM/Administrators
remain outside the D22 boundary. Handles allow read/write/delete sharing for overlapping writers/readers.

The worker retains **one verified directory handle** (user-owned, not writable by other ordinary users), not a
pathname trust check followed by independent path-based writes. Directory components reject symlinks/reparse
points during setup. Every log/backup/lock open, unlink and rotation is relative to that retained handle:
`openat`/`unlinkat`/`renameat` on Unix; `NtCreateFile` with `RootDirectory` and handle-based disposition/relative
rename on Windows. Opens refuse leaf links/reparse points and verify regular type, owner and single link before
mutation. Windows trimming uses the same verified write-capable file handle, never an ordinary path reopen.
Replacing an ancestor or renaming the selected directory cannot redirect those operations. Unsafe destinations
are refused without repairing/trimming a linked or foreign target.
One fixed, payload-free stderr warning per bridge reports a refused path/storage error on the detached worker;
it is not a timing-line tee and cannot delay native progress. Readers must allow delete sharing
or close between bounded reads; an incompatible reader can fail rotation and lose diagnostics, never block sending.

Path resolution, directory creation, file opens, blocking locks, rotation, permission enforcement and errors stay
on the detached worker. A blocked worker leaves only one record in flight and one queued; later offers drop.
Errors do not retry a record or change native ACK/results. Retention is size-only, not seven days; separate hosts
have separate caps and clocks, and nothing automatically collects them. Existing backend-owned bridges adopt this
only after an explicitly approved fresh launch or ordinary safe restart; reinstalling core/extensions does not
reload or silently restart them. Missing historical stages cannot be recovered from this new sink.

The persisted legacy line format remains:

```text
vqro: slow_send_pi send=h:<16 hex>|invalid delivery=h:<16 hex> total_ms=N owner_ms=N preflight_ms=N write_ms=N ack_ms=N other_ms=N slow=<stage> suppressed=N ts_unix_ms=N
```

Pi validates a present diagnostic correlation's prefix, exact 64-character length and lowercase hex charset,
then hashes the complete string before logging. Malformed/unrecognized present values log `send=invalid`;
absence falls back to hashing the existing delivery id. `delivery` always hashes that independent existing id. Neither is an authority or an idempotency
input. Owner is the owner-row read. Preflight covers bridge validation/admission and the native write-queue wait;
the start gate still refuses overlap immediately. Write is native stdin write plus flush, not acceptance. ACK
measures waiting after that write, including Pi's own input hooks/auth/compaction/before-agent-start preflight
and bridge response scheduling. Ticket boundary stamps are opt-in measurements, not new write phases or timers.
A native error or existing caller deadline ends the measured wait; a late receipt, post-ACK idle fence and
native run/output are outside this request span. No ACK/idle evidence is fabricated; incomplete writes remain
outcome-unknown. Each layer is independently slow-only, so a missing line does not prove a fast runtime (handoff,
sink loss and rate suppression are possible). These spans measure rather than remove latency.

## Commands, UI and recovery

The core/client keep mechanism and recovery; opinions live in extensions using public primitives (D0/D17).
Commands are connection-owned, extensions contribute menus/bindings/views, and clients render terminal or generic
panel data. Settings' searchable list/detail is the same optional capability another extension can use; manifests
are static descriptive data, not an installer, permission system or dependency solver (`extensions.md`).

Safe mode starts no extensions/providers automatically. The built-in chooser gives explicit session-only
allowances; normal enabled declarations are unchanged. The vqro badge/prefix still reaches commands, undo, reset,
safe mode and quit with every extension broken. Bad key/theme settings fall back to built-ins. Core shutdown stops
extension/provider links in order, not backend-owned terminal execution (D22).

## Trust, portability and what is not built

Trust is cooperative, not a security sandbox (D8/D24). Agents may change anything users can. Managed lifetime
credentials reserve `ext:<name>` authorship; unmanaged connections have connection-scoped authors. D24 callback
proofs bind original-invoker attribution to the receiving live command, not to caller-supplied labels. These are
collision/attribution mechanisms, not a new grant system.

The endpoint contract is platform-neutral and opaque (D12/D22); Unix transport ships today, native Windows
transport remains unimplemented. Runtime/provider execution placement and any future remote reachability must
stay backend-neutral (D23): the rejected herdr document relay is not an architectural dependency. Pi, Codex and
Claude Code integrations exist, but implementation and real-runtime smokes are not whole-contract qualification:
`spec/agent-v0.md` and `spec/coordination-v0.md` remain drafts, partially implemented and unqualified. Remote-machine
UX, a registry/installer and broader view vocabulary remain roadmap/research work, not shipped guarantees.
`roadmap.md` owns their order.
