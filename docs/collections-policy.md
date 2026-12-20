# Helpers and Stack policy

The bundled `collections` extension organizes **ordinary view occurrences** in the generic
Stack layout. `layout/*.tabs` is the only authoritative child list. Its documents contain
parent/launch/work annotations, never a parallel order or child tree.

## Launch and placement

`agent_launch` prepares a default Helpers destination before spawn only when the public
`collections.observe` service is available. An absent/disabled service keeps ordinary launch
placement; installed helper modules alone do not activate policy. Explicit placement bypasses
this choice. When enabled, Helpers uses the actual direct authenticated SDK caller. A unique current endpoint principal,
or its core-tagged bridge terminal, identifies the parent; names, focus, cwd, environment
claims and supplied parent labels do not. A repeated parent occurrence requires explicit
occurrence context or placement. Layout paths retain their captured version. Parent annotations capture the exact view,
layout path and occurrence selector; an existing Helpers Stack does not bypass repeated-parent
disambiguation. A bound parent with **zero** placed occurrences (including a declared but
unplaced parent view) uses normal placement and reports “parent has no visible pane; not added
to Helpers”. Zero matches after an explicit stale occurrence selection is not this fallback:
stale context and multiple unselected parent occurrences still refuse before spawn.
Native parent restore follows that original view binding, never another alias
of the same resource. A supervised nested launcher is authenticated through the core envelope's
actual author/actor joined to `client.list`, preserving the effective principal and original
initiator instead of demanding that its extension actor equal the parent.

After one observed spawn, the existing launcher records its ordinary exact restart receipt
and performs its existing one-shot protected launch-receipt registration before landing.
`collections.observe` independently reads `coordination.notice.list` to verify that protected
receipt's exact current parent/child/host descriptors and initiating principal. An ordinary
restart document or caller-supplied receipt cannot substitute for this proof. Only then can
it declare the ordinary worker view and place it in Helpers in one version-checked transaction. The first child lazily creates Helpers beside that parent
occurrence. Appending does not select another tab, focus the child, collapse siblings or send
input. The normal agents extension owns that view's projection and composer.

An explicit placement always wins, including runtime/account picker round trips:

```json
{"placement":{"where":"stack","layout":"main","path":[1],"stack_id":"helpers-id","expect":7}}
```

`stack` joins existing `tab`, `right`, `below`, `replace` and `popup` choices. Stack placement
requires its stable ID and captured path/version; it cannot target a normal tab group.
It preserves existing children and fallback selection. Explicit placement does not create a
second worker or automatic second Helpers occurrence.

After Helpers was selected before spawn, a placement conflict, subsequently unavailable
collections extension or unknown transaction reply leaves the already-observed resource intact
and offers **Open existing resource**. It never repeats
spawn/session setup, sends a prompt, stops the host or retries a stale path with a new version.
Custom native restore presenters bypass new-launch placement altogether.

## Work and archive

- `collections.done` explicitly records `done by <authenticated actor>`. Runtime idle, settled,
  ended, delivery acceptance and transcript prose never imply work completion.
- `collections.archive` moves the whole child subtree under a collapsed **Archived** Stack.
  It keeps ordinary view references. A possibly-running/unavailable worker requires a
  Cancel-first confirmation naming source/destination and saying it will not stop execution.
  Confirmation pins both layout and annotation/binding versions.
- `collections.unarchive` moves the same child back to its origin and removes an emptied
  archive subtree in the same transaction. Order is read from the current layout, not a roster.
- These actions preserve all other child metadata and create no execution effects. Undo
  restores organization, not a stopped process, old draft, sent prompt or native session.

Workspace owner edits are attributed directly. Parent edits require the exact recorded
parent but **not coordination membership rights**: this is layout-only organization, not a
reporting relationship or grant change. Automatic landing needs the protected launch proof
and normal workspace-write admission; manual **Add existing…** needs only normal workspace-
write admission, just like moving an existing view. Transactions fence parent-annotation and
workspace-owner versions. Helpers ownership grants nothing and never changes reports_to/grants.

Terminal (tier1) workers use normal placement in this release, with the plain note
“terminal workers are not added to Helpers automatically; use Add existing”. The existing
protected receipt seam covers only the managed RPC launchers. Extending that seam to terminal
workers is a follow-up, not a weaker ordinary-document substitute. Manual Add existing supports
terminal workers (and ordinary existing views/resources) without launching or sending anything.

This intentionally revises parked v1's membership-grant guard: requiring coordination rights
for a normal layout move would prevent default Helpers landing without adding execution safety.
The launch receipt proves automatic parentage; it does not arm notices or grant authority.

## One presentation profile and output preference

Stack-title menu **Agent view…** and `collections.agent_view` edit the same record:

- profile: `agent-view`
- axes: `tools: summary|show`, `thinking: show|hide`
- defaults: `summary`, `hide`
- default Stack binding: `profiles: {"agent-view":"doc/collections/profiles/<stack-id>"}`
- record: `{"values":{"tools":"summary","thinking":"hide"}}`

History is ordinary conversation content, not a presentation axis or separate transcript section.
Restored and live conversation use the same headers/styles. The retired `history`/`history_label`
preference is ignored in old records; an optional one-time undoable cleanup removes saved values,
which stay ignored when cleanup cannot run or is undone. An actual omission may add one concise
informational notice; it is not required pre-submit context.

The nearest explicit Stack profile is shared by current/future agent descendants; a nested
Stack without a binding inherits. A missing/malformed selected record uses declared defaults.
No per-child preference copies, native model/account/thinking-level/input-mode settings,
execution changes or draft transfers occur. Commands without a unique occurrence show a
Stack picker instead of guessing from a repeated view ID. Standalone agent settings remain
with the agents extension. Clients resolve profile axes locally from one ordinary publication.

**Collection settings…** is the single output-density settings view. Its typed
`doc/settings/collections.expanded_tail_lines` is 1–100, default **10**. Future Helper bodies
request `tail + 4` rows (initially 14) for output/disclosure/input, with minimum 6. Changing the
preference does not overwrite saved/manual body sizes. **Apply to existing Helper bodies**
is an explicit, single undoable layout transaction. The agents publisher uses the preference
as its generic adaptive tail hint; local fitting and safety context take precedence.

## Upgrade and an explicit temporary-disable recovery

Defaults version 21 offers Collections once to a version-20 workspace. Declaration and defaults
ledger are committed together before the core opens its listener. An existing declaration is
preserved, including `enabled: false`; a recorded removal is not offered again. Dependency or
client-feature checks do not silently omit a default declaration.

For the fix-forward release after an operator temporarily disabled Collections, the install
handoff must **offer**, never automatically run, this separate step after the build's quick,
agent and upgrade-shaped typing qualification:

```sh
vqro run vqro.extension.enable '{"name":"collections"}'
```

Record its returned transaction in the install handoff so the operator can Undo it. This uses the
normal extension toggle and requires an existing declaration; it is not a defaults-version bump,
background migration, or permission to re-enable other extensions. A later user disable/removal
remains sticky on every subsequent upgrade. Enabling does not convert existing ordinary panes to
Stacks or replay native input.

## Restore, retention and fallback

Annotations fence the exact view/resource/native identity and an opaque extension-owned
binding version, mirrored in the ordinary view's `collections_binding` metadata. Display-only
title/fallback edits preserve that binding version; actions additionally CAS the freshly read
workspace view-entry version so a binding change between selection and commit refuses. A
resource or binding-version mismatch drops/refuses stale annotations instead of labelling a new
worker through an old view ID. This metadata is not authority or a substitute for protected
launch proof. Ordinary same-resource view writers preserve unknown/extension metadata:
`Agents.declarations`, tab resource navigation and the common explicit-placement writer merge
fields they do not own when renderer kind and resource match. A different kind/resource starts
from the new declaration instead of inheriting the old binding. Joined manual-add → normal
publisher/navigation → Done/Archive/Unarchive regressions cover these paths.

Confirmed native restore advances the binding version and exact annotation/parent bindings in
the existing restore/view-binding CAS transaction. Ordinary unrelated views receive no
Collections binding metadata; only an existing binding or an annotation touched by that restore
requires the token. The original launch annotation remains historical.
First-session observation only enriches unknown native fields on the same exact endpoint;
a known session/epoch change never follows a name. Hooks do not create a second restore
registry, replay launch-notice receipts or arm notices. Existing coordination routing and
launch-notice state remain independent of Helpers membership.

Retention walks all ordinary layout references, including collapsed/Archived children and
restore-paused bindings, retaining their ordinary resource/host recovery references. Explicit
Stop is the exception: an unavailable agent whose exact host reports `state: finished` and
`exit.reason: killed` is retired with `resource.forget_cached`, even while referenced. Normal
ended/gone-pane handling remains unchanged; no layout/view removal or repeated stop is added.
Other/unknown end reasons do not bypass reference retention. Historical Done/Archived annotations
may remain, but never keep that explicitly stopped agent resource alive. Collection annotation
documents are **not** a second retention graph. Through retention's existing timer,
unreferenced annotation/Stack/profile documents get the same **60-second Undo grace** as closed
resource policy (the existing test grace override applies). A returning layout reference cancels
expiry; at most 64 orphan documents are reclaimed per transaction. Exact-key CAS fences every
observed layout/view reference document, referenced settings documents, candidate document
versions and known-absent binding targets. If the reference guards exceed the core's 1024 limit,
optional cleanup defers rather than applying a partial guard set. Collapsed, Archived, restore-paused and repeated ordinary layout occurrences
remain references. Cleanup never removes views, native restore records or resources. An extension
restart restarts this grace rather than guessing an elapsed deadline.

After the grace, an older still-undoable layout transaction may restore ordinary structure without
reclaimed organization annotations; this is not an unlimited historical roster/parent-restore
promise. Existing exact-key preconditions also cannot detect an unknown **new reference key**
created in the commit gap: after the Undo grace that race can lose organization metadata
(archive/done state, Helpers owner/occurrence/restore association) or shared presentation
preferences. It never removes or changes layout, views, resources, execution or authority.
A generic prefix/key-set transaction precondition is a recorded follow-up, not implemented here.
Use ordinary Add existing/placement recovery rather than guessing missing parentage.
Disabling retention disables this optional cleanup policy too. Current safe mode and older-client
tab fallback work without a collection publisher.

Generic conversion/move commands remain owned by `tabs`: `tabs.convert_to_stack`,
`tabs.convert_to_tabs`, `tabs.migrate_to_stack`, `tabs.move_stack_child`. Collections contributes
Stack-title and child menu entries using `where: stack` / `stack_child`; the ordinary tab menu
owns conversion into a Stack. All clients pass the frozen Stack occurrence context.

## Verification boundary

`tests/test_stack_policy.py`, `tests/test_launch_placement.py`, and `tests/test_retention.py`
exercise policy/receipts/CAS/references with in-memory public primitives and no sleeps/native
sessions. Native restore qualification and joined two-window/renderer acceptance are separate
release checks, not established by these policy tests.
