# F1: short cross-kind ordering-assumption source audit

Requested after protected review: inspect production extension/client code for reliance on provider/adapter
workspace events occurring before/after hello replies or command events. This is a grep + focused read, not
complete independent certification of all clients, history or receipt paths. No production client changed.

Searches covered `extensions/**/*.py`, OpenTUI `*.ts/tsx`, `src/client.rs`, Rust TUI startup and workspace-event
model, using hello/provider/adapter/first-event/before-hello/after-hello and event-dispatch/subscribe patterns.
Findings in the inspected paths:

- Python transport `extensions/vqro_ext.py:503-533` distinguishes requests/notifications from replies and
  matches replies through `waiting[msg.id]`. It does not consume “the next global event” as a hello/command reply.
- Python extension bootstrap `vqro_ext.py:780-784` reads hello then a snapshot. `run():882-901` registers
  commands and subscribes from that snapshot's epoch/sequence. `_notification():1286-1310` dispatches events
  by type and name, updating provider state independently of command registration. No provider-before/after-
  hello/command workspace-event requirement found there.
- Rust connector `src/client.rs:84-92` receives hello via Peer's id-matched call, returning the independent
  incoming receiver. Rust TUI subscribes from snapshot sequence (`src/tui/mod.rs:625,817`); its workspace model
  handles command and adapter/provider separately (`src/ui_model/workspace.rs:149,179`). No relative-kind
  requirement found in these inspected connection/model paths.
- OpenTUI RPC `extensions/clients/opentui/src/rpc.ts:47-56` separates notifications and id-matched replies.
  App startup/resync `app.ts:276-305` performs hello, snapshot and epoch/sequence subscription. `model.ts:684,709`
  handles commands and provider/adapter independently. No relative-kind requirement found in these paths.
  App's popup handling explicitly allows command replies and entry events to travel separately (`app.ts:312`).
- Workspaces startup is driven by provider/entries events (`extensions/workspaces.py:460-475`) and re-reads
  state, not an expected ordinal event. Scratch/pi.new startup readiness/retry semantics are separately audited
  in the supplied `core-f1-startup-callers.md`; this audit does not convert their policy into a core promise.
- The two known next-global-record assertions were tests, not production clients:
  `tests/command_discovery.rs` and `tests/command_hygiene.rs`. They now inject an unrelated record and wait for
  command+matchingname, preserving every row-shape assertion. No additional equivalent production assumption
  was found in the scoped grep/read.

Adjacent handshake dependency, NOT a provider/adapter workspace-event assumption: provider SDK
`extensions/vqro_provider.py:513-520` activates generation from the id-matched provider.register REPLY before
reading later effect records; `:488-490` rejects a missing/wrong generation. This is a protocol-registration
reply dependency, not hello/command/global-event quiescence. It is listed for reviewer awareness; this short
audit did not independently certify every registration-reply/effect interleaving. Protected r2 subsequently
CONFIRMED a widened F1 path violating this handshake dependency; it was not a harmless workspace-kind change.
The wire activation fence and actual-SDK delayed-reply control now preserve that reply-before-command boundary
(see `core-identity-native-order.md`). No workspace provider-event order promise was inferred or added.

No new cross-kind ordering promise, retry, native query or input replay is introduced. Exact quick and
protected re-check remain required; supplied tests and source reading are not release-binary provenance.
