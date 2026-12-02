# Shared tasking v0 — direction and admission contract

**Slices 1–5, 2026-12-01: shared grants, generic capacity, protected storage and explicit task lifecycle are
implemented as opt-in candidates; final slice 5 review/gates remain pending. No board or live-use qualification.**
The human authorized building shared tasks, including capacity configurable **up as well as down**.
The human selected option A below after independent capacity review; subsequent slices may now proceed.
This document does not change the implemented [core protocol](core-protocol.md) or silently remove
[coordination-v0 §11](coordination-v0.md#11-out-of-scope-v0)'s task-engine exclusion.

## 1. Settled direction

- Build vqro's own shared board, workspace-readable, not a private per-agent todo or an external tracker.
  Project filters organize data; they do not provide confidentiality.
- Default admission: **1024 retained full tasks** (unfinished and finished together), **256 online archive
  summaries/markers**. Both settings must be raisable above defaults, within an explicitly declared,
  qualified hard bound. **Human-selected A: 1..1100 tasks and 1..512 markers, both maxima together, in one
  proposed 16 MiB domain.** This is decided scope, not measured implementation safety.
- Workers do not accept their own results by default. An explicit human override must be attributed and reasoned.
  Coordinator/reviewer acceptance refers to an exact submitted report and definition, not a runtime completion.
- No automatic takeover of silent workers. Inspect evidence and explicitly reconcile or reassign.
- Check authority from a fresh configuration snapshot at the serialized task mutation queue head immediately
  before authorization; record its epoch/sequence. An already-authorized change may finish committing after
  later revocation. This is not grant-at-commit atomicity across domains.

A shared task is an attributed deliverable agreement, not an execution, inbox receipt, personal plan or tool
permission. Assignment and explicit claims are distinct. Claims fence task writes, not filesystem/process work;
restart requires explicit reconciliation rather than inferred failure or reassignment. Native completion, personal
Todo completion and delivered notifications never imply shared acceptance. No scheduler, automatic invocation,
input replay, background archive or native-plan synchronization is included.

## 2. Admission settings and invariants

Proposed ordinary attributed configuration:
`doc/settings/tasking.limits = {retained_tasks:1024, archive_markers:256}`.
Absent settings use defaults; malformed present settings must not silently fall back. Each present value must
be an integer (not boolean), at least 1 and no greater than the corresponding qualified hard bound.
The names are proposed extension settings, not shipped protocol methods.

Report configured values, effective admission values, occupancy, hard bounds, declared physical capacity and
any refusal separately. Invalid/over-hard-bound settings visibly block new admissions; they never recreate an
empty authority, overwrite evidence or manufacture a usable default. Already-funded completion and recovery
remain available under the previous recorded funding. A partial/malformed object is invalid, not a reset.

Lowering below occupancy retains every record, owner, claim, report, acceptance, operation fence and funded
completion/export allocation. New admissions in that class refuse until occupancy drops below the new limit.
Raising within the qualified hard bound changes admission only; raising above the default is required, not an
optional future feature. At equality a new record refuses. Retained-task and marker admissions are independent
but both must pass encoded byte/record funding preflight; class limits do not promise physical space exists.
Undoing settings changes admission, not protected task evidence. No physical shrink, migration, archive,
reassignment or claim reset follows a setting change.

The declarative scenarios in `tests/fixtures/tasking/admission.json` cover these obligations. Their `hard` and
`above_default` references resolve against the selected 1100/512 bounds. Slice 1 checks fixture integrity
and budget arithmetic only, **not runtime admission conformance**. A later task authority must execute the full
ordered scenario, compare public results/status and verify retained authority/evidence after every step.

## 3. Measured existing mechanism (source audit, not a live registry measurement)

At this slice's source pin the limits are:

| Mechanism | Actual limit | Evidence |
|---|---:|---|
| Operational default | 2,097,152 B / 1024 records | `src/operational.rs:10–11,22` |
| Per-domain minimum | 131,072 B / 64 records | `src/operational.rs:14,21–22` |
| Per-domain maximum (slice 3) | 16,777,216 B / 8192 records | `src/operational.rs:12,21–22` |
| Domain count / aggregate declaration | 16 / 33,554,432 B (32 MiB) | `src/operational.rs:9,13,183–185` |
| Owners | One domain per supervised extension owner | `src/operational.rs:166–185` |
| Normal lane | Declared bytes/records minus ceil(10%); control may use reserve | `src/operational.rs:112–113` |
| Header/audit reservation | 65,536 B inside declared allocation | `src/operational.rs:17,53,65` |
| Record key+entry | 258,048 B; key at most 512 UTF-8 bytes | `src/operational.rs:18,94–104` |
| Batch/page | 64 items / 262,144 B; mixed domains reject | `src/operational.rs:15–16,85–86,94` |
| Recovery read | Max domain + 65,536 B; header/allocation checked | `src/operational.rs:19,56–66` |
| Persist | Whole encoded document, no larger than declaration | `src/operational.rs:119–124` |

Declared capacity, not current payload size, is charged against the aggregate. Two maximum-sized domains fill
32 MiB; sixteen default-sized domains also fill it. The actual loaded declarations on a user's server are
**unmeasured**; do not inspect or infer them from source. The bundled coordination adapter requests 4 MiB
(`extensions/coordination_store.py:11–13,114`); this is not evidence of any particular live declaration.
A hypothetical 16 MiB task domain plus that 4 MiB declaration leaves 12 MiB for every other owner, not 12 MiB
per domain. Registration must visibly refuse if aggregate headroom is unavailable; no fallback store.

Workspace storage is a different budget: current entries 16 MiB / individual entry 1 MiB
(`src/limits.rs:16–17`), undo history 500 transactions / 8 MiB (`src/store.rs:38–39`). It is not spare operational
capacity and must never become task authority fallback. Operational persistence uses the store's durable writer
and process-held lifetime fence (`src/operational.rs:140–141,169`; `src/store.rs:606–617`). Ordinary undo/import must
not resurrect protected authority; corrupt files remain retained and fail closed (`src/operational.rs:157,168`).

## 4. Baseline 16 MiB design and what it needs

**Selected storage design, still requiring generic core changes/qualification:** one bounded protected non-undo domain, owned by the
replaceable tasking extension, with all task/graph/receipt/acceptance changes in the same atomic transaction.
No task schema or policy in core. Sharding currently needs owner-limit changes and cross-domain consistency;
pretend extension owners and private persistence are not alternatives. Keep using generic primitives.

The proposed default funding, in encoded bytes including keys/envelopes/index allocations:

| Allocation | Bytes | Records |
|---|---:|---:|
| 1024 task slots × 12 KiB (including funded completion) | 12,582,912 | 1024 |
| 1024 operation/refusal slots × 512 B | 524,288 | 1024 |
| 256 markers × 1 KiB | 262,144 | 256 |
| Graph/query/submission/archive catalogue metadata | 262,144 | 256 |
| Two export plans / future completion funding | 131,072 | 16 |
| Header/audit | 65,536 | — |
| Complete entry-map punctuation | 2 | — |
| 10% generic recovery reserve at 16 MiB / 8192 records | 1,677,722 | 820 |
| **Total** | **15,505,820** | **3396** |

Pre-reserve allocation is 13,828,098 B, below a 16 MiB normal ceiling of 15,099,494 B. This arithmetic fits
16,777,216 B / 8192 proportionally scaled records. **The former 8 MiB maximum could not fit it**: tasks alone
need 12 MiB. Slice 3 raises the generic limit, not task admission or qualification. These are funding envelopes, not measured task encodings or proof
that all proposed task definitions fit; encoded preflight and maximum-encoding fixtures are still required.

Slice 3 raises per-domain validation/reporting and the derived bounded file-recovery limit to 16 MiB, with
explicit snapshot reply guards, grow/reopen/aggregate/record tests and an old-reader compatibility oracle.
The generic 2 MiB default, one-owner rule, request/record bounds, 16 domains and 32 MiB aggregate are unchanged.
An old 8 MiB reader cannot open a 16 MiB declaration: downgrade requires verified export/offline migration,
never shrink/reinterpretation/replay. Maximum-load interference qualification remains a later prerequisite.

Before live use: private maximum-funded rewrite/recovery/full-snapshot/slow-reader tests alongside layout and
interrupt/answer traffic against an unloaded baseline, with numeric memory/latency budgets approved **before**
execution. Require zero adopted-write loss/duplication, bounded explicit overload, no starvation/unbounded growth
and independent exact-pin review. The later 200-writer/600-reader qualification is not a substitute. No performance,
portability or runtime conformance claim follows from arithmetic or existing coordination tests.

## 5. Open work and release boundary

- **DECIDED: configurable up, option A (human decision relayed 2026-12-01).** The selected bounded rectangle is
  1100 tasks / 512 markers in one proposed 16 MiB domain, defaults unchanged.
  With unchanged other envelopes and complete-map punctuation, this needs 16,701,852 B / 3728 reserved records,
  leaving only 75,364 B. Index/catalogue/graph funding must be re-derived at both maxima together; arithmetic is
  not encoded-capacity or performance qualification. The provisional full-program estimate becomes 15 hours agent
  work + 7.5 hours build/test/review waits (previously 14 + 7); no comparable measured implementation throughput
  supports these bottom-up forecasts. The modest approximately 7% task increase may not meet the human's intended
  growth; the human nevertheless explicitly chose A after receiving the alternatives/estimate. The larger
  2048-task / 512-marker alternative (32 MiB domain / 64 MiB aggregate, 17 hours work + 9 hours waits) is not
  selected. Subsequent slices proceed with A; generic 16 MiB support and encoded/index/maximum-load qualification
  remain required before live use. The default funding table remains a baseline, not the maximum test load.
- Shared task grant vocabulary/project-target authorization is implemented in the common `coordination_policy`
  module. `Policy.has_task(principal, right, project)` / `require_task` take the core-resolved effective principal,
  an exact task-family right and the task's recorded project id (not an agent id or a fabricated resource).
  Instantiate a fresh Policy from one captured configuration/resource snapshot at the task mutation queue head;
  record its configuration epoch/sequence in the later task decision. This check is not grant-at-commit CAS and
  does not enforce task lifecycle/worker/reviewer rules by itself. Existing `has`/`require` remain agent-target
  coordination checks and cannot authorize task rights. All consumers must upgrade together before task grants
  are seeded; no grant seeding, task transitions or adapter changes occur in slice 2.
- Task lifecycle/graph/report/acceptance is slice 5 below; dedicated CLI/Pi access and board remain later slices.
  Storage/export work is slice 4;
  verified export/free must retain source on uncertain I/O; no evidence eviction to make admission fit.
- No merge, push, install, live session mutation or second-implementation stability claim is authorized by this slice.

## 6. Storage foundation (slice 4)

`tasking_authority.py` uses the existing operational-store adapter with an explicit 16 MiB `tasking` declaration,
never workspace authority or a private database. Coordination's default declaration remains unchanged. One queue
captures a fresh common Policy snapshot, checks the recorded project right, then commits task/metadata/receipt CAS
operations together. Internal mutation planners are not a public raw task-write command; slice 5 layers validated
lifecycle transitions over this authority. The recorded decision carries the exact configuration stamp and authority incarnation.

Logical keys are `meta`, `task/<SHA256-of-canonical-id>`, `op/<0..1023>`, and bounded export/catalogue keys. The full
id stays in each task/marker; ids are never inferred from a hash. Operation receipts are caller/op/fingerprint
hashes plus a bounded result/refusal and the exact authorization cut, at most 512 encoded bytes including worst
future version/key overhead. Stored tuple: `[0,principal_sha256,op_sha256,fingerprint_sha256,outcome,cut]`.
`cut = [0,exact_configuration_epoch,sequence_base36,authority_incarnation,at_ms_base36]` is versioned and lossless,
not a digest or a completion-time approximation. The caller digest is the existing attribution identity; no
additional caller-context digest is promised. Sequence is bounded to u64, time to 2^53−1, and the exact epoch's
encoded string to 34 B (the current core emits 32 hex characters). Unsupported stamps stop admission rather than
truncate/default/reuse the operation id. Policy expiry checks use that same recorded admission time. The largest
public unknown-export receipt with maximum-width cut is 505 B, within the unchanged 512 B slot. Missing/legacy
unstamped receipt formats fail closed; no migration invents a historical cut. These are not execution receipts. A retained repeat returns its original result, changed payload conflicts, and
unknown old-epoch ids cannot mutate. A completed 1024-operation window rotates its epoch atomically; restart
confirms a new epoch before admission, preserving all evidence. Authority incarnation changes only on restart,
not on window rotation, so later claim reconciliation can distinguish these cases. No automatic effect follows.
Store failure or adopted uncertainty stops mutation admission until confirmed restart; reads/operation inspection
remain available and no automatic retry invents an id. Unknown/corrupt authority is never reset to empty.

Full tasks reserve 12 KiB, markers 1 KiB, operation slots 512 B, metadata 256 KiB and two export plans/future funding
128 KiB. These are future-growth envelopes, not current-payload estimates. Ordinary edits of retained funded work
remain possible under invalid/lowered admission settings; new admissions fail visibly. Lists are at most 64 rows /
256 KiB and bind the logical mutation revision, rejecting changed cuts instead of silently mixing pages.

**Confirmed marker extension:** retain the recorded project SHA256 as well as the task identity and export digests.
Manage/recover/late-link on a freed task require a caller-supplied exact project whose digest matches; missing or
mismatched digest refuses, never infer from an unavailable archive. The stored compact tuple is
`[0,id,creator_submission_sha256,report_sha256_or_null,acceptance_sha256_or_null,terminal_state,superseded,
successor_id_sha256_or_null,archive_sha256,manifest_sha256,project_sha256,free_cut_index]`. Its worst conservative complete
key+entry encoding is 1012 B, including a 64-byte maximally JSON-escaped id, seven full digests, longest terminal
state, u64 version and pair punctuation. `free_cut_index` points into the pinned catalogue entry's immutable
phase-cut list; marker+catalogue insertion is one CAS commit. Full-state startup and mutation preflight require
the matching catalogue id/manifest hash, an in-catalogue index, and the terminal `free` action at that index.
Dangling, mismatched or freeze-phase references refuse before publishing a new authority epoch, never infer or
repair a witness. Valid links remain stable after receipt-window eviction and restart. No separate project/cut
journal is funded.

`tasking_exports.py` implements explicit same-project plans of at most 16 terminal tasks; at most two plans
reserve marker/catalogue capacity before any file write. Frozen exact task versions cannot be edited until
free or explicit abort. Archive catalogue entries are at most 4096 encoded B and 32 records. Locators include
an explicitly supplied authority-host label (operator assertion, never a guessed native/client identity).
Native Windows export/confirmation refuses until qualified.

Each newly admitted export phase records its OWN cut, not the freeze cut: plan/catalogue phase tuple is
`[action,principal_sha256,op_sha256,cut]`. Plans reserve at most eight witnesses, including one terminal free/abort
slot. Further new export/confirm I/O refuses `cut_history_full` at saturation; retained repeats add no witness or
I/O. Complete maximum-width eight-cut catalogue/plan records and the largest possible external receipt are
preflighted before any file write. Catalogue stays at 4096 B/entry, marker at 1024 B, receipt at 512 B; all capacity
arithmetic and 1100/512 combined bounds are unchanged. A terminal free stamps the marker's pinned catalogue;
abort/refusals retain their cut in the bounded operation ring even when the plan is removed. Per-operation
retention is bounded by the existing 1024 receipts; no unbounded decision journal is implied.

Export records a durable `exporting` intent/operation receipt before external I/O and records its observed
result afterwards under the same admitted operation/authority cut. The already-admitted finish preserves that
cut even if grants/configuration change during I/O; a completion-time snapshot cannot substitute for it.
Repeating the op never repeats I/O. Unknown
export retains all frozen source, permits read-only inspection, and requires a new explicit `confirm` operation
which only verifies/fsyncs the exact existing file/directory; it never creates a missing export. Only a confirmed
export with exact readback and unchanged frozen task versions can atomically replace source tasks by compact
markers, insert the catalogue entry and release the plan. Invalid/lowered settings do not consume previously
funded free space. Missing/corrupt archives, CAS conflicts and uncertain metadata commits never authorize retry,
source erasure or native effects. Abort releases the freeze only; it never deletes source or an uncertain file.

## 7. Opt-in storage/recovery commands (slice 4)

The `tasking` extension is **disabled by default** until explicit opt-in/safety qualification. Its recovery
commands register before autonomous domain/bootstrap writes. Missing/unsupported/aggregate-full capacity leaves
status and raw get available without creating empty authority, workspace fallback or repeated registration.
`status` reports unknown occupancy as null while authority is unavailable, not a misleading empty board.
The standard SDK caller/proof is required for writes; body identities and incomplete old callback metadata confer
no task rights. Background boot records the extension actor, never an invented initiating worker.

| Command | Storage surface (not task lifecycle) |
|---|---|
| `tasking.status {}` | readiness/diagnostics, operation epoch, authority incarnation/revision, configured/effective/hard bounds and physical declaration |
| `tasking.get {id}` | `{entry: {version,value} or null}`; full task or compact marker, read never consumes |
| `tasking.list {after?,revision?,limit?:64,project?}` | bounded rows plus revision/next; changed revision conflicts |
| `tasking.op {op}` | caller's compact recorded fingerprint/outcome, unknown current id or expired old id; never proof of absence |
| `tasking.export {action,op?,project?,...}` | `inspect {plan}` is read-only and returns `{plan: entry or null}`; other actions require exact project, fresh op and `task.recover` |

Export actions: `freeze` takes `tasks:[{id,expect}]`, explicit existing absolute `destination` and authority `host`
label. `export`, `confirm`, `free`, `abort` take the returned `plan` and its exact current `expect` version.
Fetch inspect/status after any uncertainty; never invent a retry id automatically. The slice 5 lifecycle commands
below now accompany this storage surface; no board, inbox notification, scheduler, native object call or agent
input is introduced. The private actual-core probe `scripts/probes/tasking_storage.py` checks SDK bootstrap/status,
16 MiB declaration and public create/claim/submit/reviewer-transfer/accept/restart/reconcile with distinct private
RPC principals. Terminal export preconditions now use real public create/cancel, not synthetic task bodies.
Distinct freeze/export/confirm/free/abort/refusal configuration cuts survive core/extension restart in receipts
and pinned marker/catalogue; task mutations do not enter workspace undo and restart does not replay export.
Callback/store controls separately cover during-I/O revocation and adopted finish uncertainty. These checks are
not a second agent-runtime/backend implementation, native completion proof or maximum-load qualification.

## 8. Task definitions and graph foundation (slice 5)

`tasking_model.py` supplies validated create/edit planners through the public commands in §11.
A caller supplies an exact opaque `id` (at most 64 UTF-8 bytes), current-epoch `submission`, explicit project,
reviewer and graph revision; owner may be null. Creation is open, attributed to the actual effective caller and
never invokes an agent. Repeating the same current submission/definition deduplicates; changed admission payload
conflicts, expired submissions never recreate work under a new op, and retained full tasks/markers prevent id reuse.
`graph` is a separate monotone CAS counter reported by status, not the per-mutation/list revision.

Definitions contain title/description/criteria, optional parent, at most 32 exact same-project prerequisites,
optional explicitly authored hold/next action/check time and at most four bounded native references. Missing,
self, duplicate or cross-project edges and cycles refuse whole; hierarchy is validated independently. A hold's
check time never schedules or releases anything. Native completion/reference fields remain assertions and cannot
set shared state/acceptance. Archived outgoing edges and prerequisite basis tuples require verified archive
access; unavailable history is never guessed to be an empty graph or a satisfied basis.

Definition edits record attributed bounded reason/digests, increment definition/generation and invalidate active
claims/candidates. A reasoned reviewer-only transfer preserves the submitted result/definition while task CAS
and the new exact reviewer fence old decisions. It grants no acceptance right to the replacement principal.

Task partitions remain 3840 B definition/owner/claim/admin, 2304 B prerequisite basis, 3072 B next acceptance,
2048 B reports/previous acceptance, 768 B fixed closure and 256 B key/envelope. Preflight funds future claim,
candidate, exact reviewer/owner acceptance and a maximum-width latest decision cut within those SAME envelopes.
The task retains its latest decision witness beyond receipt eviction; historical operation retention remains
bounded. Count/text maxima do not promise every combination fits. Oversize definitions refuse without truncation;
report/admin history overflow requires an explicit successor rather than deleting evidence.

## 9. Explicit worker and reviewer planners (slice 5)

Assignment requires manage rights, records a reason, clears claim/candidate and fences the prior generation;
ownership survives worker disappearance and release. Work rights do not imply assignment or acceptance rights.
An assigned owner (or authorized self-claim of null ownership) explicitly claims ready open work. Claims do not
expire. Normal worker writes carry exact task CAS, generation, authority incarnation and any recorded binding.
Bindings are asserted endpoint/session references, not physical execution exclusion or authenticated native route
proof. Transfer never stops an already-running worker; it only fences canonical task writes. Late evidence is
explicitly labelled and cannot select a candidate or acquire a claim.

Restart preserves old claims/results, requiring explicit owner confirmation under a NEW generation/incarnation
(or reasoned manager transfer). It never resumes inbox gates or invokes an agent. Holds, unsatisfied prerequisites
and changed accepted-result bases block submit/accept; an open task records its current accepted basis on claim.

Reports are immutable attributed compact assertions, at most eight and within the 2048 B shared reports/history
partition. A manifest reference requires explicit host/locator and lowercase SHA256; its presence does not prove
an artifact exists or a validation ran. Failed/blocked reports do not complete/cancel a task. Submit selects one
current-generation/current-definition candidate and clears the claim; it is not acceptance.

Acceptance requires the recorded reviewer plus task.accept, exact current task/candidate/definition and accepted
prerequisite basis. Worker self-acceptance is denied even with accept rights; only a reasoned explicit workspace
owner override permits it. The tuple stores exact report-id/report/definition/basis digests, actual accepting
principal, time and bounded reason. A replacement reviewer gains no implicit grant and can inspect the SAME
submitted report without rewriting it. Request-changes preserves reports and requires a new claim/report.
Funded release remains legal at the maximum generation without wrapping a token; new claim then requires a
successor.

## 10. Terminal escape and explicit replacement (slice 5)

Manage rights plus exact task CAS authorize cancel/reopen/revalidate/seal/supersede. Cancel is not native failure
or process interruption. Reopen preserves the prior acceptance/basis/candidate/closure as labelled history and
keeps reports; if the funded history cannot hold it, refuse `successor_required` without erasure. Revalidation
requires a reason and fresh accepted basis; it does not rewrite an historical downstream acceptance. Changed
prerequisites on active/submitted work require explicit revalidation or a reasoned definition/edge edit; accepted
downstream results remain accepted with a derived warning, never automatic undo.

`seal` takes an explicit lowercase `reason_digest` and uses only the reserved 768 B closure tuple
`[0,actor_sha256,old_generation,new_generation,reason_sha256,successor_id_or_null]`. It clears claim/candidate and
terminalizes nonterminal work as cancelled while preserving every report/administrative decision. Generation
never wraps, including at 2^53−1. The full successor id is funded in this closure, not duplicated into the tight
base partition; readers/exporters derive the replacement link from it.

`supersede` atomically creates one explicit fresh successor and links the exact source. It needs manage AND create
rights in the same recorded project, caller-chosen new id/submission, current graph CAS and expect-absent target;
no grants or dependencies are redirected. Already accepted/cancelled sources retain their outcome/acceptance.
At full task admission the combined operation refuses whole; standalone seal→verified export/free→explicit
create/link from the retained marker remains legal. A later link preserves the original sealing reason and the
new successor records its own link reason/cut. Marker links keep the pinned free-witness index unchanged; a
superseded accepted prerequisite remains unsatisfied even if its archive is unavailable after restart.
These planners are not a live-use or portability qualification.

## 11. Public lifecycle and read models (slice 5 candidate)

All commands use standard `command.invoke`, core-resolved caller identity and the SDK live invocation proof;
there is no raw-state write endpoint. Every mutation takes `op` and recorded `project`; existing work takes exact
`id`/`expect`. A generation token is not a physical execution lock or an assertion that an agent has stopped.

| Command | Additional arguments / authority |
|---|---|
| `tasking.create` | task.create; caller-chosen fresh id, current `submission`, `graph`, title, reviewer, optional owner/definition fields; target must be absent (`expect` absent or 0) |
| `tasking.edit` | task.manage; nonempty `changes`, reason; result-affecting edits require graph CAS and invalidate claim/candidate; reviewer-only transfer preserves them |
| `tasking.assign` | task.manage; owner (possibly null), reason; never an implicit grant or native stop |
| `tasking.claim` | task.work; open ready work assigned to caller or null, optional asserted binding |
| `tasking.release` | task.work; exact current generation/incarnation/binding; ownership remains |
| `tasking.reconcile` | task.work; `action:confirm`, exact old generation/incarnation; explicitly confirms a stale claim under a new token |
| `tasking.report` | task.work; compact report, current definition/generation/incarnation/binding, except explicitly labelled late evidence |
| `tasking.submit` | task.work; current claim/definition/basis and a new `report` or existing exact `report_id` candidate |
| `tasking.decide` | task.accept; exact definition/candidate, `action:accept` or `request_changes`, reason; explicit owner `override:true` only |
| `tasking.close` | task.manage; `action:cancel/reopen/revalidate/seal/supersede`; reason or seal/supersede reason_digest; supersede takes fresh `successor` payload and graph CAS and also requires task.create |

Before a new task authority epoch, bootstrap validates persisted full-task fields, versions/counters, current and
historical report/acceptance identities, claim/basis coupling, closure and same-project retained references, and
known full-node DAGs. Archived edges are verified on demand, never assumed empty because unavailable. Invalid
state fails visibly before new fencing metadata; raw protected get remains available without rewriting source.

`get` adds `derived` readiness, reconciliation attention, supersession and historical dependency warnings; these
are not transactions and never change accepted history. `list` accepts exact owner (null means unassigned), state
and boolean ready filters, adds the same projections and retains revision CAS, 64-row/byte bounds. `ready` means
structurally claim-ready open work, not a permission grant. An empty FILTERED page may have a continuation;
consume `next` before claiming all-clear. Unknown/missing archive evidence is reported, never inferred success.
Dedicated CLI/Pi wrappers, board presentation and wakeups are not implemented by slice 5.

## 12. CLI/Pi tool (slice 6 first delta)

`extensions/tasking_cli.py` is a bounded wrapper over existing native `vqro run tasking.<command>`; native CLI
owns platform endpoint selection and caller/host-context, not a second transport or identity resolver. It never
starts a core, mints op/submission identities, retries a write or infers acceptance. It requires explicit original
mutation op ids and preserves opaque CLI errors with inspection pointers. Decoded `ok` is not task success.
Standard terminal-marker/state-dir precedence remains native behavior. Supervision/bridge secrets are filtered.

`tasking_tools/index.mjs` is an explicitly loaded native Pi tool using public registration/exec only. Its list
read default is three rows if omitted, mutation inputs stay exact, aborted/oversized/invalid client output is
explicitly unavailable, and empty-page continuations remain visible. It never installs into a running session.
One shared asset inventory ships the Python helper, native Pi asset and command vocabulary; native Pi API-stub
checks do not qualify a live Pi session/runtime or another backend. See [tool usage](../../extensions/tasking.md).
The board below is slice 6's next delta; private team and harness preparation remain in progress. Standard full
is required for this native asset/packaging change; separate pre-live interference MUST NOT execute before lead clearance.

## 13. Workspace-readable board (slice 6)

`tasking.open {project?,owner?,state?,ready?,after?,revision?}` opens the owned generic panel. Published derived
content is not task authority or undo history. Public commands register before autonomous view contributions;
board import/publication failure is isolated from CRUD/recovery. Optional list_detail is scoped, with ordinary
rows and exact-version `tasking.inspect {id,expect}` popup fallback for other clients. Missing/changed state
never offers stale inspector actions. Canonical JSON is segmented below client text limits, not silently clipped.

One shared bounded publication labels filters, snapshot revision and continuation. At most eight records and a
strict byte envelope are shown; enrichment cuts resume at the last consumed key. Empty/stale pages are not
all-clear. Parent/prerequisite ids, exact manifests/report/candidate/acceptance/history and declared native refs
stay distinct. Historical dependency warnings do not undo acceptance, and native state cannot accept a task.

Explicit UI claim/release/reconcile, submit-existing-report and accept-exact-candidate actions carry rendered CAS,
claim tokens and stable original ops. They use the same caller/grant checks as CLI; no owner override, implicit
assignment, report synthesis, process stop or retry. Original op handles are displayed; deliberate new intents
following recorded refusal use CLI/Pi. Reasoned management/recovery and new evidence stay explicit CLI/Pi calls.
This is generic public panel content, not a new client/task screen or a second authority.

## 14. Private team/recovery trial (slice 6)

`scripts/probes/tasking_team.py --core <binary> --repo <checkout> --out <new-private-root>` runs functional
checks only. No defaults, model, real session or separate timing/scale measurement. Five supervised fake endpoints
represent coordinator/worker/reviewer and three recovery conditions. Worker invokes the REAL Pi task asset through
a fake public-API exec shell; native Pi model/session/runtime certification is not claimed.

The coordinator creates/assigns three claims and sends ONE explicit notice containing task id/revision/reason.
Paused admission holds it while the worker discovers work by query. A deliberate native reply loss preserves
unknown; runtime completion does not submit/accept. After private core restart there is still exactly one native
input. Artifacts present require inspection/explicit reconciliation and exact submission; absence requires a
reasoned transfer/new claim; uncertain prior activity retains the accountable old claim rather than takeover.

A separate reviewer accepts the exact worker artifact and submits a clearly FAKE functional review; coordinator
explicitly accepts that exact review. This is not independent code-review evidence. The integration task also
requires a held pre-live safety task, so both its readiness AND actual claim remain blocked. The board exposes
that unknown/unrun work; empty inbox is never clearance. Receipt/notice cuts, exact acceptance digests and command
trace are historical evidence, not a second maintained status queue. Observed duplicate status-ledger writes are
zero; a historical baseline/improvement comparison has NOT been measured.
