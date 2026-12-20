# Codex startup inventory versus queued send admission

## Root cause

A real queued-write race, not merely a too-short test watchdog. At pre-fix `6b6a3bb5`:

1. `src/codex/runtime/startup.rs:72–84` puts the completed hooks read on the application channel, then starts
   `skills/list`. Channel admission does not mean the native drain has applied that hooks result.
2. The wire test sees the **skills request**, not necessarily applied hooks evidence, at
   `tests/codex_startup_wire.rs:306`. It can admit a send in this interval.
3. `src/codex/runtime.rs:339–350` eventually applies the hooks result.
   `src/codex/startup.rs:338–339` increments the endpoint-wide `caps_rev`: even an empty observed hooks
   inventory newly declares the read-only extension-list capability.
4. The send has already returned `dispatched` / receipt `recorded`. Its old internal guard captured the
   **whole** capability revision at `src/codex/runtime.rs:858`, then revalidated it at `:868` through
   `Endpoint::validate` (`src/codex.rs:554–559`).
5. `src/rpc.rs:238–244` runs that guard before writing. It rejects the stale revision, producing a
   `rejected` receipt and **zero** `turn/start` writes. The supplied native deadline can still be unexpired.

This matches the 20 December recorded→rejected failure. The older 19 December failure log has only an
immediate count assertion/ACK timeout; it does not prove the same cause. Commit `16f237aa` already replaced
those older timing assumptions with native events and a paused clock. The current product race remained.

## Small scoped correction

Keep the caller's full conditional `caps_rev` validation before local admission. After reservation, snapshot
and compare the **same `agent.send` declaration that facts publish**, including its dynamic included-usage
annotation. Unrelated `agent.customize` discovery no longer revokes a queued send. Comparing the whole send
declaration (not only mode names) remains conservative about content, origin, guard and other send semantics.

The existing authentication/account revisions, configuration revision, lifecycle, epoch, session/run guards,
native writer phase and deadline remain checked. No input is retried, rewritten or replayed; no capability or
authority is inferred from metadata. No wire shape or caller witness semantics change.

## Deterministic evidence

`src/codex/runtime/admission_tests.rs` polls the public send future exactly once on a current-thread executor.
It must return `recorded` immediately. Before yielding to the real Peer writer, the test applies the actual
hooks-inventory completion. The old product deterministically returns `rejected` instead of `admitted`, with
no virtual-time advance, sleep or native input. The correction admits exactly one write despite the changed
full revision; direct stale-caller validation still refuses that old revision.

A negative-control table changes the actual send declaration (native included-usage capability), model
intent, epoch, session, run, lifecycle, auth and quota at that same boundary. Every case must reject with zero
native input. The existing ACK-held admission test and all five JSONL startup-wire tests remain unchanged.

Targeted checks: `cargo test --lib codex::runtime::admission_tests` and
`cargo test --test codex_startup_wire`. These exercise synthetic in-memory native peers, not an installed
Codex runtime, model, credential or real session. No timeouts were raised; no send retries were added.
