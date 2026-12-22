# relay-127: clear local failed/unconfirmed reporting rows

`agents.queue_dismiss` is separate from `agents.clear_queue`: the latter invokes the runtime's native queue clear.
The new command changes only the bounded in-memory SendQueue reporting ledger and republishes the existing views.
It never sends input, withdraws native work, fabricates non-delivery or removes delivered/echoed records.

The queue header has one **Clear failed** action/menu entry; base clients get the same command as a chips fallback.
The queue popup also exposes it. Known rejected/cancelled rows clear directly. An unconfirmed/possibly admitted
selection asks once, Cancel first. Confirmations pin delivery ids and the disclosed uncertain subset; later rows are
not swept up, newly uncertain rows refuse with a next step, and delivered-meanwhile rows remain. The main draft and
locally Waiting-for-mode rows are untouched. There was no existing per-row Dismiss action to preserve.

Scripts can preview and apply a states-filtered selection:

```
vqro run agents.queue_dismiss '{"resource":"r308","states":["failed","not_sent","unconfirmed"],"preview":true}'
vqro run agents.queue_dismiss '{"resource":"r308","states":["failed","not_sent","unconfirmed"],"confirm":true}'
```

For an exact preview/apply selection, pass the preview's `deliveries` and `expected_unconfirmed` arrays with the
second call. `removed` / `would_remove` list ids, original stages and bounded text previews; `message` is one line
with `— next: …`. Only the submitting principal or the current workspace owner can clear a row. Missing/unknown
identity cannot do so. Explicit resource selection never follows a rebound pane to a different agent.

Unit evidence: `tests/test_agent_queue_dismiss.py`, plus send-queue/review/outcome, relay-105 producer, text-client
and timing suites. RED preceded implementation. Focused tests cover filters, no-effect preview/Cancel, scoped
confirmation, new uncertainty/delivery races, caller scope, alias rebinding, header fallback and zero native invokes.

The opt-in `tests/pi_path_send_real.py --queue-dismiss` extends the existing private real-Pi **1.5.2** harness, using
only an offline public provider and a network/process namespace. A private extension registers a path-shaped
command solely to obtain a real *literal-send* refusal; it is not a claim that ordinary unknown paths still refuse.
The test previews that failed row and a real negative-preflight-ACK unknown row, clicks the native TUI header,
checks default Cancel, confirms local dismissal, then compares native queue observations and native mutating-input
logs. It also checks a delivered receipt lookup remains retained. Receipts record the exact CLI/version and hashes.
