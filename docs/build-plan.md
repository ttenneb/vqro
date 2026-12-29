# Build plan

## Workspace save path, F2 diagnostic stage correction (2026-12-29, targeted-green)

The four F2 commits restack onto main064a0a79e without conflicts; all range-diff entries are unchanged.
The abandonment diagnostic now parks the history publisher, not the later main replacement. Its two-second
wait and active/persist assertions are unchanged. A per-store cfg(test) hook reuses the existing history fault
publisher; no production API, writer ownership, durability or admission behavior changes. A deterministic
contract control fails with the old main injection and passes only for history-before-main ordering. Expected
RED and all37 commit controls passed with zero warnings/valid clocks; GREEN actually recompiled the changed
same-checkout source, with executable/source mtime and hash checks. Final new-pin full chain, real older-binary,
exact quick and protected rev-f2 re-check remain required; this is not an install receipt.

## Workspace save path, protected F2 P2: hard-capacity compaction (2026-12-28, light fix-forward)

Original b061803e completed full Rust 2,425 passing/52 existing ignores, zero warnings, actual older-binary
rollback and exact quick 9/9 with no skips. Fresh protected review found one P2: failed maintenance could wedge
all later explicit saves at hard log capacity and leave an over-limit provisional suffix that loses undo on restart.
The sealed original offer is blocked. The fix-forward checks capacity before writing and atomically compacts
only the old committed retained prefix before an otherwise over-limit append. It reads the existing owned prefix,
not candidate retention (which can already evict an old undo). Capacity failures keep the old watermark and reject
cleanly, including after a sidecar rename; a later explicit action retries after storage recovers. Existing post-commit
maintenance stays best-effort; raw/orphan rules, history/admission bounds and exact transaction outcomes stay.

Three deterministic private controls cover record/byte failure sequences through hard capacity, no oversized
append, restart undo, explicit same-process recovery, failed main publication retaining all old undo, and an
uncertain compaction rename. New-tip targeted/full/real-old/exact-quick and protected re-check remain pending.

## Workspace save path, F2(c): one physical owner (2026-12-28, light candidate)

The existing persistence lane now owns workspace/operational physical writes through one worker: one waiting
durable slot precedes the newest pending deferred snapshot. Pure candidate validation stays outside that owner
and the core mutex. Actual publication, including unconfirmed replacement, supersedes covered pending snapshots;
a clean failure keeps uncovered deferred state. Operational files keep their existing formats and do not cover
workspace state. Only the one active persistence job can remain ahead; no active filesystem operation is preempted.
Late state leases/obsolete snapshots end before completion receipts. Physical panics retain fail-closed/no-replay
behavior, and measured filesystem spans return to existing diagnostics. Identity/token and recorder lanes stay
separate; there is no new wire API or user admission budget.

A shared raw-backup preflight fixes singleton/grouped rejection parity without weakening the old regression.
Deterministic parity, owner-ordering/coverage/operational-sharing/timing and held-writer validation controls are
added; existing responsiveness/shutdown/poison/fence tests remain. All-targets sources compile without warnings.
Runtime qualification, one exact final quick and fresh protected review are pending before an offer.

## Workspace save path, F2(b): separate undo log (2026-12-28, Rust-green)

Workspace replacements keep `history: []` beside a generation/committed-through descriptor. One store-local
serialization path appends/syncs retained history before the main atomic replacement, the sole adoption point.
Bounded recovery keeps healthy entries through bad/missing/gapped history, reports the undo boundary and preserves
raw evidence. Legacy migration waits for the first save and backs up its raw source; rollback/roll-forward never
reuses or rewrites an orphan generation. Compaction is periodic and post-commit; its failure cannot change an
already committed transaction. In-memory history remains500/8MiB. An isolated append can add a sync; this reduces
encoded bytes, not a promised per-save fsync latency. The deferred thread remains separate until F2(c).

Public format/recovery/rollback and private history fault controls are in place. A public fixture visibility error
was corrected through existing server/writer/RPC primitives, without exposing Core internals. The first heavy run
stopped at a raw-backup error-shape regression; the unchanged test passed after restoring its exact rejected data.
Corrected b passed store28, focused59, full Rust2,418 (52 existing ignored), zero warnings and valid clocks. The
saved REAL older-binary rollback passed with entries intact, empty old initial undo, distinct roll-forward generation,
exact raw backup and byte-identical orphan. Final quick and protected review remain required before an offer.

## Workspace save path, F2(a): durable groups (2026-12-28, Rust-green)

Ready durable workspace requests now stage FIFO against one private candidate and share its final replacement.
Validation failures keep their own rejection and do not allocate an adopted id. Namespace/authority/default-undo
preparation sees that candidate, not the pre-group public store. Per-member captured values and namespace routing
preserve entries-event/receipt identity after one adoption. Runtime hooks, deferred/operational work and control
headroom remain boundaries; queue/byte/fairness limits and cancellation-independent ownership are unchanged.
Physical I/O timings remain measured at the writer; `group` labels the shared barrier in slow-commit diagnostics.
History format and the separate deferred writer are intentionally unchanged until F2(b)/(c).

Five public private-fixture controls cover N-ready→one replacement, validation/IDs/intermediate events, exact
clean/renamed outcomes, candidate default undo and hook/FIFO boundaries. They also run unchanged against the
pre-F2 base for RED evidence; corrected RED-v3 is accepted. Six group-only unit controls add held-barrier
cancellation/retirement/shutdown, retained admission, late state fencing, control fairness and deferred/operational
boundaries, with notifications rather than sleeps. A duplicate queue helper was removed; all-targets checking,
30 targeted commit tests,21 off-lock controls and full Rust (2,406 passing,52 already ignored) pass without warnings.
The owned run's suspend clock is valid. This is not final quick/protected-review clearance.

## Durable host launch stamps and running-image identity (2026-12-27, light candidate)

F4 adds an optional exact terminal launch principal to IdentityRecord and binds it in F1's ordered candidate
before replacement. Rehydration restores that record only to its exact terminal identity; old/unstamped rows
remain unknown and agent principals remain absent. The fresh spawn's initial-null, principal-only stamp and
bridge publications remain distinct. New control sources cover actual VQRO_PRINCIPAL dispatch, restart,
incarnation replacement, legacy absence and clean/post-rename durability boundaries.

The running image SHA-256 is captured once on a background boot worker, outside the core startup/RPC critical
path and mutex. Hello and snapshots omit build until known; absent/failed image identity is unknown, not a
match. Extension releases use one bounded five-second same-connection metadata wait before comparing the
known digest with the qualified binary baseline; workspace CAS and in-operation restart/no-replay guards
remain. Epoch is cursor/effect scope, not authority. The first synchronous-hash candidate exposed a startup
regression: all15 commit_off_lock fixtures exceeded their existing2s startup wait. A bounded debug/release
measurement isolated the new cost (about1.96s cold debug constructor versus0.24ms cached;1.64ms release on
the diagnostic images). The worker fix leaves every existing fixture timeout/latency budget unchanged and adds
held-hash responsive/absent-to-known and release absolute-budget controls. Targeted/full/quick qualification
and protected review are required on the corrected pin before offer.

## Off-lock resource identity and runtime credential writer (2026-12-27, candidate)

Resource ids, cached identity reservations, observation bindings and runtime credential rotations/revocations
use one bounded ordered writer, following the workspace committer's prepare/write/adopt and cancellation-independent
receipt pattern. Queued candidates coalesce without dropping allocation high-water or retirement evidence;
filesystem encoding/replacement/flushes run off the global core mutex. New ids remain unpublished until actual
replacement, clean failures retain pending observed facts, and post-rename candidates are adopted and explicitly
unconfirmed. Publication revalidates provider source/generation; dispatched writers retain the state lock through
shutdown. Existing principal-only launch stamp events remain distinct from bridge metadata. Identity diagnostics
now carry off-thread write timings separately from lock hold/wait. The ordered RPC dispatcher stays awaited
inline but is boxed, preventing its enlarged temporary frame from being retained by every idle provider connection;
allocation and task-frame evidence is in `research/core-identity-off-lock-memory.md`. The added identity/token two-second writer
regressions use wall-clock RPC budgets; crash-boundary, cancellation/coalescing, stale-source and late-writer
state-lock tests cover the new lane. Registered health is now published only after adoption, with retirement
fencing. Native effects selected during known pending registration wait off-lock within their original deadline,
then dispatch once; failed/retired/expired registration dispatches nothing. Accepted metadata is consumed before
that first dispatch so queued transport loss wins. A bounded native FIFO-consumption acknowledgement prevents earlier startup inventory from retiring a
later creation. The smaller publication-only fix passed its health test but failed the independent inventory-order
test; details and RED/GREEN evidence are in `research/core-identity-native-order.md`. No native command or wire
admission policy was added. Protected review and release qualification remain separate from these tests.

## Typed partial launch setup evidence (2026-12-21, candidate)

Diagnostics-only follow-up27 preserves a closed setup substep/category in partial result/progress metadata,
including the original restart-record conflict rather than only the shared guard's synthetic unavailable.
The existing short notice and all setup, reservation, write, retry, cancellation and no-replay behavior remain
unchanged. A single unthresholded best-effort launch.result observation uses the existing bounded emitter and
existing log enums, so a sub-second failure still points to its qualified attempt; exact substep/category is
result/Details data, not a new core vocabulary. RED controls include the real adopter-wins restore-record CAS
interleaving, all categories, cancellation, uncertain ACK and unknown-exception inverses, failed/absent logging,
and zero promotion or repeated effects. CAS promotion stays deferred until an actual occurrence supplies proof.
## Close confirmation declarations and diagnostic bridge hide (2026-12-21, candidate)

Tab/pane close confirmations now have declared panel views; the same omission is repaired in move pickers,
collection controls, entry inspection, launch-placement recovery, restore conflicts and plugin settings.
Known bridge-terminal close is presentation-only, including explicit stop flags; Stop agent remains separate.
Confirmations default to Cancel in both clients; tab labels match singular/plural program counts.
A human-invoked agent-ID helper discovers its bridge references read-only, then uses guarded keep-only closes
(tab close for bridge-only tabs, pane close inside mixed tabs). A source-wide static popup-declaration
contract checks actual contribution/set paths, aliases and dynamic prefixes, including untested new popups.
Declaration patterns must cover emitted patterns; unresolved popup objects fail rather than disappear from the scan.
Nested Stack subtrees cannot be promoted into workaround tab-close targets. Real-core PTY regressions click Stop/Keep for ordinary
tab/pane confirmations in both clients and prove a Pi bridge/fake native survives diagnostic-view close.
See `research/relay-111-bridge-tab-close.md` for introducing/client-history evidence, the full popup audit and
verification boundaries. No installation or release gate is part of this task.

## Owner reopens a closed saved Pi pane (2026-12-21, candidate)

The stopped r276 retained its restore record but had no resource, host, pane or layout placement. Direct
pi.restore plus a new pane recovered history but produced an adopted record without a future configuration
or confirmed Unpause attempt. The owner-only Reopen command instead confirms with Cancel selected, fences
the original record version in the protected restore domain, atomically creates a paused view and new tab
through the existing placement helper with workspace preconditions, then reuses the native restore/binding
driver. Canonical paused declarations and pre-dispatch placement avoid Agents' declaration/pruning races
without weakening version checks. A fresh managed worker receives only acknowledged intent data, not the
owner invocation; native parameter construction is fenced to the confirmed settings version. Unconfirmed
previews are replaceable/expiring UI state, never expiring native claims. This preserves configuration/account
observation/testing, gives normal confirmed Unpause, and never replays input. Existing attempts and unknown
ACKs are not reset by new epochs, changed records or presentation supersession. The shared binding follower
now verifies authoritative record/view pairs and fences the view version when adopting a real retarget;
delayed old entry events cannot downgrade a just-acknowledged descriptor. This also protects existing normal
restore flows under that interleaving (`research/relay-112-reopen-follow-binding.md`). Matching managed session/file
holders refuse; outside copies must be quit, not inferred absent from inventory. RED-first owner/race/unknown
ACK tests and a private actual-SDK/real-Pi check qualify this separately from ordinary live Restart.

## Oversized Pi record activity and status item (2026-12-21, candidate)

Unknown native activity no longer becomes coarse working: Pi publishes the existing nullable status, and the
sidebar uses the same v0 agent activity as its pane. Prefix-only oversized-record projection preserves known
small fields and bounded message/tool beginnings without reading the suffix or raising transport limits.
Recognized content retains run/compaction evidence until real native settlement; unknown/response loss stays
conservative. A bounded coalesced get_state restores activity separately from stats. Size notices are one
collapsed status item, never essential or a trailing warning; tool rows retain a size badge and repeated native
tool messages do not duplicate completed calls. Targeted Rust/Python tests and a private real-core fake-Pi
aggregate/tool-result run cover the repair. The authorized r298 read and all boundaries are documented in
`research/relay-114-oversized-record-status.md`. No release gate, live restart or installation is part of this task.

## Restart UI-envelope compatibility (2026-12-21, candidate)

Relay108's real r276 refusal was a UI layout envelope reaching protected exact semantic fields, before native
admission; not a changed-model, queue, account-picker or immutable-session mismatch. The public Coordination
notice boundary now opts into the existing validated `command_payload` helper; protected exact validators,
core-stamped authority, guard and uncertainty/no-replay fences remain unchanged. Audit siblings notice launch,
list, arm and settled share that fix; Accounts continuation confirmation uses the same already-imported helper.
Real SDK encoding/injection with sanitized r276 shape reproduces popup/confirm refusal; bare RPC control proves
why prior no-layout owner smoke evidence missed it. Known refusal headlines are plain; confirm Details keep
short safety and alias/unplaced/custom-launcher disclosures instead of protocol internals. The private upgrade
qualification must drive actual extension SDKs with TUI-shaped context.layout, not only call fake handlers.
See `research/relay-108-restart-ui-envelope.md`; no live r276 action is part of this work.

## Load-aware native harness observation (2026-12-21, candidate)

Pi prompt latency now observes reply/facts/panel events under one 15-second sample deadline using the existing
private SandboxClient, instead of renewing a five-second timeout per socket read. The five-second framework
latency budget remains explicit for each observation; only the measured overlap with the matching fake Pi
receive-to-emit interval is excluded. Early admission never subtracts future native work or becomes negative.
Codex's controlled late launch keeps its 25-second command budget. Its later resource-event observation has
one separate deadline of the same duration, including a nonblocking FIFO release; unrelated events never
renew it. The receipt distinguishes late registration from setup within the original launch deadline.
RED controls reproduce both old guards with injected private-socket delays; slow native work/registration
passes within the new bounds, while native hangs, unrelated-event noise and actual framework latency still
fail. Successful synthetic peers now have fixture-only scheduling headroom (Pi five-second observation /
two-second framework bounds; Codex two-second observation), while deliberate framework-failure and hang
controls keep their tight explicit budgets. Native-overlap arithmetic remains checked independently of that
headroom. Twenty consecutive repetitions pass; the production 15/5/25-second limits are unchanged. No model,
backend, live state or release gate is used by these controls.

## Shared target checkout provenance (2026-12-21, candidate)

The existing gate build step records the canonical absolute checkout and HEAD in a small target-local marker.
A missing, corrupt or different-checkout marker triggers package-scoped cleaning of all workspace members
before building. A short internal mutex serializes only the guard's marker read, package cleans and write.
Whole-gate exclusion deliberately relies on callers' external gate-slot + `flock <target>.lock` wrapper:
a direct unwrapped `check.sh` run is only prepare-safe, not artifact-use-safe. There is no internal whole-gate
lock, detached collection owner or added recovery supervisor. The existing no-leftover step still reports
survivors and kills only scoped ones. Same-checkout builds remain warm even when HEAD
changes; HEAD is diagnostic, not a cold-build policy. Failed cleaning or marker publication fails the build
step rather than trusting ambiguous artifacts. RED-first tests use fake Cargo and private targets to exercise
the actual build function, workspace-member selection, warm builds and safe defaults. A real Cargo regression
uses two worktrees of a tiny dependency-free workspace and deliberately older second-checkout sources. It
reproduces stale debug/release main and bridge outputs without the guard, then verifies both rebuild after it.
That control found package-scoped cleaning leaves release outputs unless `--release` is explicit; both profiles
are now cleaned for every workspace member on a checkout switch. No vqro build or gate/install run.

## Explicit idle Pi account choice (2026-12-21, candidate)

Single native-guarded Pi confirmations can select a registered subscription alias of the current base provider,
then one live owner **Restart with account X** action preserves current model/API/thinking and exact session/pane.
The source account is not overwritten as evidence; target expectations are separately journaled for readback,
launcher-loss Finish and future restore. Unverified source credentials still refuse. No shared/API-key target,
cross-provider/model change, other runtime or bulk account selection is implied; no input/new turn is replayed.
Ordinary/manual/error-account restart producers share one physical-source claim/dispatch CAS. Claim precedes
notice authorization; unknown ACK sends nothing. Existing positive-exit/unused-slot error recovery remains fenced.
RED tests precede implementation; targeted/native qualification and independent review are still required.

## Agent model settings labels from existing facts (#174 option 1, 2026-12-21, candidate)

Settings uses short **Can select**, **Next turn**, **Needs another account** and **Access unreported** labels;
only a positive native current-binding restriction produces the account badge. Such choices are read-only,
removed from selects and refused by direct/stale `agents.configure` before native invocation. Explicit config without a
model declaration shows **Model catalogue not reported** (including Claude), not an invented catalogue. Current-only
values and exact omission counts remain; source explanations and metadata-only deduplicated reference counts move
to collapsed Details. No full-registry seam, inferred restart requirement, probe, launch or new account action.
RED-first tests cover labels, controller refusal, context/identity unknowns and other native settings. Review and
exact dual-profile-clean quick precede offer; no installation or live effects in this stream.

## Keep Pi conversation through private UI churn (2026-12-20, candidate)

Fire-and-forget status/widget/title/editor publications previously minted fresh private `_ui` entities and
shared the conversation FIFO, eventually pruning every message/tool while idle. Native UI now replaces
natural keys within a separate 64-entity / 64-KiB budget and cannot evict conversation; conversation/native
controls reclaim optional UI space first. Shared bounds do not grow. Review found that a natural key's prefix
could exceed the journal's complete 128-byte ID limit; longer keys now use fixed-size identifiers in a disjoint
namespace, with byte-boundary, multibyte and non-aliasing regressions. Canonical native keys stay unchanged.
The Python legacy path does not retain these methods as requests and has no equivalent item-journal eviction path.

The pane distinguishes a clean current snapshot from complete control inventory. Lost inventory still fences
native controls but cannot hide exact current delivery placement. Plain omission/update/empty-history notices
replace the perpetual reconstruction warning; **Refresh history** requests only a new reported snapshot,
keeps labelled retained content until a valid cut, and never replays input. Already-pruned history requires
restoring the saved session; startup's bounded matching-file loader is covered by a private fixture. A static
Pi fallback no longer claims the bridge is reconnecting: workspace entry reads are not live-content probes.
REDs cover pinned old/current producers, same/distinct UI keys, byte pressure, delivery matching with lost
inventory, stale/pending/invalid fences, refresh callbacks/partial cuts, and truthful fallback guidance.
QUICK, secondary adapter review and merge FULL precede integration; no live restart is performed here.

## Bound sender display names (2026-12-19, candidate)

Pi, Codex and shared Claude input framing use a short sender name from the unique launcher-bound agent's public
resource facts (top-level principal, then agent-facts principal, then evidenced tool principal), never a hello
label or caller classification. Stable resource ids keep duplicate names and look-alikes distinguishable.
Unbound/ambiguous/unavailable senders and inbox-record assertions are plainly unverified; display-only escapes
use the pinned Unicode profile in both languages without changing the canonical name or metadata. The receiving model keeps its native
user role; owner input remains byte-exact. Raw identity and claims remain in receipt/message metadata, reachable
under collapsed Sender details in the agent pane. The pane uses the same binding join and no longer displays raw
principal or claimed-agent fallbacks as names. Old native history is not rewritten or parsed. RED-first tests cover
name lookup, spoof/ambiguity refusal, all three framing paths, retained metadata, fallback rendering and the updated
content-origin conformance contract. Adapter-class review and the merge FULL gate precede installation.

D16: build vqro itself, smallest complete and usable first. The north star: an agent can substantially modify its own
workspace through reliable public primitives, without changing the host or endangering underlying processes.

## Rust Stack client (2026-12-20, candidate)

The Rust client renders real clipped ordinary child views using shared Stack allocation, with local outer scroll,
whole-row resize previews, qualified occurrence navigation and window-local adaptive presentation. Draft/unknown
input ownership is separate from disposable painting; removed identities are copy-only. Per-occurrence monotonic
presentation fences stop queued native input before controlled hiding, and terminal size qualification requires
an explicit dispatched resize-request result plus paint. Refused/unknown outcomes pause input; no new native-size
acknowledgement is introduced. Independent source-review corrections
and deterministic renderer/input regressions are recorded in `docs/research/stack-tui.md`. Clean-pin quick and
re-review remain pending; joined two-window/stress/restore/visual qualification is separate. Not installed.

## Agent pane diagnostics on demand (2026-12-19, candidate)

The agent pane no longer pins delivery-capability diagnostics or usage-sample provenance beside the composer.
Both remain available in the existing pane-options (⚙) popup, including unknown declaration fields, usage source,
observation time/age and the warning that usage is not activity. Reported token/context/cost facts stay in the
existing compact footer. All clients receive the same extension-authored content; no capabilities, input modes,
receipts or delivery semantics change. RED-first fake-core tests cover default omission, popup reachability,
unknown/zero samples and unchanged activity indicators; opening details invokes no native operation.

## Queue-first agent submissions (2026-12-19, candidate)

The agents extension owns a bounded live delivery ledger, separate from native queues. Message-box Enter clears
opted-in composers immediately; late exact evidence settles the same visible entry, never a restored draft or
an automatic retry. Failed/unknown sends have explicit Retry/Edit; changed delivery choices require new consent.
Each client keeps individually addressed, bounded pre-admission recovery copies, protects newer drafts and
retires removed input identities. Settled rows scroll; a small unresolved presentation cannot displace the
composer's minimum box/controls. Ordinary restart discloses the missing send history, without an outbox/replay.
Binding, byte-growth, popup declaration, text-action/lifetime, two-reply-order and short-pane regressions were
added after independent source review. Re-review added stale-action evidence preservation, actual popup Edit
identity/keyboard focus, Pi prompt-command pre-write rejection and operation retention after failed new_session
readback. Exact-bound wrapper trimming now reserves its warning/separators and preserves both history
disclosures plus the input. Targeted Python/OpenTUI/Rust regressions and the real private admission probe pass;
final clean-pin QUICK and narrow re-review remain pending. Pi, Codex and Claude now return after bounded native writer admission, retaining their
existing guards, late receipts and actual write-boundary expiry/uncertainty. Native acknowledgement no longer
sets the compose reply boundary. Details: `docs/research/send-queue-first.md`. Not installed by this change.

## Easy tab groups (2026-12-19, candidate)

Pane menu/`panes.make_group` wraps only the selected leaf, keeping its view/focus and spawning nothing.
The group-local **+** / `tabs.new_in_group` actions forward a frozen layout/path/version through the
shared placement helper to existing available shell/agent launchers. `tabs.move_to_group` lists nested
groups with tab/pane breadcrumbs, disables the current/descendant groups, and reuses workspace-move
validation, root wrapping and the startup recovery view. Same-layout source/destination objects are
resolved before removal, then activated at their resulting paths; cross-layout moves remain one multi-key
transaction. Both versions are fenced and easy-group moves never retry stale paths. Existing workspace
move compatibility is retained. No core/client capability or cross-group drag is added.
RED-first extension tests cover create/launch forwarding, shifted paths, whole groups, recovery, one-CAS
moves and shared-picker/stale/unknown outcomes; the private workspace E2E checks actual Undo/attribution.
Usage and checked examples: `docs/recipes/easy-tab-groups.md`. Not installed by this change.

## Native phase labels (2026-12-21, relay-96 producer candidate)

The tool summary now says **Tool Use**, retaining existing view settings, row ids and commands. Native running
state plus the latest nonfinal thinking/reply or running tool marks the corresponding visible row with
`spinner: true`: the collapsed summary in Summary, the step in Show, or the reply/turn heading while Writing.
Unknown/hidden phases retain activity on the existing turn heading without naming a guessed phase. Active rows
explicitly use `plain`; finished thinking/tool rows use `dim`, independently of client spinner rendering.
The separate Working row and its reordering helper are removed. Positive runtime/request waits say Waiting
without motion; unavailable/incomplete state alone never earns that label. Active rows have no compact/omit variant and remain ordinary,
non-safety context, with an existing-heading fallback when byte bounds omit the phase row. A small-Stack
input regression uses the actual working producer output to verify activity does not gate composing.
RED-first native-state tests cover idle, thinking, tools, writing, waiting, completion, scope, hidden phases and
byte bounds. Producer tests, relay-107 view-mode preservation, omit regressions and private real-core publication
of all six states in ordinary/stack Show/Summary pass. Shared producer fixtures and upgrade E2E label checks are
updated; no client implementation is changed. Native visual approval and release gates remain with the owners.

## Working at the conversation end (2026-12-18, superseded by relay-96)

The transcript publishes one semantic-style `Working` spinner row after the newest output and supplemental
work/notices, above the rendered pinned composer. Turn headers no longer carry activity. Its turn-scoped id
stays fixed as output grows; it remains an ordinary unpinned selectable row for End/follow, scrolling and reveal.
Native/legacy activity and scoped-child/user-wait rules are unchanged; ending a turn removes only this row.
RED-first projection/publication regressions cover placement and lifecycle; Rust model and OpenTUI tests cover
follow, manual scroll and reveal, and the text client checks static placement above input. No TUI rendering changes.

## Compact Settings and three public extension names (2026-12-15, candidate)

Settings keeps its page tabs above a compact header/search/count and Show/Kind/Category/Sort dropdowns.
The list shows one core-projected ID and status; selected detail shows purpose, “When off”, explicit actions
and current warnings, with technical sections initially closed under More. Existing `f` reaches each facet,
`s` cycles sorts and `/` filters; no function-key shortcuts or popup binding policy is added. Generic TUI and
OpenTUI hints, nested detail badges and first-show `sorts[].default` are documented in the protocol; text/older
clients retain ordinary controls and readable rows. RED-first layout tests include tabs and narrow stacking.
More and its technical sections demand-load through the existing lazy-children primitive, with eight loaded
sections and a 512 KiB catalogue budget; older/text clients open complete selected-extension detail popups.
Capacity refusals publish explicit closed state. No nested composition or core limit changes are required.
The defaults index chooses only `tier1` → `terminal-agents`, `coord` → `coordination`, and `restore` →
`shell-restore`, over unchanged backings. Fresh defaults apply atomically; upgrades show guidance and use the
existing explicit migration CLI with `--bundled`, preview digest, backup and one undoable transaction.
Compatibility manifests and both command spellings remain; private RPC tests preserve legacy clients,
keymaps and document values through apply/undo. No folders, native assets, seals, receipts, protected owners
or live state are changed. Private real-TUI rendering and final quick/full gates precede offering this candidate.

## Steady Working indicator and client-local spinners (2026-12-14, candidate)

The optional `spinner` row/badge hint animates in the Rust TUI and OpenTUI using each client's own
100 ms tick, only while a painted glyph is visible; older clients retain the static text. No per-frame
publication or transaction is sent. The agent transcript uses native foreground state for one steady
`Working` turn header through thinking, tools and writing, removes empty reply placeholders, and drops
the hint when the turn ends. User/operation waits (`requires_action`, blocked availability or pending
requests) do not spin; scoped child transcripts use only their own confirmed activity, never the parent's.
Legacy status/final flags are fallbacks only when native state is absent.
Both clients' notices distinguish changed `layout/*` keys from other workspace writes, say “elsewhere”
without guessing another window, and use an extension's manifest label only with explicit extension attribution.
Author/transaction ids stay hidden; this window's exact own connection stays silent.
RED-first regressions cover animation, visibility/idle timers, static fallback, active/ended turns and notices.
Protocol addition: `spec/core-protocol.md`; nothing installed, independent contract review remains separate.

## Restored Pi displayed extension messages (2026-12-14, candidate)

Pi's bounded restored tail now includes parent-chain `custom_message` records only when `display` is
boolean true. They share existing count/byte/entity bounds, render as dim notices with Pi's default
`[customType]` label and text-only content, and never inflate the earlier-standard-message omission count.
Fixtures cover strict filtering, abandoned branches, order, compaction and bounds. A separately approved
live-path follow-up also suppresses custom records unless display is boolean true, before text/details enter
items or transcript; displayed live messages keep their existing presentation. Native extension renderers
remain outside this change. See `research/pi-resume-history-tail.md`.
Nothing installed; risky-bridge review and the parent's merge gate remain separate.

## Deferred view-state transactions (2026-12-14, candidate)

`workspace.apply` accepts explicit `durability: "deferred"` without changing validation, audit, history or undo.
Adoption/publication no longer waits for fsync; one background writer uses the existing fully durable atomic
replacement, coalesces pending snapshots and fences stale writes behind newer durable commits. Shutdown flushes;
background failures emit client warnings without retry. Default durability and all structural mutations remain
durable. Private tests cover blocked file sync, kill/reload, ordering, coalescing, state-lock lifetime, undo,
invalid options and receipts. Bundled navigation-only call sites and SDK forwarding are qualified separately
from the protected core/store change; nothing installed.

## Herdr spawn-size wire fix (2026-12-08, candidate)

The adapter sends native `terminal.run.size` instead of ignored flat cols/rows. An actual private
HC0.1.21/provider regression measures120x40 at the child's birth before any attach/resize, and preserves
configured73x19 when geometry is omitted (RED before fix; both controls PASS after). Native history places
nested size at HC0.1.18; no flat-field compatibility alias was found. Exact quick, independent risky-adapter
review and the lead's full merge gate remain separate; nothing installed. The cleanup follow-up removes
bare-PID signals: ordinary fixtures retain a foreground HC Child, while the actual-autostart case observes
bounded CLI/proxy exit and endpoint loss without test signals. Seven non-copy native tests and the mock
negative control pass; stronger detached-daemon custody remains testing-lead follow-up193. See `research/herdr-spawn-size.md`.

## Panel row reveal and column actions (2026-12-07, candidate)

Rust TUI and OpenTUI accept `client.panel reveal` for rows in shown panels and `popup.reveal` reply
hints for newly opened popups, including late view publication. Reveal opens ancestors, selects and scrolls,
reporting any page/filter/facet changes. Optional `column_actions` cells run ordinary commands or mouse menus;
Rust covers group-local tables too, while OpenTUI retains their readable tree fallback. Unit tests cover
collapsed/folded ancestors, colon ids, popup wire replies, unknown/hidden targets, detail panes, combined
filter/facet obstructions on parent targets and cell bounds. Narrowing is rechecked as a conjunction against the
target itself, so different matching descendants cannot make a known group look unknown.
The protocol addition is documented in `spec/core-protocol.md`; real live cross-table content is qualified separately.

## Codex saved-login registration picker (candidate)

Accounts can explicitly list saved logins on a human-selected managed Codex host/setup, show only native
session/workspace IDs and active status, and register a human-named reference in one registry transaction.
Host/epoch/capability identity and the selected native row are revalidated; stale choices and conflicts refuse.
Native sign-in warns about external clients and requires an explicit saved-login refresh afterwards. No automatic
login-success detector, credential switch, prompt or retry is added. Fake controls cover the UI-to-registry flow;
exact quick/Windows, primary delta and secondary review remain separate qualification. Real native saved-login,
auth and billing interoperability is unverified. See `../extensions/accounts.md`.

## RPC setup-testing follow-up (2026-11-23, candidate)

The default isolated Pi launcher negotiates one installed testing-plugin bridge field using bounded help discovery.
Rust and legacy bridges admit only that plugin plus its derived skill; their native filters add exactly the two
managed testing selectors. A native command/skill inventory, not argv, establishes a per-launch loading fact.
Scoped status can clear only that launch's RPC caveat; global and older/unconfirmed launch coverage stays visibly
unverified. Model-free controls exercise real hooks and finish refusal through the actual Rust bridge, plus optional
read-only startup against actual Pi. No model work, launch replay or inbox change is introduced. Review/replay and
installation qualification are separate; existing HC environment passthrough is a reported, deferred finding.

## Opt-in setup completion evidence (2026-11-23)

Versioned recursive setup identity and observed generations bind recorded Unit evidence before/after a run.
The default-off `doc/settings/testing.require_unit` policy exposes status, explicit Integration skips and current
workspace-owner Unit exceptions; live Testing notices/settings pages disclose missing/stale/failed evidence and
coverage gaps. Setup JSON, agent summaries and Settings distinguish the changed-extension gap list from the
complete enabled installed no-tests total; legacy receipts are derived or explicitly unknown, never assumed zero.
This is disclosure only, not another finish gate. No Pi runtime veto or universal prose enforcement is claimed. Integration/Performance receipts
carry the same setup binding without changing their measurement rules. See `tests/test_testing_setup.py`.

## Claude Code route-1 vertical slice (2026-11-23, qualification in progress)

The backend-owned headless bridge and separate `claude-code` launcher use public stream/control and existing
agent UI primitives. Conversation/tool projection, bounded consent forms, interrupt and final item-tail handling
have synthetic wire coverage; `claude_launcher_e2e.py` also uses the existing private real-core/backend harness
with a synthetic native peer. These are not real CLI/model/account qualifications. Native queue remains unknown;
the vqro input ledger and complete per-process native background level are explicitly separate witnesses.
See `research/claude-code-route1.md`. The subsequent guarded account-restart slice now has private helper
preflight, one owned stop/observed-exit/resume/initialize path, generation fencing and explicit background-loss
handling under synthetic qualification. Its capability requires configured helper support. Observed-exit provenance,
ordered FIFO lifetime publication and complete owner-RPC deadline bounds are separately source/test qualified.
The children/tasks/plans slice now implements bounded native lifecycle/membership observations, isolated scoped
child items/consent, structured tool-output plans/native goal and qualified `stop_task` via `agent.object` cancel.
Child send/resume/close, plan writes and per-task pane affordance remain absent; no first-attach behaviour flags
or prompt emulation are introduced. This slice's current final gates and protected source/secondary acceptance
are still release requirements, not implied by its working-tree fixture coverage.

## Disposable setup performance checks (2026-11-22)

`test-perf` measures repeated startup, idle events/content/CPU/RSS, scenario interactions and publication sizes
in fresh private copies. Configurable defaults only warn, missing/non-finite samples fail, and overlapping noisy
comparisons remain unverified. The async command and CLI share the slice-2 sandbox; no core or SDK changes.

## Disposable installed-setup integration checks (2026-11-22)

`test-integration` adds audited private setup copies, startup/registration/recovery/lifetime smoke, event-driven
JSON scenarios and baseline/candidate comparisons. The in-app command starts an asynchronous CLI subprocess;
no candidate is applied live. Agent-profile loading remains a separate follow-up; rendering/performance are not covered.

## Installed-setup unit health report (2026-11-22)

The `test-unit` extension adds on-demand read-only health checks, an offline-capable CLI, scrubbed installed-test
runs, and bounded fingerprinted receipts; it makes no behavioural, rendering or performance claim.
See `extensions.md` (Checking your installed setup) and `tests/test_testing_unit.py`.

## Agents gear popup latency (2026-11-21)

Opening `agents.pane` uses event-fed facts rather than copying every live transcript via a workspace snapshot.
Cache misses still refresh; the bridge action keeps its fresh validation. Private 200-agent command-reply
median fell from 3617 ms to 0.92 ms; a 100 ms p95 benchmark bound and cache/action tests protect it.
Quick gate passed all eight stages in a shared slot. See `research/agents-gear-popup-latency.md` for scope and evidence.

## Explicit owner-unset recovery (2026-11-20)

Missing/invalid owner resolution no longer guesses the default: owner TUI connections get an unresolved core
marker with no effective known principal, plus visible persistent bootstrap/reconnect guidance in both clients.
Existing audited startup bootstrap stays. Public workspace.owner.bootstrap takes the principal explicitly and
initializes only while no valid owner exists at serialized prepare; normal candidate/adoption/CAS rules apply.
System audit, actual requester, no owner-u target and no connection retag are tested. Full gate/review receipts
belong in the owner-group handoff; see `research/owner-unset-recovery.md`.

## Generic explicit causality (2026-11-19; separate from C2 identity)

Bounded cause/correlation now pass unchanged through resource.invoke args/root metadata, provider effect.invoke,
SDK handlers and effect audits. Root fields persist in workspace/operational audits and their existing events;
operational traffic remains outside global undo. Qualified shape only: no reference lookup, provenance upgrade,
inferred links, deduplication or replay. Eight Rust and four Python focused cases pass, including unsupported-method
and control-character rejection plus the original C9
red/green trace and managed operational proof revalidation. Full-gate evidence is in the separate handoff;
see `research/generic-causality.md`. Experimental snapshots are not release acceptance.

## Agent-standard C2: connection-known principals and explicit representation (2026-11-19)

AS6 binds identity at hello from explicit launcher/TUI/extension/host context, with undeclared raw fallback and no
implicit owner for unknown clients. Labels cannot change it. Generic exact delegation rows and owner/config write
ownership are enforced against the connection actor (never a represented principal) at commit prepare, including
old/new grantors, deletes, reverts and queued revocations. Core-derived principal namespaces are not caller-assertable;
backend service startup scrubs supervision identity before it can reach ordinary user terminals.
Flat actual/actor/effective/initiator/label metadata reaches both SDKs; scoped callbacks preserve effective and
initiator separately without standing grants. Default u follows the effective principal; legacy free claims are
not backfilled. Startup owner bootstrap is audited system work, not owner-u history. Pi's launcher assigns each new
agent its own opaque principal. Core has no coordination-grants stand-in or agent policy.
Focused core, native-ledger, Python and real private pane/TUI tests pass; release-gate/current-main integration is
recorded in the C2 handoff. Breaking prototype upgrade: live proofs use `invocation`, not `on_behalf_of`; old
free claims are not backfilled into default u history. No-proof/no-target attribution takes no extra core lock.
See `research/connection-principals.md` for review regressions, upgrade notes and accepted separate follow-ups.

## Historical P2 prototype: principal / effect author / presser undo (2026-11-19; superseded by C2)

Per-call cooperative assertions are recorded alongside independent boot-scoped actual authors. Existing command
proofs retain original-principal context; native effect invokes expose it through both SDKs. Default u matches its
presser's effective principal across reconnects/restarts, with no human/agent filter. Raw/recovery stays ungated;
undeclared is visible and needs an explicit target for undo. A bounded additive grant query and enforced coordinated
stand-in demonstrate the future inbox/control boundary, not a security system or those modules themselves.
Private pane -> CLI -> TUI and fake native-ledger tests verify the seam. This is evidence, not a frozen standard:
`research/principal-undo.md` records limits, measurements, D24/UI consequences and the P1 history:false merge seam.

## Final project name and offline state-copy migration (2026-11-18)

D27 fixes the lowercase name **vqro** before publication: crate/binaries (`vqro`, `vqro-herdr`, `vqro-tmux`),
`VQRO_*` environment, `vqro.*` recovery commands, `doc/vqro/*`, default state/share/socket paths, badge and current
documentation. Python SDKs use `vqro_ext`, `vqro_provider*`, `vqro_display`, `vqro_views`, `Vqro`/`VqroError` and
`Extension.vqro`. Historical research and earlier decisions stay byte-identical; no runtime old-name aliases.

The stdlib migration utility copies offline state to a new, exclusive private destination, translates only known
references (including undo values), preserves transaction metadata and opaque identity/credential files, and leaves
the source intact. It refuses active source locks, collisions and symlinks; it skips transient endpoints/PIDs and
never contacts a backend. The parent owns installation and the human's one-time endpoint cutover.
Twelve focused regressions pass. An actual pre-rename build's generated state resumes five resource IDs and a
runtime credential on the new build; migrated undo restores new command names. An authorized read-only copy of
the daily state (82 entries, 253 transactions) passes, with identity/credential bytes preserved and both private
copies deleted. No live configuration was executed, and no live migration/install was performed.

## Final fuzz P2 / scoped launch hardening (2026-11-18)

Clean request-input EOF now drains already-read requests and local reply flush before connection cleanup; a real
write failure still has indeterminate delivery, never rollback/replay. Connection-owned commands leave on close,
TUI caches withdraw them, and live command metadata has a 1 MiB encoded bound. Explicit noninteger revert targets
reject before undo selection. Pi launch uses settings/source/host scoped reads and preserves observed results on
post-spawn lookup/UI failure, without retrying spawn. Native post-gap input delivery is documented per implementation,
not overpromised; vqro.shutdown is documented as implemented. Red/green details: `research/final-fuzz-p2.md`.

## Bridge P2 import/environment/idle hardening (2026-11-18)

Default Pi launch now uses an isolated Python interpreter and explicit installed launcher, never the project cwd
or injected `PYTHONPATH` for bridge imports. Configured host argv/environment remain literal. Pi/tools keep user
Python paths but not bridge modules or supervision/core configuration; only the terminal endpoint/marker remains.
Native asyncio exit notification, a blocking latest-frame fallback queue and journal-triggered/coalesced updates
remove idle polling while retaining immediate controls, EOF and bounded inherited-pipe cleanup. Reviewer-shaped
200-bridge idle measurement improved 114.3% of one core to 0.0% observed over 30 s; interpreter memory is unchanged.
Mechanism, red/green regressions, load sample and limits: `research/bridge-p2.md` and
`../extensions/pi_bridge/PROGRAM.md`. No native port, runtime restart or new core transport.

## Native herdr drift hardening (2026-11-17)

Found the soak's load-dependent loss: hc event DATA coalesces NDJSON records, while the adapter parsed one JSON
object per frame and silently dropped multi-record payloads (and credit). Bounded incremental decoding, consumed
per-frame credit and subscribe/missed sequence cutoffs now preserve every observation. A second generic ordering
fix prevents spawn completion from overwriting newer facts for an already-published identity.

Controlled red/green: 600 one-second shells previously left 543 phantom live rows and 100 already-pruned rows;
decoder-only immediate exits exposed 78 creation-reply rollbacks. The permanent real-hc full-gate regression runs
three 600-terminal waves, converges to native's 500 retained finished rows each time, preserves 1800 distinct ids,
then converges to 497 after explicit forget. Same provider generation throughout: no reconnect or polling workaround.
Mechanism, finite-window/sequence tests and limits: `research/herdr-drift.md`.

## Identity/connection/registry hardening (2026-11-17)

Implemented active-only indexed identities with a durable monotonic high-water mark, one durable replace per
inventory/sync chunk, and batched host credential expiry. Observed closures/replacements fence stale routes even
when retirement persistence fails; no ids are reused or effects replayed. The registry now admits 1024 providers
under a 4 MiB aggregate metadata budget and reclaims only empty disconnected runtime records, retaining source/
generation fencing without a historical-name table. Idle event subscribers release on peer close; live content
caches encoded byte charges and rejects different-author replacement. Only existing managed-lifetime proof reserves
an `ext:name` author; SDK/D24 compatibility uses genuine private token fixtures.

Before/after: 600-new-id core hold 1071→39 ms (43 ms on home btrfs); 10k idle Core RSS 16→127 MiB becomes 14.3→14.6 MiB.
A real SDK probe admits 600 runtime providers plus a backend, then 2000 completed lifetimes: 868759-byte snapshot 189 ms,
registration p99 16 ms, active Core RSS 88.7 MiB; registry aliases, clients, identity and credential records drain.
600-host retirement improved 1.65 s→40 ms. These are target fixtures, not a 600-provider status-flood claim.
Evidence, fault/restart regressions and final full-gate authority: `research/identity-hygiene.md`.
Architecture is current; the old backend-adapter sketch is explicitly superseded by the implemented provider wire.

## Slice 1: first working vqro

| Component | Scope |
|---|---|
| `vqro serve` (core) | JSON-RPC 2.0 lines over a local socket. Workspace store: versioned entries (views, layouts, bindings, docs, extensions) changed only by transactions, persisted atomically, with history and revert. Resources from adapters. Event log with seq, cursors and `missed`. Command registry routed to owners. Extension supervisor with crash budget. Built-in recovery commands. |
| herdr-core adapter | Through `hc connect` (stdio, works locally and over ssh): list, spawn, kill, raw attach streams for input and output, resize, events (status from OSC 7501, exit). |
| Fake adapter | Deterministic test fixture only. |
| `vqro tui` | Renders the active layout (splits, tabs) of terminal views (VT emulator over the raw stream) and declarative panel views; key prefix with built-in recovery menu that workspace bindings can't override; command palette. |
| `vqro call` | CLI for scripts and agents: any core method from the shell. This is how agents modify the workspace. |
| First extension | A real extension, outside the core, that builds part of the workspace through public primitives only. |

Done when: the owner can open vqro over herdr-core, run shells and agents in it, an extension adds a panel, command and
binding, an agent changes the layout with `vqro call`, a broken extension is contained and reverted, and the core
restarts without disturbing any terminal.

## Then, driven by use

2. Agent bridges for headless runtimes (pi RPC, then Claude Code), with agent views.
3. Second backend (tmux or Zellij) through the same tests.
4. Windows validation of the contracts.
5. Whatever dogfooding shows is missing.

## Slice 1 status (2026-11-16)

Working and tested (`cargo test`: store unit tests, key encoding, end-to-end core tests over the fake backend):
- `vqro serve` over herdr-core via `hc connect`: spawn, attach, immediate input, resize, OSC 7501 status, exit.
  Core restarts leave terminals running and keep resource ids.
- Workspace store: validated, all-or-nothing transactions with compare-and-set, history, revert, atomic persistence.
- Commands routed to owning connections; `vqro.*` recovery commands built in.
- Extension supervisor: live replacement on spec change, crash budget, safe mode, per-extension logs.
- `vqro tui`: tabs and splits from the layout, terminal views (vt100) and panel views, palette, resource picker,
  built-in prefix that bindings can't override, status bar showing safe mode and failed extensions.
- `vqro call` / `vqro run`: the agent path for changing the workspace.
- `extensions/sidebar.py`: a real extension using only public primitives (panel view, commands, binding, layout CAS).

Verified by hand against herdr-core: an agent-style `vqro call` installed the sidebar; a broken extension
written the same way was contained by the crash budget and removed with one revert.

## Foundation hardening (2026-11-16)

- Store commits persist a candidate before publishing entries/history/counters, using unique temporary files,
  file sync, replacement and directory sync. Pre-replacement failures are effect-free; a post-replacement sync
  failure adopts and publishes the transaction but reports `durability_unconfirmed` (never replay automatically).
- Resource-id persistence failures are logged and reported as `persistence.error`, without hiding backend effects.
- Command registrations are connection-bound, so an old extension connection closing cannot disable its replacement.
- Regression coverage: failed write rollback and retry, uncertain directory sync and event publication, temporary-file
  cleanup, resource-map error reporting, and same-identity extension replacement routing/live-content cleanup.

## Bounded terminal streams and deadlines (2026-11-17)

- Terminal and herdr frame queues now have byte budgets. Backend CREDIT follows downstream handoff into the
  connection's bounded writer queue, rather than an unbounded adapter enqueue.
- Connection control/data budgets are independent. Slow streams close explicitly; their queued output is
  discarded without replay, while normal final output remains ordered before closure. Control overflow disconnects.
- Forwarded command deadlines report `timeout` with an indeterminate outcome, never retry, and clean pending calls.
- The TUI resets parser state and retries closed live terminal views with backend history, including closure racing
  the attach reply. Event-resync connection fencing is preserved.
- Release scale harness at the default 600-terminal/200-agent profile: stalled-only budgets passed; with both a
  stalled client and a 64 KiB/s reader, RSS peaked at 33.9 MiB and no slow echoes timed out, but the placeholder
  slow-echo p99 budget still failed (1.10 s versus 250 ms). Bounded memory does not imply bounded transport latency;
  existing socket bytes and status-event bursts cannot be preempted. Final teardown leaked no processes.
  Evidence and the explicit scale-test failure: `research/bounded-streams.md`.

## In-process provider reshape (2026-11-17)

- Registry exports provider instance, generation, capabilities and health. Disconnect keeps unavailable stale facts;
  fresh same-instance facts restore ids, while changed identities retire ids durably with tombstones.
- Native queued effects, replies and streams are generation-fenced; spawn/kill/attach use shared deadlines and D10
  outcomes without replay. Late replies are ignored; ordinary effect audits retain caller attribution.
- Identity persistence errors publish no unpersisted ids, retain native facts for recovery, coalesce failures and
  expose recovery. Legacy two-field ids are tombstoned rather than guessed; layout reset/rebinding is explicit.
- TUI merges partial facts before checking availability and reattaches only when the resource is available.
- Provider-v0 step 1 only: no external provider wire methods, tokens or relay. Evidence: `research/provider-reshape.md`.

## Core provider wire (2026-11-17)

- Implemented pinned provider-v0 section 9 registration/generation, chunked sync, facts, forwarded effects,
  deadlines/duplicate-id bounds, credited/offset streams, disconnect fencing and durable runtime resume credentials.
- Native and wire resource admission enforce the shared snapshot allowance. Opt-in bridge spawn injects env;
  ordinary shells do not receive tokens. (Superseded 2026-11-17: backends run as provider extensions; every
  terminal gets `VQRO_SOCKET`; see "Backends as extensions".) No essential/safe-mode policy change.
- 125 Rust tests pass with zero warnings; Python SDK/fake and private real vqro-tmux extension interop pass.
  External default 600/200/8 scale passes all budgets, 49.88 MiB peak RSS and zero leaked processes.
- Details and limits: `research/provider-wire.md`. Relay, Windows and provider-backed Pi turns remain open.

## Pi provider/core end-to-end (2026-11-17)

- Private real vqro + herdr-core, fake Pi: token-injected bridge spawn, one agent/live panel, all six native effects
  via `vqro call`, dispatched UI answer, exact rejected/indeterminate event audits, core SIGKILL/restart with the
  same host/agent/native process and current run, owned-view reuse and no native command replay; Pi exit -> gone.
- Installed Pi 1.5.0: private metadata/state, core restart with stable native process, public stream EOF and clean
  exit 0. No prompt/model/provider call or real credential/session involved; network namespace blocks networking.
- Fixed a bridge daemon stdin BufferedReader lock that caused CPython SIGABRT on native Pi exit. Raw `os.read`
  keeps EOF handling without holding Python I/O locks at interpreter shutdown; native exit code is preserved.
- Opt-in reproducible harness: `tests/pi_provider_e2e.py`. Native herdr now explicitly declares stream-only input;
  `--probe-terminal-invoke` verifies unsupported/rejected before dispatch; public stream input is dispatched.
- Details, receipts and unverified limits: `research/pi-provider-e2e.md`.

## Core shutdown and input transports (2026-11-17)

- `core.shutdown`, recovery `vqro.shutdown`, CLI protocol-first stop and signals share ordered cleanup; no backend
  terminal kill or input replay. Extension EOF grace/reaping and provider-link stop are fixture/subprocess tested.
- Native kill replies reconcile finished facts even with open attach and no finished event. Native event DATA
  CREDIT follows a FIFO consumption barrier; evidence: `research/core-shutdown.md`.
- Native and current wire terminal providers distinguish input transports: `{stream:true,effect:false}`. Generic
  invoke rejects explicit unsupported effects before dispatch; normal literal stream input remains available.
  Evidence and hc schema rationale: `research/native-input-transports.md`.

## Agents extension UI (2026-11-17)

- Bundled `agents`: default pi1 RPC runtime settings, New Pi agent tabbar/prefix a, public tabs.show integration,
  prompt/steer/follow-up/abort/clear-queue pane actions and a pending-request popup covering native answer kinds.
- Native outcomes appear in notifications without treating acceptance as settlement or dispatched answers as ack.
  Runtime settings are editable from Agents and Settings; existing agents and hidden tabs keep running.
- Bridge live panel now shows semantic status badge, observed run, queues, pending requests and bounded transcript.
- 15 fake-core unit tests plus private real-core/backend extension-command and physical PTY flows. Prefix launch,
  typed prompt, abort, request/Yes-No answer, queues and final transcript verified with fake Pi only. Quick gate
  passes (90 Python/154 Rust), no warnings, no leftovers; no Rust edits, model/provider calls or live install.
- Limits and receipts: `research/agents-extension.md`; usage: `../extensions/agents.md`. Editor answers use the
  existing one-line input; multiline UI, Windows and provider-backed turns are not claimed.

## Real TUI scale (2026-11-17)

- Opt-in `tests/e2e_tui_scale.py`: private fake core + real sidebar/TUI/tmux; 600 terminals, 200 status producers,
  three visible terminal views and a byte-validated 1 MB/s flood. Added to `scripts/check.sh full` with explicitly
  non-enforced placeholder performance budgets.
- Background redraws are frame-budgeted; keys retain priority. Unchanged panel values/flattened rows are shared,
  with invalidation for content, shape and snapshots; geometry/themes still render fresh.
- Sidebar coalesces derived publication in its own worker without holding the SDK cache lock across RPC.
- Corrected full-load probe: sidebar failed after three crashes before, stays running after; TUI CPU23.18→17.55%
  of one core, background peak55fps,37.65MiB RSS, marker p9952.07ms; no lost input/missed events/leaks. Earlier
  wrong-flag receipts are not flood evidence. Methodology/caveats: `research/tui-scale.md`.

## Granular agents/Pi split (2026-11-17)

- `agents` now owns runtime-neutral, capability-driven controls/list/panels; `pi` owns launch/runtime settings,
  prefix a and settings migration. Both are bundled; disabling either leaves backend execution independent.
- Neutral panels use resource/provider facts and optional read-only native output, with no runtime-specific import.
  Referenced panels remain valid while provider inventory restores. Backend naming is left to the backend.
- Full check gate passes17/17 with99 Python tests, all opt-in suites/UI/scale and no leftovers. No Rust changes,
  real prompts/model calls or live install. Details/receipts: `research/agents-split.md`.

## Searchable Extensions catalogue and static metadata (2026-11-17)

- Fourteen static bundled manifests; disabled/failed/safe declarations remain inspectable without execution.
  Bounded file/cache admission, refreshable metadata and pid-free runtime facts through public APIs.
- Generic optional `list_detail`, wrapped text and responsive panes, per-client interaction state, filter/count,
  viewport paging, readable groups and explicit actions. Older clients retain ordinary list content.
- Settings uses those primitives uniformly, including its own controls and manifest settings commands; D21
  session choices remain separate from normal enabled declarations. No registry/install or log viewer added.
- Private real-TUI harness 17/17; full gate 18/18, zero warnings/leftovers. Guide: `extensions.md`;
  captures, evidence and limits: `research/extensions-page.md`.

## QA3 upgrade/recovery corrections (2026-11-17)

- User-path in-process-herdr -> CLI defaults/provider migration and approved sanitized realistic-copy private-hc proof.
- Provider names resolve at start, unchanged pinned defaults repair safely, v1 gains Pi once, and declared-default
  startup cannot misroute spawns. Missing backends are visible.
- Lifetime-authenticated safe providers, persistent chooser drafts, scratch endpoint isolation, running-image
  preference, retained failure evidence and explicit embedder restoration. Pi resumes across safe mode without replay.
- Full scoped gate: 18/18, 204 Rust and 112 Python tests, zero warnings/leftovers. Evidence/limits:
  `research/qa3-upgrade-recovery.md`.

## Empty-start safe-mode chooser and reinstall recovery (2026-11-17)

- Human-confirmed D21 revision: no extensions/providers start in safe mode; a built-in grouped checkbox popup
  enables an explicit session-only subset. No essential exemption or persisted enabled edits. D22 is confirmed.
- Rebased onto declared backend providers; herdr/tmux appear in recovery choices. Old source generations are fenced
  on stop/revoke; provider registration rechecks safe admission after asynchronous token waits.
- Replaced Linux executable paths no longer prevent core restart/re-exec; CLI closed stdout is quiet. Private
  replacement smoke and full gate pass18/18,187 Rust/104 Python tests, zero warnings/leftovers.
- Evidence and limitations: `research/safe-mode-recovery.md`.

## Platform launcher/identity fixes (2026-11-17)

- Host-resolved/configured bridge argv and environment replace the core interpreter/OS assumption. Native backend
  ids/nonces, not display hostnames, choose provider defaults. Herdr remote refs use Machine.id/session/terminal;
  aliases are display metadata and identity-unsafe proxied effects are explicitly unsupported pending upstream.
- vqro-herdr now takes JSON argv or repeated literal prefix args, preserves spaced paths and uses split_paths.
  Red/green, durable migration/tombstone tests, scoped quick gate and real-private herdr/tmux opt-ins pass.
  No live install/remote/model calls. Migration limits and upstream ask: `research/platform-small-fixes.md`.

## EOF retirement race (2026-11-17)

- Fixed accepted provider resource.gone tails being rejected when EOF marked routes disconnected before ingress
  drained. Retirement now checks source/generation atomically even across EOF; upserts/effects remain unavailable
  and an old provider cannot retire a replacement. No timeout increase or replay.
- Deterministic lifecycle regressions red/green; exact agents UI flake reproduced 3/6 under owned single-CPU
  contention, then 6/6 pass. Full gate 18/18 passes, zero warnings/no leftovers; live vqro not touched.
- Evidence and bounds: `research/agent-exit-flake.md`.

## tmux sizes and backend readiness (2026-11-17)

- Spawn/open/resize submit native window and layout-constrained pane sizes; new owned servers keep only a marked,
  exited internal bootstrap pane rather than a login shell/resource. Existing native work remains untouched.
- TUI renders authoritative live backend notices even with an alternative backend. Provider display readiness is
  separate from supervisor process status; Settings refreshes and keeps configuration recovery available.
- Red/green native layout and kernel PTY assertions, core/TUI/settings regressions, and physical provider/TUI E2Es.
  Native resize timers are observed, not mistaken for settled delivery; `research/tmux-size-notice.md`.

## Full key labels (2026-11-17)

- Native `key_labels` display option defaults to full Ctrl-/Alt-/Shift- names; short restores compact labels.
  Prefix/menu/status/help/panel hints and extension Settings/profile labels follow the shared choice, without
  changing stored bindings or terminal input. Built-in fallback works in safe mode/with extensions off.
- One formatter per language with the same JSON parity table; native render and private physical full/short/
  unknown captures verify live updates and unchanged bindings. `research/key-labels.md` records the route.

## Soak-4 recovery and tab contention (2026-11-18)

- Failed extensions retain frozen cause/time/count and bounded last exits beside recent/lifetime totals. Explicit
  native badge/prefix recovery works even with Settings off; no automatic retry or safe-mode admission change.
- tabs.show retries bounded CAS contention beyond the old three attempts; coherent SDK layout snapshots prevent
  mixed version/deleted-value races. Regressions preserve concurrent tabs and never replay spawn/unknown effects.
- Policy/evidence and historical-cause limitation: `research/soak4-p3.md`.

## Snapshot admission must not close recovery UI (2026-11-18)

- Startup/reconnect/post-install re-exec now open responsive built-in recovery on temporary snapshot refusal.
  Read-only snapshot retries use a5s attempt deadline and capped jittered backoff with a persistent core-busy badge.
- Resync keeps the peer, terminal streams and last workspace; events remain fenced, and event traffic cannot
  starve the retry deadline. CLI diagnostics report refusals/deadlines without replaying requests.
- Red/green, real3MB/6-caller startup repro and physical private replacement/re-exec evidence:
  `research/tui-startup-busy.md`.

## Licence and contribution policy (2026-11-18)

- D25: Apache-2.0 for all original material, DCO1.1 sign-off/no CLA; established Cargo/bundled-manifest
  author/licence metadata, canonical root LICENSE, NOTICE and contribution/brand guidance.
- Offline stdlib SPDX check covers214 metadata packages. Deterministic notices preserve original legal texts
  for all213 third-party packages (including unbuilt/target variants), with labelled reviewed fallback text where absent.
  Quick/full gates reject disallowed declarations or stale notices. No speculative dependency-feature trim.
- Policy, sources, target scope and evidence: `research/licensing.md`.

## Declarations and UI clients, step 1 (2026-11-19, D29)

- Manifests declare `provides`/`needs`/`works_with`; the core reports `dependencies` (and reverse `used_by`) in
  `extension.list`/snapshots and in enable/disable replies, never acting itself. Settings > Extensions shows them,
  offers needed extensions on turn-on and warns what breaks on turn-off; the safe-mode chooser names needs.
  `scripts/check_manifest_deps.py` keeps the 15 bundled manifests honest.
- `src/ui_model`: the renderer-independent client model (cache and event application, contributions, panel
  flattening, key names, shared recovery content). The ratatui TUI renders over it and declares `hello` profiles
  and features. Base-profile conformance fixtures: `tests/fixtures/client/`.
- `vqro ui [<client>]` (built-in TUI by default; client manifests in `<extensions dir>/clients/`). Second
  implementation: `extensions/clients/text.py` (stdlib Python, base profile; `vqro_client_model.py` passes the
  same fixtures). Next: element/view-kind `fallback`, an unfamiliar real extension (review P2), OpenTUI spike
  (needs a runtime install decision). Design: `research/declarations-and-ui-clients.md`.

## Fallbacks and the log viewer (2026-11-19, D29, review P2)

- Rows, chips and view kinds degrade to declared fallbacks (Rust model, TUI, Python text client, fixtures).
- `logs` extension: in-app extension log viewer (Settings > View log), its own view kind with a panel fallback;
  forced exactly two host changes, view-kind fallback and the `follow` panel hint (`research/log-viewer-p2.md`).

## Known gaps found while building

- **History churn:** extensions that refresh views on every event (the sidebar on status changes) fill the
  transaction history. Consider a separate, unversioned channel for derived view content, or coalescing.
- **Resize ownership:** with several viewers of one terminal, the latest active one sets the size (herdr-core's
  rule). No vqro-level rule yet.
- **Extension views** are only `panel` (declarative) or `terminal`; the hybrid option is untested.
- **Portability:** Unix sockets and Windows named pipes are implemented (D12, D22 confirmed); native Windows runtime validation remains pending. See `windows.md` and "Windows work".
- **Agents** run PTY-backed for now; the headless agent bridge (pi RPC, Claude Code) is the next slice.
- **Adapters are in-process** Rust tasks behind a channel interface; the out-of-process adapter protocol from
  `spec/backend-adapter-v0.md` waits until a second backend shows what it needs.

## Slice 2: opinions as extensions (D17), 2026-11-16

- Core lost `vqro.open`; keeps only recovery commands. New `menu/*` entries and gesture bindings (`mouse.right`,
  `mouse.middle`), contributions carry `owner` and disappear when their extension is off.
- TUI draws pane/tab menus, tab-bar and status-bar buttons from entries; prompts (`input`) and pickers (`pick`);
  passes `context` to commands; `client.menu|prefix|palette` are its only commands.
- Bundled default extensions, installed on first run from `defaults.json`: `tabs`, `panes`, `gestures`, `sidebar`,
  `settings` (helper `extensions/vqro_ext.py`). Settings toggle extensions and client options (`doc/settings/tui`).
- Verified through a pty: prefix `n`, `+`, right-click pane/tab menus, rename prompt, middle-click close, status
  buttons, settings tab, and disabling the gestures extension (then `mouse`) removing right-click behaviour.
- Seen once, not reproduced: one `+` click opened two tabs.

## Slice 3: richer UI, workspaces (2026-11-16)

- Panel catalogue: pages, trees (client-side expansion), badges, scrolling with scrollbar, `/` filter, row menus,
  inline input rows; toasts (`ui.notify`); live status-bar segments. Resources gained `cwd`.
- New `workspaces` extension (manual list in `doc/workspaces/list`, git worktrees, open shell here, new worktree),
  published as live data that the sidebar consumes. Sidebar is one tree (workspaces → worktrees → terminals,
  other terminals) with presets in `doc/settings/sidebar`; OSC 7501 status as badges rolled up to parents.
- Settings popup has pages: Extensions, Interface, Sidebar, Keys (all bindings, filterable), About.

## Slice 4: polish streams (2026-11-16)

Built as parallel streams on git worktrees, reviewed and merged by a coordinator:
- **Sidebar:** one-line toolbar (`Show: … ▾`, `/`), view popup with toggles and presets, type icons coloured by state.
- **Themes (D18):** palette tokens with a built-in default; `themes` extension with 14 themes (Catppuccin with
  accent choice, Dracula, Tokyo Night, Nord, Gruvbox, Solarized, One Dark, Rosé Pine, Kanagawa, Light);
  tab bar band; safe mode ignores the theme.
- **Keys (D19):** rebindable prefix, binding priority and `client.none`, `client.focus|tab|quit|zoom`, keymap
  profiles (vqro, tmux, screen) in the `keys` extension, live key feedback (kitty protocol, prefix only).
- **UI:** zoom, popups that survive their dropdowns, Nerd Font icons with fallback, self-restart on reinstall,
  client build tracking in `vqro status`.

Known gaps: undo skips extension-made changes (e.g. theme picks); agents still run PTY-backed (headless agent
bridge not built); second backend (tmux) not started; Windows untested.

## Pi runtime bridge half (2026-11-17)

- `extensions/pi_bridge/`: standalone stdlib async Pi 1.5 RPC child-pipe client. Bounded LF framing,
  independent stdout/stderr drains, ID correlation, native effects with deadlines/no resend, and observed
  run/queue/dialog facts. Acceptance is not settlement; answering a dialog is dispatched, not acknowledged.
- `tests/fixtures/fake_pi.py` and `tests/test_pi_bridge.py`: deterministic tool/queue/settlement/dialog,
  crash, late-response, Unicode framing and backpressure regressions without any provider/model calls.
- `tests/pi_bridge_smoke.py --run`: opt-in real installed Pi 1.5.0 metadata-only check in a fresh network
  namespace and private environment/state/config/session roots. No real credentials or sessions used.
- Not wired to vqro/provider registration yet. The future bridge must run inside a backend-owned terminal;
  this library does not turn vqro into an agent process host. API and limits: `extensions/pi_bridge/README.md`.

## Extension lifetime (2026-11-17)

- Every managed extension receives a reserved stdin lifetime pipe and `VQRO_EXTENSION_LIFETIME=stdin`.
  The core retains its writer; core death closes it without requiring cleanup code. Extensions must exit on EOF.
- `vqro_ext.py` watches from import on an independent thread, so startup/command code need not reach socket EOF.
  A plain non-Python pipe reader follows the same contract; no Unix-only parent-death API is required.
- Real fake-core regressions cover SIGKILL, SIGTERM and clean SIGINT shutdown, including blocked-before-connect
  helper startup. The scale cleanup check still reports zero leaked extensions under restart/flood load.
  Backend-owned terminal/agent lifetimes are not changed.

## tmux provider, provider side (2026-11-17)

- `src/provider_client.rs`: Rust provider-side helper for `spec/provider-v0.md` section 9 (register and generation,
  chunked sync, effects with deadlines and a duplicate-id ledger, one reply per request, credited streams with
  contiguous offsets, gap ends stream). Mirrors `extensions/vqro_provider.py`.
- `src/bin/vqro-tmux.rs`: tmux as an out-of-process provider: server identity as instance, panes as terminals, one
  control client per session, reconcile after structural events, lossy OSC 7501 status, repaint-first streams,
  gap on pause/lag/dropped client. Details and findings: `research/tmux-provider.md`.
- Tested against an in-test fake core and private tmux 3.7b (`tests/provider_client.rs`, `tests/tmux_provider.rs`,
  opt-in). Real core section 9 spawn/repaint/input/echo/kill extension interop now passes (`tests/provider_wire.rs`).

## herdr-core provider, provider side (2026-11-17)

- `src/bin/vqro-herdr.rs`: herdr-core as an out-of-process provider, wrapping the in-process adapter unchanged
  (instance = `core.id`, spawn/kill/attach, history streams with credit after send, status, exit codes, re-register
  per herdr-core connection). Opt-in tests on a private herdr-core (`tests/herdr_provider.rs`). Notes and findings:
  `research/herdr-provider.md`. Native adapter env now reaches hc; the external wrapper still declares env unsupported.

## Windows work (2026-11-22 status; original audit 2026-11-17)

The Windows named-pipe transport, platform paths, write-through store publication, Python transport, core-side
interpreter selection and provider discovery are implemented. Windows GNU all-targets type checks and Wine fake-backend
receipts are development evidence, not native Windows certification. Source review corrections are in progress;
see `windows.md` for native prerequisites, smoke steps and remaining gaps (Claude hook, terminal-host Python,
tmux, archive export and optional OpenTUI). No new protocol surface is required.

**Historical implementation checklist below (2026-11-17), not the current support status.** The compile/runtime
blockers listed here have implementations now; remaining source-review and native-runtime validation must still pass.
- **Compile:** a transport module with a named-pipe arm for `src/server.rs` / `src/client.rs` (tokio has
  `net::windows::named_pipe`; `src/rpc.rs` is already generic over the byte stream); `cfg(unix)` around SIGTERM in
  `src/main.rs`; a Windows branch for the TUI re-exec (today an unused variable there would break zero warnings);
  `tests/core.rs:141` and `tests/scale.rs` onto the transport or gated to Linux. Estimate about 2-3 h with the runtime
  fixes below.
- **Runtime blockers that compile but fail:**
  - `src/store.rs` opens the state directory to fsync it. On Windows `File::open(dir)` fails, so the core would not
    start. Use a write-through replace (`MoveFileExW`) and skip the directory sync there.
  - `src/paths.rs` defaults use `HOME`, usually unset on Windows, so state would land in the current directory. Use
    `%LOCALAPPDATA%\vqro`.
  - `extensions/vqro_ext.py` connects with `AF_UNIX`, which CPython on Windows lacks. Use the `asyncio` proactor
    pipe connection. About 1-2 h, testable only on Windows.
- **Defaults and CLI:** `defaults.json` names `python3` (use a portable interpreter choice); `resource.spawn`'s default
  shell moves to the provider (`$SHELL` / `/bin/sh` in `src/server.rs` today); `vqro stop` moves to `core.shutdown`;
  the background core needs detached creation flags instead of `process_group(0)`; the herdr-core default path in
  `src/main.rs` is a macOS bundle path.
- **Optional:** Job Objects for extensions (also covers wrapper grandchildren), and the named pipe's out-buffer size as
  the counterpart of the 16 KiB send buffer (re-measure the first-echo case).
- **Validation:** `cargo check` for `x86_64-pc-windows-msvc` and `-gnu` as a CI gate once the target is approved; a real
  Windows smoke run of the provider transport before any contract is a freeze candidate (`provider-v0.md` step 6).

## Provider SDK half (2026-11-17)

- `extensions/vqro_provider.py` and `vqro_provider_stream.py`: stdlib async provider-side implementation of
  `spec/provider-v0.md` section 9: registration/generation, chunked sync, native effect handlers and bounded,
  credited/ordered streams. Reuses the managed stdin lifetime watcher; never reconnects or resends automatically.
- `tests/fixtures/fake_provider.py`: standalone external fake, with echo/greeting and the same status-period,
  status-phase and output-rate argv flags as the in-process fake. No actual terminals/programs are spawned.
- Socket-pair fake-core tests exercise the SDK without a real core. Core wire integration and external-provider
  default scale now pass too (`research/provider-wire.md`). API/bounds: `extensions/vqro_provider.md`.

## Backends as extensions (2026-11-17)

Human decisions: adapters run as extensions; tmux only as a private server; every terminal reaches vqro.
- `vqro serve` runs no backend in process (`Backend::Extensions`); `--fake` adds the in-process fake for tests.
- Default extensions v2: `herdr` (vqro-herdr, `kind: provider`, `default: true`) and `tmux` (vqro-tmux, private
  server, off). Existing installs gain them once through versioned defaults; removed entries stay removed.
- The default spawn provider is the extension marked `default`, else the first backend, and never a runtime bridge.
- `VQRO_SOCKET` goes into every spawned terminal's environment; the bridge token stays opt-in.
- Resource ids carry over from the in-process herdr adapter to vqro-herdr (same provider name, instance, ref and
  incarnation): `tests/herdr_provider.rs` switches a state dir and keeps ids and tabs.

## Audit correctness fixes (2026-11-19)

- Supervised lifetime credentials now fence ordinary mutation/publication, provider facts/routes, command handlers,
  queued commits and native dispatch. Shared author names do not revive retired connections. Irreversible writer
  admission is ordered with retirement; an already-dispatched candidate is still adopted and reported honestly.
- Extension diagnostics are pipe-drained off the core mutex into a 1 MiB active log plus one 1 MiB backup,
  including within a single generation and overlapping cleanup. Failed logging discards output while draining.
- Resource-removal events preserve provider-reported reasons separately from mechanical retirement; effect events
  identify the addressed resource, native operation and exact native target without retaining input content.
- Regressions: `tests/extension_lifetime.rs` (red on the old main), `tests/commit_off_lock.rs` (queued versus active
  writer retirement), `tests/provider_wire.rs` (reason fidelity, all effect outcomes, administrative forget), and
  `src/ext_log.rs` (bounded rotation across overlapping writers). All tests use private fixtures, no model calls.

## Workspaces own their tabs (2026-11-19)

Human decision: each workspace has its own tabs; one shared current workspace across windows for now.
- Each workspace folder (and each git worktree) has its own layout `layout/ws-<id>` (id from the folder's real
  path), created on first open with one shell there and selected through `workspace/active`. `main` keeps
  terminals not in a workspace. Removing a workspace removes its layouts and their terminal views, never programs.
- Generic layout settings `doc/layout/<name>` = `{cwd?, title?}` (`core-protocol.md`, Workspace): `tabs.open`,
  `panes.split` and `pi.new` start in the layout's folder; they never read the workspaces extension.
- New layouts keep the active layout's panels around the tabs (the sidebar); `sidebar.toggle` applies to every
  layout. The sidebar lists each workspace's tabs, and other layouts (all of them with workspaces off); a click
  switches. Prefix `w` (tmux profile `s`), a tab-bar menu item and a status-bar segment open the switcher.
- Tests: `tests/test_workspace_tabs.py`, private e2e `tests/e2e_workspace_tabs.py` (in `check.sh full`).
- Per-window active workspace (later): see the report; switching goes through one function per extension.

## Each window has its own workspace (2026-11-19)

Human decisions: new windows open on the workspace last switched to; prefix R resets only that window.
- The TUI keeps the layout it shows as window state (like zoom), starting from `workspace/active`. It moves
  only on its own switches: a reply's `{"client": {"layout"}}`, `client.layout {name?}`, its own
  `vqro.layout.reset`, or its layout being deleted (fallback to the default). Re-exec keeps it.
- Switching still writes `workspace/active` (the default for new windows; agents/CLI and older clients).
- Every invocation carries `args.context.layout`; `vqro_ext` passes it to nested commands and offers
  `context_layout(args)`. tabs, sidebar.toggle and new workspace layouts act on the invoking window's layout.
- Per-window marks with generic fields: rows `current_when {layout}`, status items `label_context`.
- Tests: TUI unit tests, `tests/test_workspace_tabs.py`, `tests/test_vqro_ext.py`, two-window pty e2e
  `tests/e2e_tui_workspaces.py` (in `check.sh full`).

## Sidebar as one configurable tree (2026-11-20)

Human decisions Q-SB-1..3: one tree whose levels can be shown in any combination; all worktrees by default, with
settings; the switches in both the sidebar's Show popup and Settings.
- `sidebar`: workspace → worktree → tab → pane (terminal, agent with its bridge, panel), plus "Not in a tab" for a
  folder's terminals no tab shows; other layouts and "Other terminals" as before. A hidden level's rows are
  replaced by their children (`doc/settings/sidebar` `show`: workspaces, worktrees, tabs, panes, stray; the old
  `terminals` key reads as `panes`). Worktree options (`worktrees`: limit per workspace with a "+N more" row, only
  with changes, hide detached); `workspaces` data gains `ahead` per worktree.
- Settings shows extension pages published as live `settings.page.<name>` (generic); the sidebar publishes the
  same option rows there and in its Show popup, over one state.
- Paging is no longer part of normal use (human: "why were sidebar pages added?"): a tree that fits one page
  (48 KB) is published whole; a larger one shows places that are not open as single rows (the default and
  recently shown ones stay open; Expand here/Collapse); byte-sized pages only at extreme scale (350 workspaces:
  4 pages of single rows). The toolbar's "/" searches the whole tree (popup with each match's place).
- Tests: `tests/test_sidebar_tree.py` (every level combination, worktree options, one state, compaction,
  search), settings page test, TUI e2e `tests/e2e_tui_sidebar_tree.py`, updated `e2e_sidebar_scale` (collapsed
  rows, search) and `pi_provider_e2e` (agent is a pane of its tab).

- Tests: `tests/test_sidebar_tree.py` (every level combination, worktree options, one state), settings page test,
  updated `e2e_sidebar_scale` (row count) and `pi_provider_e2e` (agent is a pane of its tab).

## Settings › Extensions: dense list, structured detail (2026-11-20)

Human request: denser list without descriptions; the detail's information as proper paged lists with filters and
sorts. Answers: section tabs, an id column, per-window choices (not saved), columns now; grouping pending.
- Generic panel pieces (core-protocol.md, "Facets, sort and columns"; D29): `facets` (client-drawn Show line with
  counts), `sorts` (stable, per sibling list, headers stay), `columns` (aligned cells, header line), all per-window
  view state in the client model (Rust, Python, OpenTUI) with `panels.json` fixtures; the focused list_detail pane
  is a full panel (its own pages, `/` filter, `f`/`s`, footer; `client.panel {pane?}`).
- Settings: one dense row per extension (title, id, kind columns, status chip; Show by status and kind; sort by
  name, status, id, kind); the detail has section pages About · Needs n · Used by n · Provides n · Runtime, each a
  list with columns and, where useful, Show and Sort. `GROUP_BY_KIND` switches to kind groups (pending answer).

## G11 opt-in host tool context (2026-11-20)

Core/provider SDK/CLI implementation in progress: runtime registration explicitly requests a private host-context
credential, scoped to that registration/host/managed owner. Public tool-environment helpers +explicit hello and
CLI route derive only host:<rid>, never endpoint identity or an env capability. Existing caller lifetime fences
cover queued commits/native dispatch; already-admitted effects keep truthful outcomes/no replay. Core-start,
extension and native backend services scrub it; no human-shell inheritance or persistent token store.
- Meaningful native core/real2endpoint CLI/queued-lifetime reds then greens, Rust276library+22integration tests,
  native private-herdr user-shell scrub1 and Python3helper/handshake tests passed (zero warnings).
- Final actual-candidate full gate, independent review and K1 PartB G11 reprobe still pending; no qualification
  or install claim. See docs/research/host-tool-context.md and the new core/provider protocol paragraphs.

## Rex backend, optional extension (2026-11-22)

Human request: Rex (Superlogical) as another backend like herdr-core and tmux; build now, both servers with a
vqro-owned default, a separate optional extension, reverse engineering allowed where needed.
- `vqro-rex` (Rust, `src/bin/vqro-rex.rs`, `src/rex/`): a minimal WebSocket client over Rex's Unix socket, the
  control channel (requests, events) and the terminal data channel. Live raw output after a labelled repaint made from
  Rex's Ghostty snapshot by libghostty (`tui::snapshot_to_vt`; `+snapshot,+formatter` features, review pending).
- Optional: `extensions/optional/rex/` (manifest, README with the declaration); not in `defaults.json`. Installer
  copies the binary and the optional files. Gate step `e2e-rex` (SKIP without Rex): 26/26 on private servers.
- Limits: no per-terminal env (spawn with env rejected), UTF-8 input only, Rex's alpha API pinned to revision 19.
  `research/rex.md`.

## Native Windows install attempt (2026-11-23)

- Native MSVC debug/release builds, Python overlapped/proactor named-pipe smokes, real herdr-core 0.1.22
  terminal spawn/kill/forget and installed TUI PowerShell input/output + recovery/quit succeeded.
- Fixed quarantine backup publication by closing the reserved destination handle while retaining its cleanup
  guard. Added byte-preserving vendor attributes after autocrlf broke hash checks (1400-file check now passes).
- User then reported 24+ separate console windows reopening when closed. Stopped the private services.
  Added `CREATE_NO_WINDOW` to stdio-only Rust service launches and Python background helper boundaries;
  left interactive clients and backend-owned terminals unchanged. Console flags are not inherited by helpers.
- Native detached-core fixture: extension, Python helper, herdr connector all report zero console handles
  across restart; stdio and shutdown pass (debug + release). Installed full-bundle smoke: 24 declarations,
  real private herdr/PowerShell echo, Git scan + extension restart, zero new visible desktop windows.
  All test terminals/services cleaned up. Corrected binaries/helpers installed; nothing left running.
- Full shell gate still fails on Linux assumptions. Native library rerun: 360 pass / 9 fail / 1 ignored;
  open-reader persistence, log rotation, fixtures and other recorded failures remain unresolved. No release
  qualification claimed. Branch: `fix/windows-background-console-windows`.
- Evidence, installation paths, reproduction commands, test failures and follow-up:
  `research/windows-native-install.md`. No agent-runtime or cross-user security certification implied.

## Sidebar worktree overflow recovery (2026-11-30)

- Oversized current/explicitly opened places stay open with bounded children and a counted worktree cut, including
  places beyond the ordinary prefix cut. The workspace menu's "Show fewer worktrees" restores the settings limit.
- The TUI reconciles local lazy-row overrides on a closed publication/snapshot, not on unrelated updates or while
  waiting for children. Follow-up review covers page insertion/removal/reordering and closures while another page
  is shown: reconciliation preserves page identity first and visits all pages and their detail states, only when
  content is published or snapshotted. Ordinary tree rows keep their local expansion. OpenTUI does not claim lazy children and
  derives expanders from actual children, so it cannot draw an open expander over a closed empty row.
- RED-first regressions: minimal 120-worktree snapshot shape, both openers, fewer restoration, late opened place,
  oversized tab, closed lazy publication, unrelated update, snapshot and nested/detail state. Quick gate: 9/9 passed,
  zero skips; no live session, backend, installation or full-gate claim.

## Shared tasking slices 1–2 (2026-12-01)

- `spec/tasking-v0.md` records the authorized shared-board direction, default 1024 retained tasks / 256 archive
  markers, no default worker self-acceptance, no automatic takeover, workspace-wide reads and queue-head authority cut.
- Admission fixtures and five integrity/arithmetic checks cover lower/raise (including above default), invalid
  settings, evidence preservation and funded recovery. These are a test skeleton, not runtime conformance.
- Source audit: current per-domain maximum 8 MiB / 4096 records; 16 domains / 32 MiB aggregate. Baseline 16 MiB
  funding totals 15,505,820 B including complete-map punctuation/recovery reserve; current core cannot admit it.
  No core changes here. Independent review caught the omitted 2-byte map envelope; corrected with explicit funding.
- Human selected reviewed option A: defaults 1024 / 256, configurable 1..1100 tasks / 1..512 markers, both maxima
  together in one proposed 16 MiB domain; program forecast 15 h work + 7.5 h waits. Max funding 16,701,852 B /
  3728 records leaves 75,364 B; encoded/index/maximum-load safety is not yet qualified. Larger 32/64 MiB alternative
  is not selected. Slice 2 shared-grant compatibility may proceed after this slice's checks.
- Slice 1 selected-A candidate 778a6181 passed independent review and quick gate 9/9, zero skips, zero warnings,
  no leftovers. Earlier attempts waited 12 minutes without admission and timed out after build/Rust tests; neither
  was counted as a pass. Owned-background-service rerun completed. No install or live-state measurement.
- Slice 2 extends the shared policy vocabulary with five task rights, constrained to project/wildcard targets.
  Project task authorization reuses existing subjects/expiry/issuance ceilings without inventing an agent. No
  task grants are seeded; every consuming process must upgrade before such rows are created. Twelve focused tests
  cover mixed grants/default service, empty projects, dynamic subjects, revocation/expiry/ceilings and malformed
  membership. Existing policy tests pass (47). Candidate f1c9dbc9 passed independent review and quick 9/9, zero
  skips/warnings/leftovers. No live grants or installations changed.
- Slice 3 raises only the generic per-domain maximum to 16 MiB / 8192 proportional records. Generic default 2 MiB,
  16 domains / 32 MiB aggregate, one-owner rule and mutation/page/record/transport bounds remain unchanged.
  The recovery read bound derives from the new maximum; snapshot output additionally checks declaration + 64 KiB.
  Unit/RPC tests cover growth from 8 MiB, >8 MiB file recovery, capped requests/pages, 8192 record admission,
  unchanged domain/aggregate bounds and invalid recovery files. `scripts/probes/operational_capacity.py` exercises
  explicit new/old/new test-core binaries against both an empty 16 MiB declaration and >8 MiB persisted payload,
  requiring old-reader fail-closed behavior and unchanged authority bytes. Candidate 8c83f6f1 passed quick 9/9,
  rev-a source plus independent compatibility rerun, platform ACCEPT and secondary scoped SOURCE PASS. Its one
  frozen full gate passed 56/57 with the explicit missing-dependencies OpenTUI skip, zero warnings and no leftovers.
  Maximum-file interference / tasking live qualification is not claimed.
- Slice 4 starts with the shared operational-store adapter parameterized for the explicit tasking declaration,
  one queue/fresh shared-policy snapshot, atomic bounded receipts and restart/window no-recreation fences. Nine
  authority component tests and existing seven store/five archive tests pass; lifecycle and board remain absent.
  Foundation 91852a18 passed independent component review, not whole-slice acceptance.
- Slice 4 export delta adds two bounded frozen plans, durable export/explicit-existing-file confirmation, no
  repeated I/O on op replay, and atomic marker/catalogue/free. Confirmed project-digest marker remains within
  1 KiB: worst complete conservative encoding 1010 B. Internal export delta e5bd3db6 passed independent review,
  including uncertainty/authority/funding probes; not lifecycle or whole-slice acceptance.
- Slice 4 public glue adds disabled-by-default `tasking` status/get/list/op/export commands and standard SDK
  `run(on_ready=...)` startup ordering. Recovery commands register before autonomous 16 MiB registration/epoch
  recovery; core caller attribution/live proofs, never body identity, authorize writes. Forty-two tasking component
  tests, 27 SDK regressions and manifest dependency checks pass. A private actual-core smoke confirms 16 MiB /
  8192 records, attributed refusal receipts and unchanged workspace undo history; copied Python/core hashes are
  captured by `scripts/probes/tasking_storage.py`. Public glue 9d2444fe passed independent review and an independent
  private actual-core smoke. Its quick gate found a stale 27-manifest test expectation (now 28; tasking is explicitly
  disabled) and cached Rust test artifacts referencing the removed short checkout. The count assertion is corrected;
  package artifacts were rebuilt in a preserved short snapshot; count-fixed 8beb1578 quick passed 9/9. Secondary
  review then HOLDs that lineage for F1: the fresh queue-head cut was not durably retained on each public phase.
- F1 correction adds a lossless/versioned per-operation cut to the existing 512 B receipt (505 B worst external
  result), and at most eight phase witnesses in the funded plan/catalogue, reserving free/abort. Marker's stable
  free-cut index into the pinned catalogue costs two bytes (1012 B worst complete record). Complete future records
  are preflighted before I/O; all original funding/default/hard limits remain unchanged. Refusals/abort are stamped,
  external finish keeps its original admission cut, and legacy unstamped receipts fail closed without inference.
  Registered callback/store tests cover multi-stamp/restart, during-I/O revocation, adopted finish uncertainty,
  repeat/saturation and encoding bounds. Actual-core public multi-phase smoke also passes with preserved witness
  and marker/catalogue bytes across restart. Candidate e652c2cb quick passed 9/9, but independent review found
  that locally valid indices could point to freeze/outside the catalogue. Correction validates the full pinned
  catalogue identity/manifest hash/index/terminal-free link at startup and preflight. Corruption controls (including
  actual-core index 0/7 restart fixtures) refuse before a new task authority epoch; source values are not repaired.
  Corrected F1 b631cef3 passed independent and secondary source reviews and quick 9/9. Integrated as main
  300b05a9; the lead owns its full gate. No duplicate replay/gate is needed.
- Slice 5 resumes from 300b05a9 with bounded internal create/edit/definition and graph planners. Sixty tasking tests
  pass, including opposite-edge CAS race, separate parent cycles, 32 maximum-length prerequisite ids, submission
  no-recreation, latest cut persistence and reviewer-only transfer preserving a submitted fixture. Definition/graph
  delta 69f93a26 passed independent component review.
- Slice 5 worker/reviewer planners add assignment, explicit no-expiry claim/release/reconcile, immutable compact
  reports/submission and exact acceptance/request-changes with no default self-acceptance. Ten lifecycle component
  tests pass, including two-claim race, restart/old-token fencing, late evidence after transfer, no automatic rights
  transfer, immutable report identity, owner-only explicit override and funded max-generation release. Internal
  worker/reviewer delta 287ff289 passed independent component review.
- Slice 5 terminal planners add cancel/reopen/revalidate and funded seal/atomic successor, deriving the full
  replacement id from the reserved closure rather than duplicating it into the base budget. Seven focused tests
  pass: both report/admin ceilings, full-board seal→export→marker late-link, accepted-source supersession with
  missing archive/restart, historical downstream acceptance, revalidation and max-generation closure. Terminal
  delta c3391410 passed independent component review.
- Slice 5 public candidate registers 15 commands using standard caller/proof and validates full persisted task
  schemas, accepted report identities, claim/basis coupling, same-project links and known DAGs before a new task
  epoch. Invalid state keeps source/raw get and unknown occupancy. Derived get/list readiness, stale-claim and
  historical dependency warnings never transact; filtered byte/row-bounded pages preserve continuation.
  Seven initial tests cover these controls; independent public review found F1: current/historical selected
  candidate was not coupled to its accepted report. Correction adds exact coupling and pre-epoch rejection
  controls for both mismatches, plus valid reopened/superseded history (88 tasking tests; 28 manifests pass).
  Corrected exact-pin closure and quick are pending; the earlier 84 positive tests did not close F1.
  Actual-core/private SDK probe now uses real public create/cancel preconditions and separate worker/reviewer
  principals for claim→submit→no-self-accept→reviewer transfer→accept→restart→explicit reconciliation. Existing
  distinct export-phase cuts and corrupt marker controls still pass. Copied/hash-recorded compatible probe binary,
  not an independent exact core rebuild claim. Final public-delta review/exact quick gate remain pending; dedicated
  CLI/Pi wrappers/board are later slices. No native effects, installation, live use or maximum-load qualification.

## Tasking slice 6 — tools/board/private team (2026-12-01)

- GO from corrected slice 5 pin 5b05cda9, unfrozen on tasking-slice6. First tool delta adds a bounded CLI over
  existing native `vqro run`, not a duplicate endpoint/identity resolver, and an explicitly loaded public native
  Pi tool. No op/submission generation, retry or inferred completion; cancellation/opaque error preserves original
  op inspection. Caller/selector precedence stays native; bridge/supervision secrets are filtered.
- Shared package inventory includes native Pi/code/data assets for both installers/private fixtures. Nine tool
  tests pass (97 tasking total); installer inventory checks and actual private-core native CLI caller/original-op
  smoke are included. Independent tool 936ebea9 PASS includes installed public Pi validator/real exec with exact
  args/null, spaced path, invalid-UTF8 uncertainty and abort. No live model/session qualification.
- Board candidate uses generic owned list/detail content and exact-version plain-client inspector, shared bounded
  pages/revision guards, explicit same-authority actions and original-op handles. JSON segmentation preserves full
  detail below client text limits. Bootstrap/publication failure cannot stop CRUD/recovery; native refs never accept.
  Eight board tests (105 tasking total) and author private-core live-publication/inspection checks pass without task
  mutation or workspace undo. Independent board ed806d5f PASS includes two safety probes; synchronous refresh
  latency/native UI/runtime qualification is not inferred.
- Private fake-team scenario exercises actual supervised fake runtime resources, the real Pi tool through a fake
  public API exec shell, native CLI and canonical task authority. One metadata-only notice is held then its native
  reply is lost: unknown is retained, task discovered by query and exactly one native input across restart. Runtime
  completion never accepts/submits. Artifact-present work explicitly reconciles/submits/reviews; absent artifacts
  require explicit transfer/new claim; uncertain activity retains old claim/attention. Separate reviewer/coordinator
  accept exact source/review artifacts; integration remains blocked by a held, UNRUN pre-live measurement task.
  Historical evidence retains notice cuts/acceptance hashes/command counts, with zero duplicate status-ledger
  writes observed but no measured legacy baseline/improvement claim. Two harness guard tests (107 tasking total)
  and author actual-core scenario pass. Independent team 8547a570 PASS additionally reran actual private core
  on a separately supplied copied binary; no native model/Pi/timing qualification follows.
- Separate interference harness is PREPARED ONLY, not executed: exact clean source/binary/fixture hashes,
  hard-funded 1100/512 schema/occupancy and actual-byte expectations, missing-budget/approval refusal, paired
  baseline/load task/layout/fake-control/snapshot/paused-reader driver, original-op/adoption/counter checks and
  conservative owned RSS/HWM/count/growth grading. Twenty-two PURE guard tests (129 tasking total) do not launch a
  core or measurement. Independent pure-oracle HOLD found cycle-only peak samples, NaN measured values and
  partial task/snapshot latency counts could pass; correction includes every recorded RSS, finite nonnegative
  series and exact per-series counts, with original independent negative probes retained unchanged. F2 correction
  reports classified overload observations separately; unclassified/transport failures make the public counter
  unavailable (null), never a synthetic zero, and strict complete-progress/unknown failure is preserved.
  Callback connect/hello setup is inside each guarded path too; AST-extracted pure callback controls retain
  EOF/overload evidence without starting a profile, and only established peers are closed.
  F3 correction refuses an unavailable stat/status for ANY already enumerated owned child: an exited child
  still has an unknown peak, so a partial RSS/HWM family sum is never qualified as complete. Approved populated fixture/dataset evidence, numeric budgets and lead clearance remain
  unsupplied; no serialized 16 MiB or live-readiness claim. See research/tasking-interference-plan.md.
  Prepared scope bfd2659a independently PASS after F1/F2/F3 closure. Lead then approved/froze STEP 2 budgets,
  conditional on aligned-delta review: exact frozen traffic/budgets, all-call max, baseline delta, spaced cycles,
  total duration, raw PSI/device/btrfs discard evidence and bounded best-effort commit-stage logs (per-call
  attribution UNKNOWN, never a waiver). STEP 1 generated/validated 9,655,163 serialized bytes at hard-funded
  1,100/512 occupancy, not literal maximum-file coverage; no model/public-admission/artifact proof inferred.
  Focused alignment review additionally required missing/incomplete sync evidence to stay UNKNOWN (null), and
  raw paused-reader RPCs to enter the shared all-call maximum/diagnostic recorder including deliberate pause.
  These corrections passed exact alignment review at 1a3c8953. Lead's resumed D23 gate runs first after the
  overnight suspend. Each profile AND the paired window now record boot id, bracketed monotonic, realtime and
  suspend-inclusive BOOTTIME at both ends; detected suspend/boot change or unavailable clocks DISCARD results,
  never PASS, and any rerun needs fresh roots/admission (no mutation replay). Pure suspend/clock guards added.
  Suspend delta66063f26 independently PASS. First exclusive window ended immediately with startup failure:
  the planner fixture's generic C1 header revision1 was below retained row versions; native recovery refused
  before task/control workloads. Semantic-only validation was insufficient; no performance qualification.
  Corrected generation uses max row version, validator rejects generic header/version inconsistency, and a
  separate --preflight-only native recovery check copies the fixture with NO extensions/registration/tasks,
  reads exact entries through the same release core, and requires unchanged C1 hashes after shutdown. Its
  exact source/core/fixture-bound receipt is mandatory before execute; no native loader test inside a window.
  V2 source35a87a2a independently PASS; planner-regenerated 9,655,165-byte fixture passed exact native read-only
  recovery (1,877 rows/revision329, unchanged original/copy bytes). New lead-cleared exclusive window ran
  2 Dec 10:43:27–10:46:43 EST: valid clocks/no suspend, complete160 confirmed writes/control/snapshot counts,
  but FAIL frozen3s all-call max (startup status5.73/5.68s) and loaded106.28MiB cycle growth>32MiB. No slow_commit
  lines: fsync/task-code attribution UNKNOWN, no waiver. P95/delta/peak/steady checks passed; live opt-in stays
  BLOCKED. See research/tasking-interference-result-v0.md. ONE final functional standard full remains pending.
- Coordinator clarified one STANDARD full on final frozen slice 6 (including its bundled suites) is allowed and
  required for native asset/inventory changes. Separate 16 MiB rewrite/snapshot/layout/control measurement is
  harness-only until explicit lead clearance; do not run it alongside another full or infer live readiness.

## Current layout row without a tag (2026-11-30)

- Per-window `current_when` marking no longer inserts a "current" badge. All three client models override the
  matching row's style to accent and add a client-local current annotation; published content and other badges
  remain unchanged. TUI/OpenTUI labels are accent and bold; the plain text client appends ` *` instead.
- Shared window fixtures cover existing styles, badges, nested rows, toolbar/page rows and window switches.
  RED-first tests also check actual TUI cells and the text client's visible mark. No installation or live UI change.
- OpenTUI follow-up: wrapped and ordinary labels share current-style resolution before selection overlays.
  A dependency-free renderer oracle executes actual drawRow/Palette code with native interfaces stubbed, checking
  wrapped/current/originally-bold labels and both inverse and themed selection attributes; no native UI claim.

## Mouse copying from panels (2026-12-01)

- The Rust TUI now selects rendered panel text on a drag, with a reverse highlight and the terminal selection's
  OSC 52 copy/status path, respecting `copy_on_select`. Double/triple clicks select words/logical plain-text lines.
  Ordinary clicks still activate rows and buttons; dragging never activates its starting row.
- Applies to panel panes, sidebars, list/detail panes and popups without an extension feature or wire change.
  Copies visible rendered text, omits ordinary frame/icon/button chrome, joins plain-text wraps and invalidates
  selections on content/viewport changes. Visible-pane only; no selection autoscroll or other-client claim.
- RED-first mouse regressions cover drag/copy, clicks/buttons and content invalidation; cell tests cover frames,
  cards, markdown, wraps and Unicode. The existing provider TUI harness checks actual panel OSC 52 bytes and clicks.
  No live UI, backend or installation changed.

## Tier-1 native terminal session restore (2026-12-01)

- Claude hook and Pi plugin persist only native session ID/cwd/file observations under their launcher principal.
  Tier-1 launch reserves its terminal pane durably before exposing it, and the observer adopts existing declared
  native terminal panes without guessing identity from titles or argv.
- The existing agent-restore pass de-duplicates native sessions, claims effects durably and launches fresh
  hook/plugin wiring with native resume into the same terminal view, idle with no input/model calls. Unknown
  sessions or proven non-applicability get an owned plain-shell fallback; uncertain effects never replay.
- Restored endpoints remain closed. Owner Unpause explicitly grants exact-endpoint receive; existing pause-only
  authority records restart provenance where granted, with a visible default-denied fallback otherwise.
  Named Pi bindings must still match, never silently switch to the shared login.
- The D23 guard requires fresh exact-source POSIX shared-file evidence, then stages the complete vqro-owned
  closure under the challenged root. Backend per-file/hash/nonce checks precede native exec; only fresh matching
  native session+bundle reports confirm resume. Unknown dispatch never authorizes another effect.
- 107 focused tests and private Linux herdr E2E with fake Claude/Pi CLIs execute the actual staged reporters and
  cover session/pane/folder identity, paused delivery, owner Unpause and no duplicate launch. Private tmux
  unknown-proof E2E gets plain shells with zero native resumes. Real runtimes/models/logins and native
  macOS/Windows remain unqualified. The D23-main rebase includes its fifth native fixture correction.
  Bundle staging/cleanup use anchored no-follow descriptors; cleanup needs exact owned launch/resource/hash
  intent, never titles. Exact corrected-pin quick/review and composition gates remain pending.
  Details: `research/tier1-restore.md`. No live sessions, install, merge or push.

## Command palette inline arguments (2026-12-04)

- Command registration accepts an optional bounded `input` prompt, carried through lists, snapshots and events
  and charged to the existing command metadata budget. The Python extension SDK sends this optional metadata.
- TUI palette Enter stages `name ` for hinted commands without arguments, like Tab, and displays the prompt.
  Enter with arguments still invokes; unhinted commands retain their existing action/menu/picker behaviour.
- Bundled required-text commands declare prompts, including workspace creation, tab/pane naming and agent messages.
  Existing no-argument pickers/popups (notably `panes.move`) and optional/contextual arguments are unchanged.
  Worktree creation still requires explicit `repo` plus `text`; its hint calls out the JSON fields.
- RED-first core, SDK and TUI tests cover metadata propagation/bounds, inline staging, hint rendering and invocation.
  Additional regressions cover encoded metadata-budget pressure and bundled prompt/picker declarations.
  No live sessions, installation or backend effects changed.

## One sidebar width across layouts (2026-12-15)

- Generic split sizes accept exact bounded `{"cells": N}` entries. TUI and OpenTUI keep fixed sizes while
  flexible children share remaining space, with documented narrow-window shrink order and physical limits.
- Optional split resize commands let extensions commit related layout changes together under the invoking
  principal. TUI drags preserve fixed cells; bundled resize keys use cells for fixed edges. Missing commands
  retain raw resizing; invoked handlers never fall through to a second effect after refusal or uncertainty.
- Sidebar Settings offers a typed column width (default 30). New workspace/Scratch frames use it; resizes
  update source, setting and other layouts in one transaction and one default Undo. Startup ratio migration
  is separately undoable, with a preceding durable marker that survives Undo/restart and an explicit
  Settings conversion action for restored ratios. Parent approved default 30 instead of a viewport API.
- Review regressions require current source versions (relative keys refresh/recompute), retain guarded raw
  resize intent through real listener conflict/missed retries, and repair stale extension-created frames
  toward the setting instead of allowing those frames to roll back the global width. Cold activation also
  reconciles fixed layouts to the setting when raw intent is unknown, leaving ratio Undo choices intact.
- RED core/TUI/OpenTUI tests failed on the frozen predecessor as expected. Targeted native and shared-client
  tests pass; the private workspace TUI integration covers migration/revert, default Undo
  and restart persistence. Python policy suites pass; final clean-pin gates and rendered evidence are external
  release receipts. Details: `research/sidebar-width.md`. No live core, backend, install, merge or push touched.

## Extension public names over stable backings (2026-12-15)

- One bounded transactionally versioned index routes canonical names and old aliases to the same backing
  declaration, entry version and supervised identity. Legacy projection is the default; clients explicitly
  opt into canonical facts. Tokens, owners, principals, generations and operational claims never transfer.
- Snapshot/read/write/history/lifecycle/dependency projections use explicit cuts; events retain emission-time
  fences with byte-bounded ownership and resync on transitions/eviction. Validation rejects collisions, cycles
  and duplicate alias writes before effects. Raw undo keys retain their original backing custody; persisted
  corruption remains explicitly recoverable. Removed declarations stay non-running tombstones.
- A policy-supplied fingerprinted plan previews one CAS-fenced migration, including no-write preconditions,
  then binds explicit apply to that exact preview/epoch. One ordinary revert undoes it, with fresh audit/versions
  and exact application-value restoration. No effect replay, default resurrection or copied protected records.
- New checker closures/descriptors bind the pure SDK name helper as a new asset revision. Historical checker
  bytes still verify/run under their original receipt; old unbound descriptors fail visibly with the existing
  Preview/Apply re-approval path, never automatic consent or silent re-blessing.
- Deterministic private regressions cover legacy/canonical clients, CAS/events/dependencies, migration undo/redo,
  custody, removal/recovery and controlled adoption/action/reply interleavings. Details and qualification boundaries:
  `extension-name-migration.md`, `spec/core-protocol.md`. Gate receipts accompany the owning stream's report.
  Actual bundled naming policy, UI and folder moves remain deferred; no live sessions, install or backend effects.
- Deferred view-state durability composes with the same alias/precondition/resulting-index checks. Index and
  declaration writes explicitly reject deferred durability instead of silently upgrading. Private RED/green,
  gated-flush/undo and killed-child regressions preserve the exact durable index snapshot while only pending
  navigation is lost; reply projection and requested durability share the adoption cut.

## Extension folders: preparation only, no source moves (2026-12-15)

- Both developer installers use one explicit versioned source/destination map for bundled Python, manifests,
  clients, optional examples and existing package/terminal-plugin files. Today's per-platform output remains
  unchanged; tests and observer/native assets retain their dedicated installers and exact closures.
- A small dormant compatibility-launcher generator supplies deterministic private/SDK/shared/root imports,
  literal argv and the existing stdin lifetime channel. No launcher is emitted for today's flat tree.
- Existing declaration `manifest` paths already support owner folders and custom absolute paths, including
  defaults pass-through; regression coverage proves this rather than introducing executable manifest fields.
  Recovery has no map/bootstrap dependency. Code/data publication stages beside the destination and rolls back
  on rename failure, retaining a complete backup if rollback itself fails; native installer backup rules remain.
- RED-first private regressions compare every installed byte against legacy Linux/macOS and Windows selection,
  exercise generated folder/flat launchers, hostile cwd/PYTHONPATH, spaces/non-ASCII/native argv and rollback
  controls. A private full Unix copy-step rehearsal uses stub build/products, never a live core/backend.
  Native Windows/macOS execution remains unverified. Gate receipts accompany the owning stream's report.
  Details: `extensions.md`, `tests/test_extension_install_map.py`, `tests/extension_folder_manifests.rs`.
- Source review caught blanket copy2 resetting former Unix cp output permissions. A separate RED-first fix
  retains explicit package-metadata rows and plain-copy umask/overwrite modes. Four regressions execute the
  unchanged legacy shell installer and current installer (stub Cargo/products) under 022/077, fresh/existing,
  comparing complete bytes and modes. Bootstrap documentation now distinguishes post-startup precedence
  from isolation; activation fixtures use literal `-I -S -B`, with a startup-hook negative control for old argv.

## Startup snapshot admission (2026-12-15)

- A private all-bundled startup with synthetic 8 MiB workspace data reproduced restore and agent-restore crashes:
  workspace encodes occupied both ordinary construction slots beyond the unrelated 250 ms admission timeout.
- Workspace and operational list/snapshot now queue FIFO until construction admission or cancellation, preserving
  independent provider/recovery pools, byte limits and blocking-worker permit ownership. Queued operational reads
  capture their fence only after admission. One-second, bounded slow diagnostics expose stalls without requeueing.
- Deterministic RED/green tests cover slow actual encodes, both startup reads, concurrent resyncs, mid-queue request
  and connection cancellation, FIFO/no permit leaks, pool isolation and admitted-cut revision checks. Diagnostics
  reuse the existing bounded sink/rate limiter. Evidence and limits: `research/snapshot-startup-admission.md`.

## Interim agent pane history budget (2026-12-18)

- Raise only the conversation projection budget to 960 KiB; Pi bridge retention and core/row caps stay unchanged.
  Older-history and reported-tail notices remain honest. This is a larger bounded tail, not hours of history.
- RED-first real SDK/core admission tests cover a saturated panel wrapper plus binding notices, four panels,
  exact live-item/global limits, atomic one-byte-over rejection and clearing. Existing truncation tests overflow
  the current budget instead of relying on the former size. Limits and accepted trade-offs:
  `research/agent-pane-budget.md`.

## Relay-78 display/setup qualification (2026-12-18)

- Qualify the existing relay-74 Pi part fitter through an actual private bridge fixture and production Activity/
  transcript rendering; keep the 95 KiB thinking prefix and plain cut note without losing or duplicating the tool.
- A pure-layout transaction already preserves setup identity, generation and current evidence: retain that scope.
  Expose actual invalidation reason/keys/fingerprint fields, epoch transitions and original receipt applicability.
- Add an invocation-bounded finish wait for the exact existing pending runs; no Integration auto-start, duplicate
  Unit, unknown-outcome retry or background timer. Private RED/GREEN and limitations:
  `research/testing-layout-and-pending.md`, `research/pi-content-previews.md`.

## Atomic cross-workspace tab movement (2026-12-18)

- Extension-only `tabs.move_to_workspace` transfers complete multi-view tabs or whole tab groups through
  one durable multi-key CAS transaction. Both layouts carry captured versions; bounded retries preserve
  concurrent changes without retargeting a moved source. No spawn, stop, view deletion or membership change.
- Tab menu and palette expose a version-pinned destination picker. Empty source groups retain a recovery
  panel and surrounding frame without triggering Scratch startup; source/destination selection is explicit,
  with single-step Undo.
- RED-first policy tests exercise missing/stale arguments, grouped trees, selection, empty-source recovery,
  conflicts and no uncertain replay. Private workspace e2e checks real-core attribution and atomic Undo.
  Arguments and checked example: `recipes/move-tab-workspace.md`.
- Startup qualification fix: contribute the concrete `view/tabs-empty` declaration with ordinary extension
  content, like `view/tabs-settings`; no lazy creation in a move. Standalone bundled Integration and a startup
  unit regression first reproduced the missing provided view. Moves/Undo now change only the two layouts;
  replacement recognition includes the contribution's SDK-added owner metadata.

## Relay-78 common launch placement (2026-12-18)

- One extension-owned placement helper handles tab groups, pane splits, replacement and panel popups,
  shared by shell/program and agent launchers through public workspace transactions and show commands.
- Runtime/account popups retain the same frozen layout target. Stale targets refuse before spawn;
  late placement conflicts report the existing resource without replay. Restore keeps original view references.
- Terminal popups remain an explicit current-client capability refusal before spawn. RED-first policy tests
  cover nested placement, fences, popups, chooser retention, one-spawn failure recovery and restore consistency.
  Replace reports hidden resource execution separately and warns when its program is still running (or
  execution is unknown), without stopping it. Checked arguments and recovery: `recipes/launch-placement.md`.

## Relay-78 Pi launch model/thinking (2026-12-18)

- Pi RPC and terminal launchers accept independent bounded model/thinking overrides as literal native argv,
  preserving approved runtime configuration and both choice popups. Installed read-only help qualifies flags
  for Pi 0.87.0 and Pi 1.5.2; native model/account availability remains separately qualified.
- Results report requested settings separately from observed runtime session facts, including different,
  partial and unknown observations. No automatic configure, prompt or launch replay forces a match.
- RPC restore preserves the observed model/provider for normal login; bound account aliases/cutovers retain
  their existing selection path. Non-Pi launch overrides explicitly remain unsupported yet, not emulated.
- RED-first policy tests cover independent flags, validation before spawn, chooser retention, observed restore
  metadata, tier-1 literal argv and unsupported runtimes. First-trial idle configure remains an explicit,
  non-atomic fallback: `recipes/pi-launch-settings.md`.

## Bounded command discovery (2026-12-18)

- Add optional extension-authored description, JSON args schema and JSON argument examples through the existing
  registration/SDK seam. These are descriptive only: no invocation validator, schema fetching or example execution.
  Keep heavy metadata out of legacy rows, snapshots and command events; bound it per field, registering owner
  and total registry, with atomic replacement/rejection.
- Opt-in `command.list` pages combine exact-name/extension/prefix/text filters, preserve actual owner/availability,
  and use exclusive name cursors with a 32 KiB result bound. `vqro commands` prints one page; `vqro help <command>`
  reads one detailed row, keeps examples as JSON and treats shell quoting separately. Old-core replies without
  paging markers are refused, never printed as if filtered.
- RED-first SDK/core/CLI tests cover lean compatibility, metadata representation/depth/escaped bytes, owner/global
  budgets, extension aliases, ordering/cursors, bounded output, missing metadata and literal example text. Source
  guards pin the Arc-capture/encode-outside-lock boundary; cached charges and owner totals avoid re-encoding under
  admission. CLI regressions cover C1/bidi/format/separator escaping, error names and the post-escape output bound. Reuse
  the existing checked `tabs.close`/`workspaces.switch` trial arguments; source-only/private qualification, not
  installed-session evidence. Usage and limits: `recipes/command-discovery.md`, `spec/core-protocol.md`.

## CLI hello follows connection liveness (#137, 2026-12-19)

- Bound only connection establishment, not hello. An open connection waits for its hello reply and prints one
  `vqro: still waiting for the core…` stderr line after about 2 s; closure reports a plain error and Ctrl-C works.
  All tool CLI paths, including stop's previously separate hello deadline, use the same rule. Request deadlines
  and no-replay behavior remain unchanged; generic SDK/UI connection defaults are unchanged.
- Private fake-peer regression tests release hello only after the observed progress line, then complete every
  CLI command path. EOF and interrupt are event-controlled too. A virtual-clock RPC test covers waiting beyond
  the default RPC deadline, explicit caller cancellation, pending cleanup and connection closure. No live core
  or real session was used; native Windows remains unverified.

## Qualified extension-only releases (2026-12-19)

- `scripts/dev-install.sh --extensions-only` requires a clean qualified full-install baseline and an installed-input
  extension diff. Maps/defaults/suite inputs are read from the requested candidate Git commit, so historical pairs are
  independent of later checkout additions. Uninstalled docs/research/tests/scripts are ignored; mapped suites count as extension inputs. Mixed
  Rust/native/client/bridge/defaults or installed non-extension assets, unknown ownership, modified installed bytes and
  customized affected declarations refuse before publication.
- Existing package producers stage a complete read-only physical closure; manifest/syntax checks and a private fake
  core qualify it. One CAS workspace transaction switches affected declarations; existing supervisor reconciliation
  handles generations and respects safe mode/Off. Core epoch and open UI connections are not intentionally changed.
- Full installs stage/validate before publication, back up and replace binaries, require old shutdown, start the new
  core (or verify a TUI-started new-image competitor), then qualify its observed epoch and CLI-attributed transaction.
  Attribution preserves configured principals; non-matching TUI personas get an exact revert, not an Undo promise. Stopped/broken old images do not
  block recovery. Custom extras are carried/reported and hash-pinned without disqualifying the baseline. Historical
  destination+hash matches retire into the install backup (including the pre-map root-Python rule); no old script runs
  and no old snapshot is edited. Old immutable Undo bytes remain.
- No automatic pruning: report count/disk use. Explicit dry-run pruning retains current/resource/history references;
  destructive maintenance requires operator-confirmed quiescence, typed closure names, rename/recheck and a receipt.
  Installed Unit evidence still covers baseline bytes, explicitly NOT APPLICABLE to released versions; sealed testing
  code is unchanged. No input replay or new supervisor. Usage/limits: `recipes/extension-only-release.md`.
- Private Linux controls use a real TUI and actual shell installer: unchanged epoch/connection, affected-only generations,
  matching TUI Undo with unrelated history, safe mode, mixed refusal, CAS cleanup/lost reply/adopted-read retention, pre-publication
  failure, failed shutdown, stopped/broken old-image recovery, an open-TUI competing start and custom assets. Prune guards
  retain conventional installed/live core roots even without workspace metadata; unknown HOME/root resolution refuses
  destructive pruning rather than guessing. CLI tool-host selection/refusal and principal precedence are preserved, with
  no token passed to validation cores or receipts. A nonmatching running image and shutdown endpoint replacement have
  focused/private negative controls. Installer-class re-review and the lead's full merge gate remain separate; no live
  installation was run by this stream.

## Confirmed agent restart, stage B (2026-12-19)

- `agents.restart` / `agents.restart_all` provide pane/palette/Settings confirmation, a frozen agent list,
  bounded independent replacements, busy/unknown waiting, cancellation and per-agent reports. Pi keeps native
  history/session, account reference, observed model/thinking and the original pane via shared launch observation,
  explicit native resume, readback and CAS binding. Deferred registration has an explicit finish; effects never replay.
- A shipped native quiesce command checks idle/empty queue and exact session/model/thinking without a prior error;
  the bridge retains its admission gate through exit. Every default managed new/resume launch loads the guard,
  independent of optional testing. The separately risk-confirmed missing-guard path drains owned local UI
  admission and requires a causal native status round trip; no cached-idle stop is allowed. Without that capability
  it refuses plainly; other routes may still race the read/stop gap. Source reservations are exclusive across jobs,
  typed no-effect refusals release only their own admission, and unknown stops remain fenced. Reports identify the path.
- Stage B explicitly does not transfer launch-notice relations to/from a replacement. Relay-81 protected receipts
  remain unchanged. Exact pending inbox handover/name binding uses existing public coordination under a live owner
  callback; later completion offers an explicit owner move action in the pane/report. Claimed/inserted/unknown
  input never moves or replays. Partial and uncertain handover is reported, not retried.
- Full-install bridge/plugin fingerprints offer the bulk confirmation without automatically restarting agents.
  RED-first native API/Pi/bulk/inbox/install fakes and real coordination-engine composition cover the boundaries;
  private native-process admission and quick gates qualify the pin separately. No real session, core or install
  was touched. Protected continuity remains a separate decision, not a promise from this stage.

## Protected restart notice continuity, stage A (2026-12-19; qualification/review pending)

- Owner-approved narrow authority: a live owner callback records intent; verified Pi reserves exactly the current
  source's incoming/outgoing receipt/role set before stop. Protected quota escrow and prospective traversal bounds
  refuse before native effects. Immutable original receipts plus appended, slot-whitelisted source hops avoid a
  global physical alias or general transfer permission.
- The shared launch's function-local observed spawn result supplies the only successor witness. Exact native
  history/session/account/model/thinking readback precedes activation. The protected Pi journal supports explicit
  readback/CAS recovery after launcher loss; no stop/spawn or missing witness is replayed or fabricated.
- Existing protected inbox records, not another queue, hold genuinely live typed events during a parent hold.
  Only never-attempted fixed notices migrate, with unchanged content/event/origin/expiry. Ordinary and
  claimed/unknown/attempted input gets no new authority. Stable Off, current pause, explicit rearm and unrelated
  epoch/session/provider changes fence old intent. Concurrent parent/child activation works in either order.
- RED-first real-handler and actual notifier/coordinator fixtures cover reservation races, role/owner checks,
  immutable originals, positive retirement/spawn/readback, recovery without replay, current policy and one native
  attempt. Targeted suites are green; full pin, private gate/scan and relay-81-class review remain pending.
- Review deltas: old-core lineage is inspection-only and cannot prevent bootstrap; either parent/child activation
  order preserves its validated held fixed arm. Final metadata now has bounded reclamation:64 compact no-effect
  audit records with stable order; successful activation consumes its receipt-version snapshot; positive leaf
  retirement reclaims unreferenced lineage/final records in the existing sweep. Live/downstream/message references
  and uncertain reservations retain authority. RED controls separate each leak;600 cancellations, historical reload,
  chain retirement and every fixed-message reference are covered. Wider1470 tests pass (one explicit skip); these
  source fixes still require clean-pin qualification and independent review, not an install promise.
- Rebased onto relay-95 main299af636. Both weaker legacy routes retain exact protected owner/reservation/witness/
  readback boundaries and honest agents stop attribution. Direct arming records owner intent first; cancelled
  compact audit and fresh/unplaced recovery never replay effects. Focused composition/manifest controls128 PASS;
  wider tests, parent-named quick lane and one combined P1-P3/composition/resolution review remain pending.

## Supplied whole thinking, relay-101b candidate (2026-12-20)

- Approved bounded-fragment option implemented across Pi, Codex disclosed summaries and Claude supplied live /
  qualified-history thinking. Shared SDK grouping uses the existing record, aggregate, count and protected-control
  budgets; whole-group refusal/eviction stays explicit. No new native read, core operation or persistence guarantee.
- Thinking opens lazily from canonical records, verifies complete ownership/byte boundaries, offers full verified
  copy and bounded pages, and removes detail/copy on the final tracked caller-connection collapse. A small metadata
  LRU bounds missed closes; callback identity never comes from arguments. Existing popup/menu is the fallback. Backing
  records are display data, not missing native control inventory; input/admission/authentication paths are untouched.
- RED reproduced old 95 KiB losses on all three adapters. Native and real command/publication tests now check
  exact reconstruction, metadata-heavy source, UTF-8, streaming/end/restore, replacement, eviction/reset, stale /
  missing / foreign refusal, bounded pages, full copy and collapse. Genuine capacity loss remains separately tested.
- Source candidate and targeted qualification only: a fresh adapter-class review, exact-pin quick and integration /
  install are separate decisions. See `research/whole-thinking.md` and the normative `spec/agent-v0.md` projection.

## Sidebar selection, checkout identity and local counts (2026-12-21; relay-113)

- Approved presentation replaces the former current-label accent/bold override: `current_when` reserves a stable
  two-cell gutter; only its `*` marker is accent. The original label style stays unchanged. Selection remains the
  independent client-local band. Rust, OpenTUI and plain text share the marker shape (text has no colour).
- Workspaces project git's mutual checkout graph into one tree by common repository directory and real paths:
  saved primary checkout as parent, otherwise a deterministic saved checkout. Separately saved child workspaces
  appear once with their saved name, an `open` badge and remove action; limits/filters cannot erase them. Sidebar
  and switcher consume the same projection; saved membership, layout identities and removal authority are unchanged.
- Workspace/worktree badges count only their own layout and local unplaced agents. No repository-wide total is
  shown. Real private Git producer tests cover siblings, aliases, ordering, reachability, unique switcher IDs and
  one count per resource within each workspace; client cell tests cover marker styling and independent selection.
- Initial targeted Python and OpenTUI model/renderer suites pass. Exact-pin quick and private native checks in
  both clients remain release gates; this entry does not claim installation or live verification.

## Concise notices and one message queue per pane (2026-12-21; relay-105)

- relay-105: concise notices: warnings leave the conversation for a bracketed top-border problem button (status_chip@1; Problems list; prefix B), one general message queue per pane (folded "Queue · N" above the input, Tool-Use-style table, Edit on every not-yet-delivered row, Send again… with a named, "Don't send again"-default confirmation), plain status words ("Send option: Auto"), [Unzoom]/Esc back, tiny-pane Zoom/Details recovery, menu title lines (options_title/options_description), OpenTUI table parity, opaque inset dialogs. 

## Read-only Session inspection (2026-12-21; relay-110 session-only)

- Relay110 ships read-only generic Session inspection: separate exact reported id/native file, exact Copy path, explicit filename/id mismatch and local Pi `/session` before input admission. Saved details remain copy-only after endpoint removal/restart; missing paths/lifecycles are not invented. The known fixed-launcher restart refusal has a separate specific headline with full diagnostics retained. Open in Pi is explicitly omitted until shared cross-producer single-writer protection, gap invalidation and terminal-holder checks pass their own review; native export is also omitted. The reduced source passed fresh review,205 focused/popup/install controls, exact quick9/9 (Python5,120/64 skips), and a new-copy realHC/Core/SDK/Pi read-only check with cleanupPASS. The coordinator will restack/full-gate it at its install-queue turn.
