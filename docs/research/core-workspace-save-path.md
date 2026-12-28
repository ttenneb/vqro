# Workspace save path: F2

## (a) Durable workspace groups

The existing bounded committer drains only already-ready durable workspace requests. There is no timer,
new admission budget or native-effect batch. A ready control prevents further draining; deferred and
operational requests terminate the durable prefix. A runtime reconciliation hook is the final member of
its group. Remaining drained requests retain FIFO position and their original byte/progress charges.

One owned blocking job starts with an O(1) committed Store copy and a private staging context: no path,
no access to the live physical-writer gate. Every prepare receives both current runtime Core and the
accepted candidate Store. Namespace normalization, authority, CAS, expanded undo accounting and default
undo therefore see prior accepted members, not the pre-group public Store. Runtime lifetime checks
retain the existing per-member irreversible cut. A failed member restores its private checkpoint;
accepted records retain their actual transaction/changed values and namespace index, not whole Store
roots. Queue admission and expanded-byte limits still cover active work.

After all accepted members prepare, the original Store's persistence context serializes and replaces
once. A clean failure adopts none; post-rename failure adopts all and each receipt names its own txn.
History and events stay per transaction. Intermediate event values are captured before the suffix changes
the candidate; they are not reread from the final Store. The final Store is exchanged once under Core,
member events publish FIFO, then the runtime hook and individual receipts complete. A lost receipt never
cancels the owned write. Unexpected writer failure is indeterminate/fail-closed, never an automatic retry.
Snapshots can observe the final group, not its private preparation stages. No new wire fields are needed.

The existing `queue/persist/temp_sync/rename/dir_sync/adopt/hook/receipt` timing distinctions remain. Slow
commit `group` is the number of accepted members sharing that physical barrier (zero on the old singleton
path). The same measured filesystem spans belong to every member waiting on that barrier: they are not
additional filesystem calls. The logger remains bounded to 400 bytes and retains its existing rate limit.

### Controls and qualification status

`tests/support/group_commit_cases.rs`, included by `tests/commit_off_lock.rs`, uses only existing public
APIs and the private slow-writer fixture. A blocked first write makes queued readiness deterministic.

- Eight ready requests: one further physical replacement, eight receipts and recovered history records.
- Invalid middle CAS: no consumed id, neighbors commit, earlier event has its intermediate value.
- Clean versus renamed faults: no individual retries, exact per-member unconfirmed ids/publication.
- Queued default undo: select the preceding candidate member, not the still-public earlier history.
- Declaration hook: stop the group, reconcile, then preserve the remaining queued FIFO.

The public controls run unchanged on the pre-F2 base for RED evidence. RED-v3 is accepted: five exact
physical-write-count failures, with default undo invoked through `command.invoke/vqro.revert` and its target
checked in history. Earlier RED attempts had harness errors and are not qualification. The initial candidate
GREEN stopped at a duplicate queue helper before any tests ran; that helper now reuses the existing method.

Six group-only unit controls in `src/commit/group_tests.rs` park the existing receiver until every prefix
member is ready, then drive the actual worker. Notifications and condition variables hold a shared physical
barrier across receipt cancellation, lifetime retirement and shutdown. Controls also cover active-write versus
control ordering, four-control fairness, deferred/operational boundaries, retained request/byte charges and
late state-lock fencing. Assertion blocks cite the protocol; a test-only extension-lifetime seam uses the
ordinary lifetime checks/retirement without starting children. No sleeps arrange grouping or readiness.
The successor all-targets check passes without warnings. Commit (a) passed 30 targeted commit tests, 21
public off-lock controls and full Rust (2,406 passing, 52 already ignored), with no warnings and a valid suspend
clock. The six new grouped-path tests and all five public RED controls are GREEN. This is not final quick or
protected-review clearance.

## (b) Split history (light candidate, runtime qualification pending)

The workspace keeps an always-empty legacy `history` array beside a versioned generation/watermark descriptor.
`src/store/history_log.rs` shares one serialization path among singleton, grouped and deferred saves under the
existing writer gate. Only new history records are encoded/appended between compactions. The history barrier
precedes the unchanged workspace atomic writer; its own rename can never classify a workspace adoption.
A clean main-file failure leaves an owned provisional suffix to trim on the next explicit action. Main rename
advances the committed history offset even when its final barrier is unconfirmed; members retain their exact ids.

Recovery reads entries independently, caps log bytes/frames, validates generation and contiguous coverage through
the main watermark, and never exposes an uncommitted suffix. Missing/corrupt/unsafe logs retain entries and raw
sidecar bytes with a notice, then use another generation. Descriptor absence means embedded legacy history, not
an orphan scan. Migration is read-only until the first save preserves the raw original. Compaction replaces a
retained suffix only at a multiple of the history horizon, after main publication; maintenance failure is separate
from the transaction outcome. Deferred coalescing that evicts an unsaved prefix likewise moves only its known
retained suffix to a distinct generation. No retention limit is enlarged.

The cost is honest: append history sync plus the main replacement may use more barriers for an isolated save.
The reduction is encoded/replaced bytes, amortized by grouping, not a claimed machine-independent fsync latency
win. The separate deferred thread remains in (b); the one physical I/O owner is still (c), not credited here.

Six public controls in `tests/history_split.rs` cover split roundtrip/append bytes, legacy migration and old-shaped
rollback, main clean/unconfirmed boundaries, corrupt/missing/gapped/wrong-generation logs, descriptor precedence,
torn uncommitted tails, periodic compaction and undo. Private history tests cover append sync/publication faults,
post-commit maintenance faults, bounded recovery, unsafe raw preimage preservation and coalesced-history gaps.
The flight-recorder smoke classifies the sidecar as authoritative state while retaining diagnostic redaction and
private-permission assertions. First all-targets checking caught a public fixture incorrectly accessing a private
field; it now uses the existing public server/writer/RPC seams without a new API or visibility change. Runtime
RED/GREEN, full Rust and actual rollback remain pending an explicit run grant.

The real pre-F2 installed executable has been copied and hash-checked privately for the actual old-core
load/save/new-core migration control. Its execution and final results belong in the eventual offer, not a source
claim. Approved rollback wording: “rolling back keeps everything except undo history: an older core starts with
an empty undo list”. Both the older writer and a later new-core migration must leave the orphan byte-for-byte
untouched. A new generation uses a distinct filename; never delete/truncate/overwrite the orphan or merge its
records into undo without the lost committed watermark. The actual binary control must establish that preservation.

## (c) Pending implementation

One physical I/O owner with at most one already-in-flight nonpreemptible write remains unimplemented. Durable
work must supersede covered pending deferred snapshots, not an active syscall, and preserve deferred responsiveness,
operational formats, poison/no-retry behavior and late state-lock fencing. Final quick and protected review remain
required on the combined tip before any offer.
