# Reading the flight recorder

`vqro logs` is an **offline, read-only** recovery command. It never connects to,
starts or stops a core, invokes an extension, writes a query event, or modifies or
rotates any file (especially `serve.log`). It works with the core stopped and in
safe mode. No indexing service or background collector is required.

```sh
vqro logs --since 2026-12-18T17:00:00-05:00 --until 2026-12-18T17:10:00-05:00
vqro logs --agent resource:RESOURCE_ID --workspace WORKSPACE_ID --json
vqro logs --id 'h:FULL_DIGEST_FROM_OUTPUT' --json
vqro logs --follow --kind message.admit --limit 200
vqro logs --event-source bridge --kind message.admit
```

## Selection and output

- The root is `--state-dir DIR`, otherwise `VQRO_STATE_DIR`, otherwise the existing
  platform state-directory default. Endpoint variables do not select a filesystem
  neighbour or override this root. An inherited terminal endpoint cannot redirect
  an explicit state root. A missing root/log produces an empty result, without
  creating it. Read errors return failure; an empty result is **not** proof that
  nothing happened.
- Default `--source events` reads only `events.jsonl` and `.1`–`.3`, oldest generation
  first. It never implicitly combines bridge/client/extension/native/transcript logs.
  `--event-source core|client|extension|bridge` filters the structured `source` field;
  `--source` selects the file family, not that field.
- `--since` and `--until` are inclusive **producer observation** times, either epoch
  milliseconds or RFC3339 with a known offset (`Z` or `+/-HH:MM`). Offset-less times,
  unknown `-00:00` offsets, invalid dates, leap-second notation and times before the
  Unix epoch are refused. Receive time remains separately available in JSON. Clock
  rollback does not change file/recorder-sequence traversal order.
- Filters AND together. `--id` OR-matches the supported identity/reference fields
  (trace, delivery, effect, operation, run, parent id, writer, resource, principal,
  agent, workspace, provider and attribution fields). Raw identifiers are SHA-256
  hashed privately in memory, exactly once. They are not logged or resolved through
  a snapshot. Shell history/process argument visibility still applies: prefer a
  displayed digest when sharing a command. Never pass credentials or message text.
- Displayed digests are explicit `h:<64 lowercase hex>` inputs, not hashed again.
  A field prefix restricts the search: `trace:h:...`, `delivery:RAW_ID`, etc.
  `--agent` matches resource, principal or agent identity; `resource:...` and
  `principal:...` disambiguate. `--workspace` matches only workspace identity.
  Transactions require `--id txn:CORE_EPOCH:NUMBER`; effects can be qualified as
  `--id effect:CORE_EPOCH:RAW_ID` or `effect:CORE_EPOCH:h:DIGEST`. Epochs are the
  recorder's displayed 32 lowercase hexadecimal characters, not guessed lifetimes.
- Legacy `h:<16 hex>` ids prefix-match full structured digests with an explicit
  ambiguity warning. They can collide. A raw composer send id is **not** the trace
  input: the existing send envelope derives `vqro-send:` plus its SHA-256 first;
  use the displayed send hash to join legacy and structured traces.
- Default output is a compact local-time timeline. `--json` emits one sanitized
  schema object per line, retaining epoch milliseconds and all known recorder
  metadata, including extension identity/generation, bounded named stage durations,
  and qualified parent/provenance. Unknown fields are ignored;
  malformed/oversized records and unknown schema versions/kinds are skipped with
  bounded stderr warnings. No arbitrary legacy text is echoed. Text controls and
  Unicode format/bidi characters are escaped, including in JSON strings.
- Default historical page is the **last 100 matching records**, maximum 1,000 via
  `--limit`. This is retained file order, not transaction or distributed-clock
  order. Scanner work is capped at 64 MiB per poll, one 2 KiB partial line, an 8 KiB
  read block and at most 1,000 result records (about 2 MiB encoded). Oversized
  `serve.log` is read only from its bounded tail with an explicit gap warning.

## Follow, rotation and evidence limits

`--follow` prints the selected historical page, then polls every 250 ms from its
file cursor. New pages can contain up to 1,000 records; `--limit` selects initial
context, not a throttle on fresh events. Backlog exceeding that bound emits a gap
warning, not a continuity promise. Warnings/gap markers go to stderr, never into
JSON stdout. Interrupted active lines are retained only as one capped partial
line; abandoned generation tails are reported as incomplete.

Readers open the selected directory once through the shared safe-file helper and
retain that read-only directory handle. Every ancestor and entry is opened without
following symlinks/reparse points; nonregular entries and hard-linked files are
refused. No directory creation, permission repair or write access is requested.
File handles close between polls; reopens are relative to that retained directory,
so replacing the selected pathname cannot redirect a follower to another root.
File identity plus byte cursor/anchor establishes the unread position after rotation.
Recorder sequences are allocated before queue admission: interleaving, lower values
and gaps are valid metadata, **not** duplicate or loss proofs. Each unread file
position is rendered even when its event sequence repeats or moves backwards.
Missing generations, changed content/identity, scan-budget exhaustion or follow-page
overflow produce a **gap / continuity unknown** warning. When the same file identity
shrinks below the follow offset, the reader instead prints one explicit stderr
notice before any reread records: `<file> was truncated; reading it again from the
start; earlier lines may repeat`. It restarts at byte zero without content or
sequence deduplication. Normal recorder rotation uses rename; truncation is treated
as an external rewrite, not ordinary rotation. An already-rendered retained prefix
may deliberately repeat after that notice, including with `--json` (the notice
stays on stderr; stdout remains record JSON).
There is no atomic multi-file snapshot or guarantee against rotation faster than
a poll, concurrent replacement during a read, producer loss, or a crash tail.
Timestamps alone never establish continuity or causation. Stop following with
Ctrl-C; this ends only the reader, not a core or backend.

On Windows, opens explicitly share read/write/**delete**, and polling retains only
the read-only directory handle, not file handles that block the writer's close/rename cycle. Handle-bound volume/file
indices identify generations (device/inode on Unix); there is no watcher, flock,
`/proc` or signal-number dependency in the reader. **Native Windows and macOS
follow/rename behaviour is unverified in this slice.** Linux fixtures exercise
renaming while a follower exists and re-opening across multiple generations;
these are not native platform qualification. Writer-side ACL/rotation qualification
belongs to the recorder/bridge slices, not this read-only CLI.

## Explicit legacy timing sources

```sh
vqro logs --source bridge --since 1797633000000 --id h:0123456789abcdef --json
vqro logs --source client --since 1797633000000 --json
vqro logs --source serve --kind slow_commit --since 1797633000000 --json
vqro logs --source serve --id req:71 --json
```

`bridge` reads `bridge-timing.log` plus `.1`; `client` reads `client-timing.log`
plus `.1`; `serve` reads only current `serve.log` (never rotates it). Legacy output
is a typed projection of known numeric timing fields, short send/delivery/request
hashes and finite stage/method/state categories, **not** a fabricated v1 event.
Missing timestamps remain unknown and cannot match time filters. Agent/workspace
and structured-source filters are refused for legacy files: those identities are
unavailable. Numeric `req:NUMBER` filters apply only where such an observation
exists. Request ids are connection-local, not globally unique transaction ids.

Run bridge queries **on the bridge execution host**, selecting that host's state
root (or its explicit `VQRO_BRIDGE_TIMING_DIR` override via `logs --state-dir`). A remote bridge need not share the core filesystem; this command neither
fetches nor copies its log. Size retention is bounded but historical Pi stderr
that was never persisted cannot be recovered by the reader.

The recorder, `bridge-timing.log` and `client-timing.log` all write through the same
shared safe-file mechanism (`src/diagnostic_files.rs`): one verified private directory
handle, no symlink or reparse-point following, user-only creation, and existing
permissions only ever tightened (an older umask-created `client-timing.log` becomes
0600 on its next write on Unix; Windows ACLs are verified and never replaced). A group- or world-writable
state directory, or one reached through a symlinked ancestor, is refused, not
repaired. The reader itself never changes permissions.

## Basic trial friction recipe

1. Record the trial's offset-qualified local time range, workspace/agent reference
   and visible outcome. Keep message text, drafts, credentials, home paths and full
   transcripts out of shared friction notes.
2. Read a bounded structured excerpt with `--since ... --until ... --agent ...
   --json`. Note any loss, gap, incomplete tail or epoch change; absence means
   **no event retained / unknown**, not “nothing happened”.
3. Narrow with the displayed trace/delivery/effect digest using `--id ... --json`.
   Query `--source bridge --id h:LEGACY16 ...` on the execution host and, separately,
   `--source client` where relevant. Short ids are ambiguous; compare retained
   full digests and actual receipts where available. Never infer an ACK is insertion
   or completion, or infer a causal link from nearby wall times.
4. Attach only the small filtered JSON excerpt, visible outcome and the private
   test's gate receipt reference. For disputed outcomes compare authoritative
   transaction history/native receipts separately; do not automatically export
   native logs or transcripts. No replay, restart or resend follows from the log.

## Repeatable private integration smoke

Run on the current checkout through its normal isolated test/gate runner (clear
inherited `HERDR_*` variables; serialize shared Cargo targets with their lock):

```sh
env -i HOME="$HOME" PATH="$PATH" cargo test --lib event_log::integrated_worker_tests
env -i HOME="$HOME" PATH="$PATH" cargo test --lib logs::integrated_admission_tests
env -i HOME="$HOME" PATH="$PATH" cargo test --test flight_recorder_smoke
```

`tests/flight_recorder_smoke.rs` starts only a fresh fake core with empty extension
catalogue and private endpoint, home, runtime and state roots. Domain outcomes and
extension readiness/exit come from RPC/native evidence, not assumed diagnostic
admission. CLI queries inspect whatever best-effort records were retained; they do
not require a once-off producer offer to succeed. Its subprocess child exercises
actual bridge/client timing workers, and the real CLI follows their complete
persisted legacy lines. A denied diagnostic payload and planted transaction
key/value/path/note must be absent from **every diagnostic/output file**, while
remaining present in the **authoritative workspace store/history**. The
recorder, bridge and client timing files are all checked for user-only permissions.

`tests/flight_recorder/admission.rs` supplies positive structured-event coverage:
a fresh in-process core uses one async producer thread and a paused real Disk
worker. All domain operations run once, zero drops/suppression is asserted before
worker release, then actual transaction/effect/extension start/exit/`logs.emit`
records reach disk and the reader follows and filters them by time/id/kind.
This fixture uses only cfg(test) helpers, never a production test RPC or replay.

`tests/flight_recorder/worker.rs` is included only in library tests. It places the
actual recorder file append behind an explicit channel barrier, observes a real
core transaction return **before releasing that barrier**, then checks the commit
record reaches disk. Hang deadlines are guards, not latency proofs. It also runs
the real disk writer's four-generation rotation and receive-time pruning at small
caps. No production cap/retention overrides or test RPCs are added. These Linux
fixtures and cross-compilation do not qualify native Windows/macOS file behaviour.
