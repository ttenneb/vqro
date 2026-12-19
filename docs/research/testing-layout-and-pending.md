# Testing evidence: layout and bounded pending finish (relay-78)

## Diagnosis and scope

No pure-layout invalidation defect was reproduced. `vqro_testing.is_setup_key` already restricts setup entries to
`extension/*` and `doc/settings/*`; the fingerprint uses that same scope. Keep it. A real launch can also change
settings/declarations, and missed events or a testing-observer restart within the same epoch remain conservative
invalidation reasons. This change adds diagnostics, not an exclusion that could accept stale evidence.

`test.setup.status` now exposes the last invalidation's reason, observed/version-changed keys, changed fingerprint
fields and time. File-only edits truthfully report fingerprint fields without inventing workspace keys. Epoch
transitions explain unchanged-restart receipt carry-over. Receipt tested-at/setup/generation describe the original
check separately from current applicability; no receipt is rewritten. Legacy missing diagnostics remain unknown.
Plain CLI, Testing page and Pi summaries expose these facts.

## Retired checker selections after immutable installs (19 December)

A read-only post-install investigation found no periodic workspace setup-key writer. The final persisted setup transaction
was at 16:22:35.853 EST, author `client:612ab288cf8d1de09536bd718a348bf5:3`, touching `extension/*` and
`doc/vqro/extension-install`; the following 16:22:36.388 transaction by connection 71 touched only agent views.
The setup recorder reported no changed keys; its fingerprint changed at `setup_id`, `extensions` and `instance`.
Recent Unit receipts differed from the managed observer only at `instance.extensions_dir`: a long-lived Pi had retained
an old physical checker selection while the current observer assessed the new installed baseline. Both wrote one shared
setup-evidence recorder. Agent declarations already compare values before writing, and `view/*` remains outside setup scope.

The fix rejects a selected root that disagrees with a present installer's v2 baseline before fingerprint/admission/recording.
It gives restart guidance rather than switching a sealed context to different code. Missing legacy baselines retain explicit
selection; malformed present records refuse. Sandbox copies drop live installer receipts instead of transferring qualification.
A private-core regression first accepted a retired observer and failed; GREEN alternates twelve retired/current observations
without changing the current generation or evidence on refusal, then changes one real extension declaration and observes
exactly one generation increase across twelve further refreshes. Unit controls also cover a full baseline switch and refusal
before automatic test dispatch. No sleep or increased timeout establishes these results.

Only backend checker Python helpers change, not the sealed eight-file Pi asset tree. The existing
`plugin_testing_context.capture` producer remeasures the six helper snapshots; its byte-change refusal controls and the
existing eight-file source census/staging controls remain exact. No native qualification or approved installed snapshot
is rewritten or transferred. An already-running agent executing old immutable checker code still requires an approved
context refresh/restart; installing this guard alone cannot rewrite that old program. No live action was taken.

## Bounded pending finish

`vqro_setup_finish` accepts optional integer `wait_ms` from 0 through 30000; default 0 remains an immediate assessment.
A pending run's checker-owned receipt path is its exact `run_id`; start and elapsed times come from the recorder,
not the setup-change timestamp. Legacy absent times stay unknown. The optional wait pins the setup, generation,
selected instance/epoch and every initially pending Unit/Integration run. It accepts only completion of those exact
receipt references, not an old pass, replacement run or unrelated receipt. A changed setup/epoch, cancellation or
checker failure refuses finish. A timeout preserves pending status plus run/start/elapsed details, with no ETA.

Only this invocation polls (at most once per second); status subprocesses share its bounded deadline. No background
timer, model request, instruction delivery, Integration start or automatic retry is added. Observing an already
pending Unit also prevents a duplicate automatic Unit action and later automatic retry of its unknown outcome.
The existing automatic Unit check when a setup first changes without pending evidence remains distinct from the
optional pending-wait budget. Prompt admission now schedules/adopts that check in the background: it never awaits
status, an earlier serialized inspection or the Unit suite. Coalesced prompt scans retain exact-identity attempt
fencing; the owned Unit helper releases the serialized status/finish lane while running, so explicit finish can
inspect/join its recorded pending run. Background completion triggers a fresh assessment, not reuse of old returned
policy/evidence, and old-session callbacks are ignored. The prompt gets an explicitly sampled policy plus refresh
notice; newly observed policy is published through natural public context before slow Unit execution. Integration stays explicit or explained by a current skip. This is cooperative
completion evidence, not a native/prose completion veto. The existing Unix `fcntl` recording limitation remains.

## Native startup is not an evidence barrier (relay-85)

`session_start` schedules the optional baseline without awaiting its checker. Native RPC startup must not depend
on setup evidence: the initial policy remains unknown until the existing owned, serialized, cancellable observation
completes. Explicit status/finish still join that lane. No larger startup timeout, launch retry, or verified policy
is invented. A held-checker scheduling barrier fails on the old hook and passes on the nonblocking hook; the policy
suite is 44/44 control, 44 pass plus one expected RED, then 45/45 GREEN. Staging rejects the old census before
remeasuring the new eight-file closure; the normal producer derives a new revision, with no qualification transfer.
This addresses the demonstrated coupling, not a proven diagnosis of the original production incident.

## Private RED/GREEN evidence

- New Python controls first failed on absent invalidation/run/tested-at metadata. All **183** testing Python
  controls then passed, including layout stability, settings/file-only reasons, pending identity/times and
  unchanged-restart disclosure.
- New model-free Pi hook/tool controls first failed on duplicate Unit invocation, absent bounded wait and missing
  diagnostics. **44** plugin tests then passed: exact Unit and Integration completion, timeout, cancellation,
  stuck status reads, changed generation/epoch/run/receipt, legacy metadata and no retry after external uncertainty.
- Review caught an uncancellable first finish read before the pending-wait phase. Separate RED controls against
  the offered source failed on the missing signal and an already-aborted invocation's dispatch. The correction
  forwards cancellation through every assessment/owned helper, rechecks before Unit dispatch, and keeps preflight's
  existing 30-second bound separate from `wait_ms`. A real Python helper publishes an atomic entered-file barrier
  before blocking; the test then aborts the **first** read, awaits owned child closure, and proves no process,
  deadline timer, Unit or provider request survives. No 5 ms race is used for this first-read control. Already-aborted
  invocations dispatch nothing; abort during a completed read cannot dispatch Unit. Cancellation kills only owned
  helper work, not the external runs being joined.
- Separate prompt-latency RED controls hold the first status read or Unit indefinitely on barriers: the old hook
  cannot acknowledge until release. GREEN acknowledges before either barrier is released, coalesces another prompt,
  adopts an exact-generation external pending run with zero new Units, and keeps exactly one owned Unit while
  explicit finish promptly reports its pending receipt. Finish accepts only after the fixture publishes current
  completion. This is production-hook causal evidence, not an installed-native latency benchmark.
- The sealed Pi closure remains eight files. `plugin-final-source-measurements.json` remeasures the changed testing
  module's exact SHA-256/size; staging controls first reject the old census, then pass the new bytes. The existing
  content-derived `vqro-plugin-v0-*` producer generates a new package revision; no old receipt or installed/cached
  bytes are rewritten and no native qualification transfers.
- Follow-up lifecycle barriers hold actual status and Unit children across shutdown/reload and session replacement.
  Session-owned cancellation waits for child closure, fences queued callbacks/publication, and leaves an independently
  held external run alive. First-read cancellation still clears every deadline. **Background setup runs are
  session-scoped; turn aborts do not cancel them.** The earlier synthetic aborted-settlement cleanup was removed
  after the owner clarified that ownership: stopping a model turn is not stopping its background setup check.
- `tests/pi_testing_native_lifecycle.ts` explicitly loads installed Pi 0.87.0 source methods with a controlled
  low-level agent, without constructing native sessions/auth/model clients. Its six controls call the actual
  `AgentSession._runAgentPrompt`/`abort`: emitted events are `agent_start`, `agent_end`, `agent_settled`, not a fabricated
  before-settle event. Held setup children stay alive. Actual `AgentSession.reload`, `AgentSessionRuntime.teardownCurrent`
  and `dispose` then emit/await `session_shutdown` before invalidation/disposal and prove owned child closure.
  Source: installed `dist/core/agent-session.js:1078–1104,1608–1618,2603–2623`,
  `dist/core/agent-session-runtime.js:102–113,296–304`; normal RPC/interactive exits call runtime-host disposal.
  The public factory type has no separate dispose return hook. Uncatchable process death is not a qualified cleanup
  guarantee; no watchdog or native abort contract was invented.
- Recorder admission controls synchronize two observers after the same setup sample: one exact receipt reservation
  wins, the other adopts it under the existing lock. Manual pending/completed attempts are adopted without suite
  dispatch; a generation change between scan and admission supersedes the old request, and G1 claims cannot satisfy
  or block G2. Interrupted attempts remain unknown barriers, not automatic retries. **61** setup tests pass; the
  complete testing-Python suite now includes these controls. Explicit/manual Unit retains new-attempt semantics.
- A held G1 Unit is followed by a G2 change before completion. RED consumed G2 without starting its check. GREEN
  completion refresh schedules/adopts G2 in the background exactly once, while explicit finish stays pending until
  the real G2 receipt is current. No timer or Integration launch is added.
- Atomic admission lives in Python `extensions/testing_setup.py::SetupStore.admit_unit`, under the existing
  `fcntl.flock` and process-local RLock; there is no Rust production admission change. The additional two-process
  control gives each worker its own RLock and uses a real nonblocking kernel flock probe to establish contention
  while the first worker is held at reservation. Exactly one process starts and one adopts the identical receipt;
  the synthetic suite-dispatch ledger has one entry. G1 stays alive while G2 reserves separately, and a stale G1
  process cannot overwrite G2. The negative control disables only flock in those private workers: it deterministically
  reports `acquired` instead of `blocked` and fails, even though both per-process RLocks remain intact. No sleep or
  timing threshold establishes success. Both process controls pass with real flock; owned children are reaped.
- Fault injection makes unavailable locking and transient/recurring admission errors return an error admission
  before any suite dispatch or generation mutation. Manual best-effort health fallback stays explicit. A held
  rejected helper reports its recurring fault exactly once and never uses failure as a completion-rescheduling
  trigger, even when a newer sampled identity is offered. RED previously dispatched unreserved suites and scheduled
  a second helper; GREEN has zero suite calls and one report/helper.
- `tests/e2e_testing_finish_gate.py --layout-only` runs a real private fake core and copied extensions with all
  providers disabled, isolated HOME/runtime/socket/state and allowlisted child environments. It records Unit,
  explicitly skips Integration, applies one transaction changing **only a layout key**, and verifies the same
  setup/generation, applicable receipt and accepted finish. A subsequent settings change must expose its reason
  and actual changed key. Before this patch, layout stability already passed; the diagnostic assertion failed.
  With the patch, **30/30** assertions passed in about 10 seconds; no owned children or socket survived.
- The complete existing private finish-policy scenario, through the quick admission pool (not a FULL gate), passed
  **124/124** assertions in about 65 seconds, including restart, OFF-policy and owner-exception controls; no owned
  survivors. Source/build qualification only: no live core, real Pi session or installed-image claim.
