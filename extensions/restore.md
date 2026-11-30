# Restore shells after restart

Bundled and enabled by default. Settings → Restore toggles automatic shell restoration.
This is **a new shell**, not a surviving program: no argv, input or output is replayed.
There is no history reading or scrollback capture.

- Every layout is scanned; terminal views keep their tab, slot, id and other properties.
- A provider declaring native keep is asked to enable it on existing shell terminals.
  Herdr restarts kept terminals in place. Normal coded exits and explicit kills remain final.
- Otherwise, a finished terminal is eligible only for native exit reasons
  `stopped_by_restart`, `holder_lost`, `server_stop`, or `host_shutdown` (Windows session end).
  An absent terminal requires recorded provider/core generation change and a synchronized inventory.
  Unavailability alone never proves an end. Observed user exits/removals remain ended.
- Fallback spawns the provider's default shell, not the previous argv; it compare-and-set
  replaces one view and then uses `resource.forget` (herdr's `terminal.rm`) once no pane still
  shows the old resource. No agent host is forgotten. Unknown spawn/repoint outcomes are not retried.
- The folder is recorded while live and sent unchanged in the backend host's syntax. No local
  filesystem/home probe is performed, even for apparently local backends. Missing/empty cwd is
  omitted so the provider selects its own default. A failed spawn leaves the pane unchanged with an
  honest failure note; no second spawn or missing-folder claim is inferred from error text or kinds.
  No current provider reports a qualified structured cwd-specific refusal; hc's `spawn_failed` is
  ambiguous (program name or cwd). A future provider contract may support explicit folder recovery,
  but this policy never guesses a no-cwd retry. Durable/no-replay fences remain in force.
- A configured late backend waits for connection/inventory. After 60 seconds a pane says
  `waiting for <backend>`; it can still restore when that backend appears. Only a removed backend
  declaration may fall back to a connected default backend after that wait.

## Agent boundary

Known agent hosts (`kind:agent` resources' `host`), core-recorded `bridge:true` terminals,
bridge-marked views, tier-1 `doc/agents/terminals/*` declarations, and the agent extension's
`agents.terminal_status` table are excluded. OSC 7501 alone is **not** an agent ownership claim.
The recorded `kind:agent` survives disappearance of facts. `agent_restore_views()` is the small
integration point for slice 3's future durable pane ownership; its document reader and manifest
must land together. This slice never resumes agents or changes their pane slots.

## Notices and evidence

Live `notice` content is shown by clients supporting `terminal_notice`; it expires after 30 seconds.
Older clients and the OpenTUI trial ignore it without losing the terminal.
An observed native `restarted` event says `new shell after restart`. When the same kept resource's
opaque `data.execution` observation changed while disconnected, the wording is only
`new shell while vqro was not connected`. Native foreground argv, when available, names the previous
program; otherwise only recorded creation argv/name is known.

Herdr omits stronger execution identity on every transport: hc's native pid, stable core.id
and terminal created_ms do not rule out pid reuse. Instead it reports opaque `data.root_process`
from hc's native terminal root pid, never foreground/holder pid. For the same resource identity,
a DIFFERENT observation proves replacement, enabling the offline note on local or remote hc.
Observations, keep and previous-program attribution are compared only for the same resource id
and recorded incarnation. Repointing a pane starts a fresh baseline, not a program-end notice;
legacy records without an incarnation also rebaseline without erasing durable no-replay fences.
An equal observation makes no claim: pid reuse can hide a note, not invent one. Missing/reused
native observations and a restart completed before subscription remain a known notice gap.
No local OS probe or executable-name heuristic is used. Other providers may report native
execution identity; equal observations never promise survival.

## Bounds and recovery

The extension uses the existing protected operational domain `restore`: 4 MiB declared, at most
1024 pane records of 16 KiB each (the domain's byte limit may refuse earlier). Observations are
coalesced by the worker; only changed records write. Closed/unshown panes lose observation metadata,
but unresolved target claims survive as compact per-view tombstones in the same records. Only
claim-free/completed state is pruned. Tombstones count against the pane count and byte limits;
at capacity, new panes are refused rather than evicting UNKNOWN custody, with the visible pane
note `Restore record limit reached; pane left unchanged`. The enclosing view id plus each claim's
resource id, incarnation and epoch form the tombstone key `(view, resource, incarnation, epoch)`.
While a matching UNKNOWN exists, restore admission is refused with `Restore outcome is unknown;
no automatic retry`. Layout undo/recreation and extension/core replacement do not erase these
claims. Observation records retain
provider, incarnation, cwd, kind, execution/root-process and restart evidence, plus no-replay claims;
there is no terminal output.
A durable claim precedes spawn, and an observed replacement is recorded before the view transaction.
Each pane separately retains at most 16 target-attempt fences, keyed by original resource id,
incarnation and core epoch, independent of its current observation baseline. Repointing away and
back, or replacing the extension, cannot erase an unresolved spawn. UNKNOWN fences remain across
boots; only completed old-epoch attempts expire. Legacy UNKNOWNs are migrated conservatively.
At the attempt count/record byte limit, new restores are refused rather than evicting unresolved
claims. Same-target attempts are also fenced per provider instance/generation. A global budget
admits eight native effects per second (fallback reserves one spawn plus cleanup); failures are not replayed.
Known-stale SDK caches authorize no effects. Ordinary workspace undo does not erase these claims.

Each settled pass publishes `restore.pass = {data:{epoch,done,pending,waiting,enabled}}`.
`done:true` means no immediately eligible shell work remains; after the bounded backend wait,
`waiting` panes do not block slice 3. A consumer must match the current core epoch.

The Settings toggle also turns off keep previously enabled by this extension. Disabling the extension
itself stops policy actions but cannot undo backend-native keep while the extension is stopped.
Unknown effects stay visibly unconfirmed; inspect resources/layout before taking any manual action.
After a durable claim, spawn/keep recheck that the pane is still unchanged and shown and is not
agent-owned. Cleanup samples fresh facts and refuses a currently agent-owned, changed-identity,
non-finished or non-restart-ended terminal. These are current-evidence guards, not atomic leases
against future workspace edits.
