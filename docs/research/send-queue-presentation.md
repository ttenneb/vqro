# Send queue entries yield to native transcript messages

Relay 99: the former `SendQueue.rows()` rendered every settled record, including records already marked
`echoed`; `Agents.panel()` inserted these settled rows immediately before the pinned composer. This left a
bare green **Delivered** below the agent's reply. The native transcript was not the source of that line.

## Identity and presentation

- `SendQueue.admit()` mints one semantic delivery ID and captures resource, incarnation, agent epoch and
  session. `SendQueue.matches()` checks those target pins before native receipt/message reconciliation.
- `Agents.panel()` reconciles only a ready, reconstructed item stream whose epoch matches current facts
  (`Agents.view_ready()`). `SendQueue.reconcile()` matches a final native `message` with role `user` and the
  exact `delivery` ID. Similar text, an assistant reply, an unfinished message, a stale stream and a different
  delivery do not match. The transcript's existing sender attribution decides whether to caption it **You**;
  queue presentation never infers identity from that label or the body.
- A witnessed match now permanently removes the queue entry from every queue-row projection, including
  alias panes and the message-queue popup. The bounded ledger retains its bookkeeping until normal pruning;
  dropping old native history cannot resurrect the row. No send, retry or native receipt is changed.
- Until a native message matches, a positive insertion/read/completion receipt still shows **Delivered** on
  its entry, with its preview. It is not proof that this transcript contains the message. There is no expiry
  timer: existing admission pressure may prune settled records at the shared 32-record / 256 KiB ledger
  bound; restart clears live history. Delivery details and the queue popup disclose this explicitly.
- Unknown and failed entries retain **Retry** and **Edit** (including feature-free chip fallback). Strong,
  exactly matched late native input replaces that problem entry without replaying anything.

Native queue observations formerly emitted as the pinned **Messages** row, including
`Queue (settle) · trigger=would_stop`, now live only under **⚙ → Delivery details**. The existing native queue
clear menu remains there, pinned to the resource displayed in that popup. This is separate from the human
composer ledger and does not change sender provenance or `agents.send` outcome reporting.

## Evidence

`tests/test_agent_send_queue.py`: exact linkage vs text resemblance; wrong role/final/delivery/epoch and
unready streams; late unknown/failed settlement without replay; alias/history-drop non-resurrection;
unmatched-delivery retention. `tests/test_agent_pane.py` and `tests/test_agent_send_evidence.py`: native queue
diagnostics absent from conversation/pinned controls, present in Delivery details with clear action.
`tests/test_agents.py`: relocated popup action retains its displayed resource after an originating alias rebind.
