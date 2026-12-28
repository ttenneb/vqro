# Saved Pi session changed

The Pi integration checks a bounded saved-file tail against at most eight native
cache entries. A positive change fences new input and shows one warning line:
**“Can't send to <name>: its saved conversation changed — next: restart safely; the
conversation is kept”**, with **Restart safely** as its primary action. The collapsed
details retain the observation limits. This does not identify another Pi, prove who
edited the file, or establish exclusive use. Known cached records, normal own
appends and tree navigation do not imply another writer.

A slow or unavailable observation is **checking**, not a saved-conversation-change
fence. New admission still requires a positive current check; nothing automatically
replays a refused send. Checking shows no pane warning. A later fast, current check
can resume admission without Restart. Positive change evidence still latches for
the native process lifetime, including evidence from an observation that finished
after its deadline.

New ordinary prompt, steer and follow-up admissions are fenced by the native
input hook. The bridge and Agents extension also refuse known-fenced unsent work.
Adapter-owned requests carry revocable tokens through the real native writer:
the latch revokes only still-QUEUED writes, using the same atomic boundary as the
writer. Setters, session controls, compaction and extension slash commands bypass
Pi's input hook, so their final writer check also freshly compares bounded saved
bytes with the last positive native validation. A changed/unavailable sample
rejects the unwritten request; it does not retry it or infer fresh native context.
The private sample fingerprint is not resource/owner/writer authority or published
in workspace facts. No native RPC is issued inside the writer's validation cut.
At most one blocking sampler read may be in flight per managed Pi. Its permit
belongs to the blocking IO job until it actually finishes, not the caller's deadline.
An occupied/unavailable reader refuses the unwritten request as a transient check,
not a permanent fence. It is labelled `adapter.saved_session_guard` with state
`pending`, never fabricated as a native cache observation. Finishing IO permits a
fresh explicit send to validate again; it cannot clear positive change evidence.
Native `pending` reports also withdraw readiness established by an earlier current
report; an old positive cannot authorize new admission while checking.
Read-only observations and existing explicit interrupt/guarded-Restart controls
remain available. Other unwritten mutations, including queue clearing, stay fenced;
the detector never invokes those effects automatically. A managed launch waits
for positively reported native guard metadata rather than assuming it loaded.
RPC metadata can arrive before that detached startup check. Before shared writer
admission, an initial send waits at most one second (and never beyond its original
deadline) for a positive check; pending is not enough. At most 32 adapter-owned UNSENT
requests may wait, in FIFO submission order. Metadata and abort skip this readiness
queue and can reach the writer while a send waits. Cancelling/dropping a waiting
future immediately removes its FIFO entry, revokes its token and wakes later waiters;
there is no detached waiter task or executable outbox. No input or extra RPC is sent
by waiting. Otherwise it is refused with **“Not sent: Pi was still starting. Send again.”**
This reason reaches the composer for both synchronous refusals and later receipts;
only an explicit new send can retry. The final write still rechecks binding, positive
readiness and the existing fresh-file/latch rules, without waiting for initial readiness. No saved-file path, failed/unsupported integration or late callback
can bypass positive readiness. Read-only metadata/abort remain available.
Previously acknowledged, unknown or started native work remains owned by Pi:
**nothing stops, clears, releases or replays it.** The public hook reports only
current pending state, not the queue count before a past file change; that count
stays unknown. Blocking consumption of previously native-queued work would need
a future native veto capability, not adapter emulation.

## Reload versus Restart

- Expand the warning's Details and choose **Reload saved history (view only)**
  to display a newest-tail text excerpt of a bounded current-file snapshot,
  fitted to the existing item/view budget with explicit omission labels. This
  reads only the session path already reported by this native runtime. It is not
  an arbitrary-file importer or a promise to show the complete saved transcript.
- Reload does **not** refresh Pi's active model context and never clears its
  process-lifetime send fence. A later `get_state`, snapshot, reconnect, known tail
  or native session switch cannot clear that fence either.
- Quit every other Pi using this session and wait for their shell prompts. vqro
  cannot prove the absence of outside copies or prevent concurrent relaunch.
- Use the existing **Restart agent…** confirmation. Its normal idle/queue,
  identity, configuration, binding and successful-old-exit guards still apply.
  Only a fresh native process can positively observe the saved records as loaded.
  Check the latest saved history before submitting new work.
- **Stop is not Save:** it kills this copy and does not promise a file flush.

The detector and Reload never write, repair, merge, import or export a session,
start a model operation, stop a process, or replay input. An already-running
native turn may still own work; observation does not turn it into a refused turn.

## Bounds and limits

Observations run on the execution host, not a UI filesystem poll. File generation
is an opaque stat trigger, not authorship or exit evidence. Header reads are capped
at 4 KiB, tail reads at 512 KiB/4,096 records; one racing read may be repeated
read-only. The observation budget scales with saved-file size and repeated misses,
up to eight seconds; retries back off up to thirty seconds. A timed-out read keeps
its one flight until it finishes, so repeated misses cannot accumulate observers.
Responses project metadata only, never the native cache/tree contents.
At most eight tail IDs are checked per observation: this is a sample, not complete
file integrity verification. An older external edit outside that sample or edits
preserving sampled entry metadata can remain undetected. Truncation, replacement,
header mismatch, same-size rewrites and failed checks are not silently repaired.
No global writer lease, native-context reload or lifetime guarantee is added.

The optional native status is `data.agent.native.saved_session` (version 1),
reported with source `native.input_guard` through Pi's `setStatus` event by the
managed `pi_accounts` integration, or `adapter.saved_session_guard` for its
execution-host sampler miss (`pending`, no cache-miss claim).
It is bound to the observed native session id/file before bridge use. Unknown
fields degrade normally; it is not restore, owner or dispatch authority. Older
running native integrations must be replaced through the normal guarded Restart
before they provide this observation/input-hook feature. This timeout-recovery fix
changes the bridge binary too, so it requires a **full install**. Each bridge loads
`session.mjs` when starting its Pi; only agents started or restarted after that install
receive the fix. Existing processes do not hot-reload it. Native mode must be
positively reported as RPC; native TUI/account-login behavior is unchanged.
