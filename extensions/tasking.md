# Shared task board, CLI and optional Pi tool

Tasking is disabled by default and remains unqualified for live use. These clients do not enable it,
start a core/agent, acquire permissions or infer completion. Runtime todos remain personal, not shared authority.

## Board

The tasks status-menu item opens the workspace-readable board. `vqro run tasking.open '{}'` requests that
same popup, so script mode refuses it with a next action rather than opening a picker or waiting for input.
Only a client deliberately consuming interactive popup JSON should use `--legacy-interaction`.
The board publishes only derived content; canonical records still change solely through task transactions. Generic list/detail clients
show exact report/acceptance/history and declared native references; plain clients can activate a row to inspect
its exact version. A changed version offers no stale inspector actions. Long raw JSON is segmented, not silently
truncated by client text bounds. Parent/prerequisite ids are explicit; no missing archived graph is invented.

The board shows one bounded eight-row/byte-limited page. Filters/continuation are shared publication state and
are labelled in the header; selection/scroll remain client-local. `tasking.open` accepts project/owner/state/ready
and exact after/revision continuation. Empty filtered or stale pages are not all-clear. Refresh from the beginning
when the revision changes. Broken board publication/import does not disable task CRUD/raw recovery.

Explicit claim/release/reconcile, submit-an-existing-exact-report and accept-exact-candidate controls use the
rendered version/token and stable original op. They do not grant rights, stop a process, override self-acceptance,
create reports from runtime facts or retry automatically. Original ops are displayed for inspection. A deliberate
new intent after a recorded refusal uses CLI/Pi; a stale rendered action must not mint a replacement id. Creation,
assignment, new evidence, reasoned changes/revalidation and export/recovery use the existing explicit CLI/Pi APIs.

## CLI

The existing native CLI is the transport: `vqro run tasking.status '{}'`. For a bounded JSON envelope use:

```
python3 <extensions>/tasking_cli.py status '{}'
python3 <extensions>/tasking_cli.py get '{"id":"work"}'
python3 <extensions>/tasking_cli.py list '{"project":"example","owner":null,"limit":3}'
python3 <extensions>/tasking_cli.py op '{"op":"THE-ORIGINAL-OP"}'
```

Pass `--vqro EXECUTABLE` for an explicit native binary. Without a JSON argument the wrapper reads one object
from stdin. It accepts at most 16 KiB of arguments. Native `vqro run` owns platform endpoint selection,
`VQRO_PRINCIPAL` and opt-in host-context resolution, including terminal-marker/scratch-state precedence.
The wrapper strips `HERDR_*` and nonpublic vqro supervision/bridge variables; body identities confer no rights.
Private tests must select a private endpoint/state pair, never inherit a live terminal endpoint.

A mutation requires YOUR explicit original `op`; creation also needs current `submission`, graph CAS and fresh
id; other writes need exact versions/claim tokens as specified in `docs/spec/tasking-v0.md`. Neither client
mints operation/submission ids or retries. Inspect status and generate a new intent only deliberately; after
uncertainty inspect the ORIGINAL op and task, never replace the id just to make the error disappear.

JSON `ok:true` means the native CLI returned decoded data, NOT task acceptance, readiness or all-clear.
Unavailable status, filtered-page continuation and unknown/expired receipts remain intact. Nonzero native CLI
results preserve their opaque diagnostic/exit code; `wrapper_confirmation:absent` does not reinterpret that
report or assert whether the mutation was adopted. It points to explicit inspection. A killed/timed-out client
does not cancel work already admitted by the core. No automatic resend follows cancellation/reconnect.

## Native Pi (explicit opt-in only)

Add `<extensions>/tasking_tools/index.mjs` with native Pi's `--extension` option. This uses only public
`registerTool`, flags and `exec`; it never edits Pi settings/sessions or injects into an existing agent.
Optional native flags `--vqro-tasking-python` and `--vqro-tasking-cli` select explicit Python 3.11+/vqro executables.
The `vqro_task` tool takes `{command,args}` and supports the same public task commands. Native Pi controls
abort/timeout; neither a runtime exit nor a tool result accepts a task. Reads default list limit to 3 only when
omitted. Explicit arguments/operation identities are not rewritten. Oversized output is reported as unavailable
in the tool text envelope, not silently truncated into a false empty page/all-clear; use a smaller READ or CLI.
The source package/asset inventory is shared by Unix/Windows installers and private fixtures. Node API-stub
checks are not a native Pi model/session or Windows runtime qualification.
