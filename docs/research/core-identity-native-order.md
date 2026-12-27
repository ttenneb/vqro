# Native startup facts must precede independent effect bookkeeping

F1's exact quick on `1ec4024b9` failed `tests/native_input.rs`: a just-spawned resource id returned
`not_found` instead of the expected unsupported stream-only input effect. The native event pump awaits
identity-writer receipts, while a native effect reply arrives on a separate channel. It could record a
new creation before consuming the backend's already-accepted initial empty inventory; that older
inventory then retired the new id, and the later Upsert obtained another id.

## Try the smaller fix first

`src/native_registration_order_tests.rs` uses an owned signalled writer and a current-thread runtime.
A synchronous marker on the independent writer thread proves adoption without scheduling the native pump.
Manual future polling then dispatches a controlled native command while the older accepted Snapshot is
still queued. A second writer marker drains any already-admitted effect bookkeeping before resuming the
native pump. No scheduler sleeps, retries, production hook or native command replay is needed.

| Production change | Pre-adoption connected-health test | Queued older inventory / completed creation |
| --- | --- | --- |
| `1ec4024b9` plus regression tests only | RED: connected before write | RED: no resource r1 |
| Only deferred Registered connected publication | GREEN | RED: not_found instead of unsupported |
| Deferred publication plus native consumption acknowledgement | GREEN | GREEN |

The control is independent of premature health publication: it dispatches creation only AFTER the
Registered candidate is adopted. Moving connected publication fixes F1's durability rule but cannot
alone establish ordering between the two channels.

The smaller fix also retains a health-transition witness: a disconnect while the Registered write is
pending cannot be undone by its late adoption. Wire providers subscribe to health after publication,
not before it, so that transition cannot be mistaken for retirement by their execution loop.

## Bounded native acknowledgement

Native providers alone get a channel for128 queued acknowledgements and one active acknowledgement.
Before recording facts or observed retirement from an independent native reply, wait for the pump to
consume prior accepted metadata through normal prepare/write/adopt. The pump rechecks the native FIFO
AFTER receiving a control acknowledgement request: merely biasing a select is insufficient if an earlier
record arrives between its source and control polls on different threads. Closing the source drops the
acknowledgement; full/closed admission after native work reports indeterminate with the known backend
outcome, never a clean native rejection. The existing effect deadline and lifetime/source guards bound
and fence the wait. This sends no native command, query or input. Wire protocol ordering is unchanged.

All four native-ordering regressions passed in `vqro-f1-native-green-1912` (exit0, no warnings, valid suspend
samples): the two ordering tests, disconnect-during-write, and closed/full indeterminate-without-replay.
The queued-gone/late-kill test's exact prefix count changes from2/3/4 to1/2/3: the blocked native Upsert
remains active, but its spawn completion now correctly waits outside the identity queue for that metadata.
The controlled wire gone and late kill facts are still admitted in that order behind the held write.
These focused controls are not a release receipt; scale/identity/stall checks, exact quick and fresh
protected review remain required before offering F1.

## Cross-kind event ordering is intentionally not quiescent startup

The next exact quick on `a0546ff2` passed all other phases but failed the command-discovery test's assumption
that its registration event was the NEXT global event. Hello now completes without waiting for the background
provider identity write, so a provider/adapter event can legitimately arrive first. Different event kinds never
promised that relative order. Do not put a readiness wait or sleep back into production to silence the test.

The two command metadata tests now inject an unrelated event before registration, then receive the command
matching their target name. Every reply/event/list/snapshot row-shape assertion remains. With noise alone,
`vqro-f1-command-red-1950` made both old assumptions fail deterministically (raw101 each, graded0); with the
scoped receive loops, `vqro-f1-command-green-1951` passed all11 discovery and4 hygiene tests (raw0, no warnings).
Both units had valid suspend samples. This follow-up changes tests/documentation only, not production code,
wait budgets, native execution or wire ordering. Fresh exact quick and protected review remain required.

## Preserve startup UX without dispatching before adoption

The publication-only readiness change initially made early native effects reject unavailable while the Registered
write was pending. Source audit found real callers: Scratch auto-start and pi.new/manual tabs can reach it;
restore normally waits for connected+synced. That new user-visible refusal was NOT accepted. Effects selecting
a known pending registration now wait on the existing health watch, off the core lock and within the original
effect deadline. Source/generation and caller/owner checks pin admission; after readiness the remaining budget
is passed to native execution. No new queue, independent timeout policy or automatic retry is introduced.
Disconnected, failed or expired pending registrations reject with zero native work. Native waiters also drain
accepted metadata before first dispatch: a transport disconnect queued during the write must win, not merely
a direct synchronous disconnect. Wire EOF is rechecked before connected publication. Core hello/get/input remain
independent. The generic connect test helper is unchanged; native-effect fixtures explicitly establish readiness,
and post-native rename faults are injected AFTER successful startup, preserving their actual effect assertions.

The full Rust preflight also exposed a real channel-lifetime regression: dropping a replaced provider's barrier
sender must not close the old native metadata receiver. Only the closed control branch is disabled; old metadata
is still consumed and source/generation-ignored until producer EOF. The stale-source test is unchanged.

Final targeted controls passed native8/Core18/providers7. The native cases include held-write spawn success
(one native dispatch), direct and queued disconnect during write (zero), failed write/deadline (zero), unrelated
get below250ms, publication and older-inventory ordering. `vqro-f1-cargo-preflight-v5-2045` then passed
`cargo test --no-fail-fast` across ALL integration files (exit0, valid suspend samples, no warnings). A test-writer
error-conversion compile correction and an EOF-check variable correction were made before their controls ran;
neither compile failure is counted as a test pass. These controls still require the final exact quick receipt
and fresh protected review before release.

## Protected P2: refusal must end an initial pending registration

The fresh protected review found that identity admission refusal fenced a native source only if it was
already connected. An initial Native adapter is pending before any Registered request is admitted; when the
128 identity slots are full, that request is refused and there is no candidate left to complete. Leaving
pending=true misrepresents a failed registration as ongoing startup and leaves waiters asleep until timeout.
The source-matched refusal fence now also ends a pending registration; replacement sources are untouched.

A deterministic control holds an unrelated identity mutation and fills all128 slots, starts a spawn waiter,
and sends initial Registered plus inventory. A core FIFO marker proves both refused events were handled
while the writer remains held. It checks pending clears and the waiter wakes unavailable/rejected with zero
native commands BEFORE releasing the unrelated writer; a genuinely new producer registration then recovers,
and only an explicit new spawn dispatches once. Noise-free production4d586b15 was RED at the pending assertion;
the matching-source fence change made native9/Core18/providers7 and full cargo --no-fail-fast GREEN.
The first test harness attempted to hold a no-op which did not write; that setup timeout was corrected to an
actual unrelated identity mutation and is not counted as RED evidence. Evidence: core-f1-refusal-red-v2/
and core-f1-cargo-preflight-v6/ under the owner's scratch root. A scoped production-client source grep audit
is recorded in `core-identity-ordering-audit.md`; it is not a complete behavioral conformance certification.

## Protected r2: registration reply must precede wire commands

The re-check cleared the original P2 but confirmed the adjacent SDK handshake race. The writer finish closure
published connected health and started WireProvider.run before delivering the registration receipt. A waiting
effect could therefore emit effect.invoke before server::connection resumed and replied. The Python SDK
activates its generation only on the provider.register REPLY, so that early effect was rejected stale_generation.
Narrower windows may predate F1; off-thread publication and pending waiters created a direct widened path.
This is NOT the harmless cross-kind workspace-event change.

A one-shot wire activation fence now stays closed after durable adoption. Routing remains privately pending;
a separate readiness watch wakes waiters without manufacturing a health/lifetime change. The registering
connection uses existing bounded Peer::respond_flushed outside the core mutex, and only an actual success
envelope + successful flush opens routing and the pump. EOF, error/depth rewrite, queue refusal and flush
failure cancel the fence. Original native deadlines and adoption truth remain, without a new native query,
command, retry or replay. The connection still awaits ordered lifecycle inline, with temporary flush state boxed.

A delayed-reply control on578010f6 was RED with an actual effect.invoke record escaping before registration
reply. The fixed control holds the caller after adoption, verifies no early record, then checks first record
is registration reply and the next is exactly one effect. Those core-produced records run through the ACTUAL
Python provider SDK's public connect, generation activation, validation and effect handler (offline transport,
correlation ids only remapped); one handler executes and returns observed. Core also receives its one response.
Negative controls cover EOF, explicit error, response-depth rewrite, a full control queue and blocked transport
flush: activation stays closed, no wire native effect or resource creation. Test-transport endpoint options and
close buffer API, and the fixture's MESSAGE_DEPTH bound, were corrected during setup; those setup failures
are not counted as product controls. Final targeted native11/wire19/Core18/providers7 and full cargo
--no-fail-fast PASS (core-f1-cargo-preflight-v9). Fresh exact quick and rev-f1 re-check are still required.
