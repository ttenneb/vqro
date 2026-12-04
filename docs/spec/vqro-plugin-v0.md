# The vqro plugin, v0 — contract draft

**Status: A1 review draft, not an implemented or qualified contract.** Source baseline: main
`188d51a7` (corrected from b898b06a; plugin-relevant sources unchanged). No runtime/native event coverage is granted by this document. A2 and runtime code wait
for coordinator-led contract review. Proposed schema/selection joins requiring review are called out below.

## 1. Scope and ownership

One **vqro package per runtime/profile**, with independently selected features, for Pi, pi1,
Claude Code and Codex. Linux/macOS are the first implementation phase; the human has directed native
Windows immediately afterward. Keep new code portable where free, with no new POSIX assumptions outside
the existing guarded layers. An unsupported tuple must say so, not imitate Unix. No other runtime is in v0.

This is packaging and policy over existing primitives, not another agent framework. Reuse:

- `agent_integrations*.py`: owner consent, exact Preview, private originals/receipts, descriptor-bound
  file operations, drift conflicts, individually atomic replacements and selective removal;
- the purpose-separated pane observation credential and `terminal.observe`;
- `session_observer*.py`, `identity_restore.py` and tier-1 identity-only restore;
- the existing tier-1 pull/handoff, testing and Pi account implementations;
- ordinary attributed workspace transactions and live `view.publish` for changing UI.

Core adds no plugin policy, native runtime host, process watcher, configuration store or new authority.
The existing rich agent-pane/bridge route stays first-class and is not replaced by this package.
Herdr's plugin is entirely independent: no Herdr environment, socket, assets, grants, configuration
entries or status are used as vqro evidence. Installation/removal never edits another plugin's nodes.

## 2. Stable names within this prototype

Runtime keys: `pi`, `pi1`, `claude`, `codex`; families remain `pi`, `claude-code`, `codex`.
Package ids proposed for review: `vqro.pi`, `vqro.pi1`, `vqro.claude-code`, `vqro.codex`.
Pi/pi1 may share reviewed source but have distinct native version/profile qualification.

The Settings page becomes **vqro plugin**. Keep existing command names
`agent-integrations.show|configure|add|prefer|preview|install|remove`, registry location
`doc/settings/agent-integrations`, installation journal location, profile ids and observation-status
capability. A cosmetic rename must not strand installed observers or introduce a second writable registry.
All non-family views advertised by a manifest must exist as neutral contributed entries at startup;
derived previews/status remain live content, not transactions per event.

## 3. Features and defaults

A default is a **requested configuration**, never proof of installation, qualification, authority,
a loaded native module, or activity. Missing/unknown feature ids do not activate anything.

| Feature id | Fresh install request | Native applicability | Additional activation needs |
|---|---|---|---|
| `identity_restore` | ON | All four runtime keys, only qualified tuples | Bound observation context; separate identity/lifecycle/resume qualification and fresh restore checks |
| `state` | ON | Pi native events; Claude/Codex only actual hook facts, marked partial | Bound observation context; per-event native qualification; no inbox grant needed |
| `inbox` | ON | Pi and qualified Claude pull; Codex UNAVAILABLE in v0 | Explicit installed-package launch selection, matching vqro launch nonce/endpoint principal and current receive grant |
| `testing` | OFF | Pi implementation first; other runtime mappings unverified/unsupported until reviewed | Selected launch, existing testing context/policy and qualified native registration; no new principal or policy inferred |
| `accounts` | OFF | pi1 1.5.2 only under current ruling; Pi0.87.0 unavailable, no shim | Selected launch, explicit nonsecret account selection and existing native account context; native runtime owns credentials/login/refresh |
| `shared_tasks` | OFF, locked in v0 | Reserved; existing separately loaded tools are not adopted | No activation in this release; reopening requires the human's tasking decision |

A runtime may declare a feature unsupported. Show the requested default and the reason it is inactive;
do not register a pretend Codex inbox, testing rule, provider or task tool. Per-feature switches never
change native models/authentication, workspace testing policy or coordination grants by themselves.
In particular, enabling the testing package component does not set `require_unit` or claim to veto prose.
Pi0.87.0 shows **not available on this Pi version** for accounts: its public registry lacks getModelOfType.
Pi1.5.2 has that API; do not extrapolate this support to another version, mode, platform or the new combined
package without its required evidence. No API shim or private session-manager fallback is authorized.

## 4. Installation, qualification and activity are separate

The UI distinguishes at least:

1. **Not installed / legacy observer / installed package version**: filesystem/receipt facts.
2. **Requested feature**: the approved selection, not an active capability.
3. **Native qualification** for the exact runtime, executable-prefix policy, version, platform, mode,
   package/assets and feature/event scope. Missing evidence => **installed, not verified**, never On.
4. **Context prerequisites**: no vqro pane, missing grant/launch context, missing native trust, reload
   required, or unsupported mode. These may keep a qualified requested feature inactive.
5. **Observed activity**: matching-revision native observations, never inferred from any of 1–4.

Installation-layout qualification (safe native discovery path and hook/config grammar) is distinct
from feature/lifecycle qualification. Reviewed code with unverified native events may be installed only
if its exact configuration mapping is supported; it still must not enable that unverified feature.
Unknown native config mapping means no native-file writes. Qualification is not a user-editable checkbox.

Existing Linux Pi0.87.0/pi1 1.5.2 observer evidence is narrow prior evidence, not qualification of this
new combined package. `extensions/observer-qualifications.json` explicitly excludes macOS and
Claude/Codex lifecycle/trust. The runtime inventories/reviewers must state which evidence can carry
unchanged and what composition/native runs are still missing. RPC proof never silently qualifies TUI,
or vice versa; an unreported native mode remains unreported.

## 5. Package manifest / asset catalogue shape (proposed)

Extend the existing measured catalogue, do not add a package manager. Proposed catalogue `v:2` keeps
`runtimes` and gives each runtime row a package, assets, supported install layouts and feature records.
A manifest is trusted shipped metadata, not executable installer logic or an authority token. A v2
catalogue also retains a validated `legacy_identity` v1 catalogue projection and its measured source
assets for profiles not yet upgraded. Replacing the package row must not silently remove legacy restore
verification inputs; this is bounded compatibility data, not a version resolver/package manager.

Illustrative shape; placeholders are NOT deployable hashes/qualification:

```json
{
  "v": 2,
  "runtimes": {
    "pi": {
      "package": {"id": "vqro.pi", "version": "0.1.0", "asset_revision": "<measured bundle revision>"},
      "version_query_argv": ["{executable}", "--version"],
      "qualified_prefixes": [],
      "assets": [{"path": "<relative packaged entry>", "sha256": "<measured digest>", "role": "entry"}],
      "install_layouts": [],
      "features": {
        "identity_restore": {"default": true, "support": "candidate", "needs": ["pane_observation"], "writes": ["native_entry"], "qualification": []},
        "state": {"default": true, "support": "candidate", "needs": ["pane_observation"], "writes": ["native_entry"], "qualification": []},
        "inbox": {"default": true, "support": "candidate", "needs": ["selected_launch", "launch_principal", "receive_grant"], "writes": ["native_entry"], "qualification": []},
        "testing": {"default": false, "support": "candidate", "needs": ["selected_launch", "testing_context"], "writes": ["native_entry", "testing_assets"], "qualification": []},
        "accounts": {"default": false, "support": "unsupported_on_pi_0_87_0", "needs": ["selected_launch", "account_context"], "writes": [], "qualification": []},
        "shared_tasks": {"default": false, "support": "locked_off", "needs": [], "writes": [], "qualification": []}
      }
    }
  }
}
```

`needs` above are **local package preconditions**, not new core capabilities. Runtime owners review
and enumerate their actual preconditions; no invented authentication flow is implied by these names.
`writes` names are fixed native-layout operations understood by the existing planner, not arbitrary
paths/shell fragments from a manifest. The resulting Preview must expand them to exact paths,
owned edits, executable words, hashes, modes and private receipt/backup locations.

Each install-layout record binds runtime/version/platform/mode and reviewed native config grammar.
`install_layouts` reuses existing Assets._qualified evidence grammar PLUS exact runtime/asset_revision
and approved prefix declaration. It is write-layout evidence ONLY: truthful fixture-only/source-reviewed
layout evidence may admit explicit Preview, but NEVER feeds feature_projection, lifecycle/resume or
native-loaded admission. Keep native_execution truthful and resume unqualified unless independently
established. Match the ACTUAL queried version/platform/explicit configured mode; missing, ambiguous or
unknown layouts refuse before Preview capture/probe. No first-row/version guess or digest shortcut.
Each feature qualification binds the measured package/component bytes, exact native tuple, tested
events/negative cases, receipts, reviews and gate evidence; lifecycle and exact-session resume stay
separate subclaims. Evidence records its feature-combination/composition scope; independently qualified
modules do not automatically qualify a new combined callback order or flag combination. Source-reviewed
isolation/composition controls and the required native evidence must cover selections offered as On.
Package version is a display/release identifier, not a digest or compatibility proof.
Use source-relative evidence references plus measured hashes, never local home/scratch paths.

## 6. Registry v2 and shared identity projection (review decision)

**Proposal:** upgrade the SAME registry to `v:2`, rather than reinterpret `integration:"identity-only"`
as permission to enable unrelated features. Old consumers reject v2; they must not silently ignore
new feature revocation. Add version-aware parsing/projection to the existing shared validator, not
separate approximations in Settings, launchers, observer and restore.

```json
{
  "v": 2,
  "profiles": [{
    "v": 2,
    "id": "pi-default",
    "revision": 1,
    "family": "pi",
    "runtime": "pi",
    "executable_argv": ["<approved literal executable>"],
    "config_dir": "<explicit native config directory>",
    "native_mode": "tui",
    "integration": "vqro-plugin",
    "enabled": false,
    "installed_asset_revision": "",
    "package": {"id": "vqro.pi", "version": ""},
    "features": {"identity_restore": true, "state": true, "inbox": true, "testing": false, "accounts": false, "shared_tasks": false},
    "preferred_resume": false
  }]
}
```

The v2 `profiles` array may contain validated legacy v1 records alongside v2 records; unchanged legacy
records retain their identity-only meaning. Unknown or structurally mixed record versions refuse.
`package.version` is empty before an applied package; UI installed version still requires receipt evidence.

`enabled` is the authoritative package admission gate, published last; it is not a liveness or grant
claim. `features` is the last applied request, not unchecked UI draft state. Installation/effective feature
qualification comes from the exact measured catalogue/receipt, not user-supplied booleans. The existing
safe ids, revision bounds, profile count bounds, literal argv and exact config-root mapping rules remain.
Unknown schema/feature/qualification values fail closed for that feature; malformed authoritative data
never prompts a filesystem repair. No credentials, messages, native settings or originals enter this doc.

The shared **identity projection** accepts a legacy v1 identity-only profile or a validated v2 profile
whose enabled+identity_restore gates and exact identity qualification pass. It supplies the existing
identity/restore consumer fields, including separate lifecycle qualification. It does not broaden packet
root/mode/session rules or turn state/inbox evidence into identity evidence. Existing record-version AND
registry-version restore fencing remains mandatory. A v2 reader must not manufacture eligibility from a
v1 installed receipt, package default, native state, PATH match or alias.

The same validator exposes a separate **state projection**: current package enabled, matching
profile/revision, requested state and exact state-event qualification are required. It does NOT require
identity_restore, lifecycle/end or resume qualification. Identity OFF + state ON works without creating
identity/restore eligibility; state OFF rejects state even when identity is ON. Session metadata used
only for state correlation never becomes a restore selection. Legacy v1 projects state OFF.

### Installed tuple provenance (A/C implementation clarification)

New v2 applied profiles carry `installed_native_tuple={runtime,version_stdout,platform,native_mode,
activation_source:"installed",profile_revision,asset_revision,executable_identity}`. It is mirrored from the private verified
install receipt only after explicit Preview's native --version/config-layout/qualification match and final
asset verification. It binds the CURRENT profile revision and measured asset revision. Missing/stale
mirror => inactive v2 projection, never choose the first catalogue candidate or trust a payload flag.

A's `installed_facts` selects that explicit CONFIGURATION/install-time provenance; it is NOT attestation
of the running CLI version after a user upgrade. Consumers label this limit and do not claim current-process
version proof. Packet consumers MUST also pass the actually reported native mode (missing mode refuses,
not inferred TUI) and actual event to the projection. Where the runtime reports its version natively in observed events (Pi), consumers compare it: mismatch
makes the feature inactive with "runtime version changed since install, re-verify"; missing expected native
version stays unknown/inactive, not inherited from configured data. Where the hooks do not report it
(Claude/Codex), UI explicitly labels the version "as installed". No real --version execution occurs
before resume or outside explicit owner Preview control. The catalogue version_query_argv descriptor
check remains a NON-executing shape/prefix check; it does not attest current CLI version. Current source/version proof, when available,
must agree; unknown/new-version tuples never inherit a native qualification. Launch/restore uses C's fresh
installed/backend asset checks and independently guarded native semantics; metadata does not replace them.
`executable_identity` is an ordered list for EVERY approved executable-prefix file (loader AND script
when a pair is used): `{canonical_path,size,mtime_ns,sha256}`. mtime_ns is an exact decimal string, not
a potentially rounded JSON/JS number. Capture resolved identity using bounded reads at approved install,
retain it in private receipt and public mirror; no callback reads or copying native executables. Before
any Claude/Codex native resume, the existing BACKEND-verified path compares the complete identity set;
missing/changed path,size,mtime or SHA means "runtime changed since install, re-verify" and UNKNOWN/plain
shell BEFORE dispatch, never resume or a post-dispatch retry. Legacy data with no such proof cannot
magically acquire it; explicit re-verification is needed for those new restore paths.

Legacy profiles use C's existing exact read-only legacy installed-snapshot source, not catalogue enumeration
as new evidence. Injected package-bound claims instead use the durable declaration's `plugin_native_tuple`
from its admitted launch snapshot (source injected), not environment/request arguments. No producer profile
I/O/version probing is introduced.

The whole registry version participates in Preview and restore cuts. Any selection/package/asset change
increments profile revision. Invalid schema mixtures remain visible as unsupported; no silent
normalization, config-root substitution or startup migration.

## 7. Dormancy and authority

The installed entry performs only bounded in-memory checks before activating anything. Without an
explicit vqro endpoint and required pane context it returns: no filesystem reads/writes, logging,
subprocesses, discovery, scans, model/provider calls, credentials or timers. Native loading of the entry
file itself is the runtime's action; no additional profile/activation reads are allowed by plugin code.
Optional modules with filesystem/auth/provider side effects must not be eagerly imported before their
gates. Errors/unknown flags must not turn an inert package into an input interceptor.

Identity/state use a fresh purpose-separated observation hello, validated exactly as existing observers.
Baseline observers suppress VQRO_AGENT launches. Installed selection must deliberately choose the
appropriate single identity/state lane, not blindly call the old factory and silently lose installed-launch
coverage. Grant-channel session bookkeeping needed by inbox reconciliation is separate and cannot
qualify restore when identity_restore is OFF.
That connection can only publish bounded opaque metadata. It cannot read the registry, inspect workspace
state, send input, create an endpoint or obtain grants. Do not fall back to ordinary hello credentials.
Already-loaded metadata producers may still emit after revocation; consumers reject current disabled,
stale-revision or unqualified features. This is not stop-before-wire confidentiality.

Inbox requires **all** existing launch facts: VQRO_AGENT, the connection-known launch principal,
matching launch nonce/declaration and current receive grant, plus explicit selection of this installed
package for its installed entry. An injected fallback uses only its injected handlers and still retains
the durable package-policy binding described below. Environment strings and feature flags alone are not authority. Hand-started agents never
get an inbox, receive grant, Unpause or team adoption from this plugin. Preserve existing framing,
claim/reconcile/report, safe-point and no-replay semantics.

**Required shared admission join:** the launcher's durable terminal declaration binds plugin
profile/revision/package independently of caller arguments and environment. The authenticated grant-known
principal/terminal selects that declaration. If package-bound, missing/mismatched caller context or a
changed `injected` marker NEVER selects legacy policy. Unknown/malformed binding or missing/invalid
launch declaration denies NEW claims; only a positively validated genuinely unbound legacy declaration
retains existing legacy policy. An installed-profile launch remains package-policy-bound even when
missing/stale/unqualified installed bytes force per-launch injection. Packaging selection cannot erase
current inbox OFF, disabled package, revision withdrawal or qualification failure.

At the shared server-side pull admission point, fresh-check this durable binding against the authoritative
registry before NEW claims, alongside existing receive permission and native declaration validation.
Owner/callsite: **stream A**, `coordination_engine.take` after existing receive/native lookup, using
`coordination_policy`'s native declaration resolver for `doc/agents/terminals/<rid>`. Resolve/fresh-read
ordinary configuration with the existing workspace.get/snapshot public primitives; commit claims through
the existing coordination operational-store path. One implementation serves all runtimes; producer-side
flags or a new wrapper callers can bypass are insufficient. No new core API, grant, magic context
argument or identical-value CAS fence is introduced. B/C/D supply their declaration/selection wiring
through the shared launcher owner; nobody else edits coordination_engine.

Durable declaration field `plugin_binding` carries `{v:1,kind:"package",profile,profile_revision,
package_id,asset_revision,selection:"installed"|"injected"}` for a package-policy-bound launch. It persists whether its packaging selection is
installed or injected. Current feature requests/qualification are re-read, not trusted from a historical
feature snapshot. Missing binding is NOT by itself proof of legacy: declaration validation must establish
a genuinely legacy/unbound launch; malformed/unknown package-policy records cannot downgrade by
omission. The concrete shared declaration schema is owned with the launcher/validator joins below.

Preserve existing operation lookup, receipts, reports and reconciliation for ALREADY-admitted claims;
feature withdrawal must not strand their ledger recovery or replay an uncertain insertion. Existing
principal/grant checks on those operations are not weakened. Claims admitted before the current policy
cut retain their existing semantics; no universal atomicity across native input/setting changes and no
stop-before-wire promise. Required negatives cover valid receive grant plus package-bound launch with
omitted package args, malformed binding or injected marker after OFF/revision change; required positives
retain unchanged unbound legacy and already-admitted recovery.

Per the assignment, v0 hand-start activation is identity/state only. Testing/accounts use only selected
launches and their existing explicit contexts and separately qualified native APIs. A pane
credential is never converted into the ordinary principal/context they need. Missing context => inactive
with a reason. No side-channel owner/supervisor identity or credentials are inherited as a fallback.

## 8. Metadata routing and partial state

Keep identity on existing `agent-session` packets/consumer semantics. State uses a separately versioned
opaque stream (proposed `agent-state`) through the SAME observation primitive; no new core transport/capability is needed. Current agents.status is owner/launcher-principal-only:
a hand start MUST NOT call it, enable pull to reach it, or adopt owner credentials. Extend the existing
observation consumer to validate the pane-bound state facts, publish them in its live status, and let the
existing agents/UI projection consume that data without changing the agents.status authority check.
The current reporter's identity-only whitelist needs an explicit bounded state whitelist, never entry into
the full Claude transcript/files/waiter path.

Candidate payload inside the existing terminal.observe envelope, for runtime/generic review:

```json
{
  "v": 1, "profile": "<id>", "profile_revision": 1,
  "family": "pi", "native_mode": "tui", "native_version": "0.87.0", "root": "native-root",
  "writer": {"id": "<bounded producer nonce>", "seq": 1, "ordering": "unreported"},
  "event": "<actual native event>", "state": "running",
  "coverage": "partial", "session": {"id": "<native id>"}
}
```

Both identity and state carry `native_version:string|null`: Pi uses the exact public runtime SDK VERSION
export (the same constant as native --version), NOT ctx/session-format version, package.json reads, argv,
a probe or installed metadata. Missing/unknown is null and leaves Pi inactive. Claude/Codex hooks retain
null when unreported. C passes native_version and actual mode to A's shared selector for comparison.
State vocabulary is existing running/requires_action/idle plus unknown; native_mode may be not-reported.
Exact native event-to-state mappings and session/writer availability must be accepted from B/C/D inventories,
not invented to populate this example. A missing native id or stronger state mapping remains unknown. Pi
settled is not agent_end; Claude Esc may leave working stale; Codex Stop is not definitive settled idle.
Pi mapping uses native agent_start -> running, agent_settled -> idle and extension ui_prompt_start ->
requires_action. ui_prompt_end samples native ctx.isIdle (idle if true, running if false), NEVER assumes
running; session_start likewise samples current native state rather than assuming idle. Missing/failed
native sampling stays unknown. Extension-UI coverage is partial, not every native permission/login prompt.
Writer means **bounded producer scope**, NOT OS/runtime/native writer identity. Independently invoked
Codex/Claude hooks may generate a fresh producer nonce with seq1 for each invocation; ordering is
unreported. No persistent counter, file workaround, PID/clock inference or native predecessor is invented.
An in-process producer may report only its own callback order, never a stronger native global order.
Display the last RECEIVED hook fact as partial, not a globally ordered/current-state guarantee. Core
receipt seq is not native lifecycle seq. Root/subagent classification uses native agent_id BEFORE that
field is discarded; child observations never become the pane's root.

Codex0.170.0 initial source-permitted table (still requires native package qualification):

| Native hook | Reportable fact | Generic state |
|---|---|---|
| SessionStart | Native root session metadata/source | unknown; no activity inferred |
| SessionEnd | Native matching end, reason other | unknown/end metadata, not reusable idle/crash classification |
| UserPromptSubmit | Submission hook reached | unknown + partial hook label; another hook may block execution |
| PermissionRequest | Permission hook reached | unknown + partial hook label; not proof of subsequent user wait |
| Stop | Stop attempt reached | unknown + partial hook label; never settled idle |
| Interrupt | Native interruption hook reached | unknown + partial hook label, not session end |

Other phases may remain unoffered; if later included, they report only their native phase. Prompt,
last-assistant text, tool arguments/results and transcript contents are excluded from metadata.

State records carry core-derived pane provenance plus profile/revision, producer scope/native event and the
qualified scope. Correlation reuses existing native-root/session ambiguity rules; multiple writers do not
become an inferred foreground winner. `state` alone grants no identity, lifecycle or restore eligibility,
even if session metadata is needed for correlation. Missing/reordered/gapped evidence remains unknown.

State ordering scope is `(core epoch, binding, producer ID)`, NEVER native session. An initial writer
sequence greater than 1 or a skipped position is a gap; a contiguous session change is NOT a gap.
Bound core/resource high-water marks, producer high-water marks and retired-binding tombstones survive
row replacement, rejection and revocation within the consumer's ordering state. A packet at/below a
high-water mark, or from an older binding/epoch, is ignored BEFORE any clearing or revival. A rejected
NEW packet still advances the applicable fences and leaves unknown state; the same native writer
position must not reappear as fresh after revocation. Bounds fail closed, never evict-to-fresh.
Recovery is conservative: a fresh producer at sequence 1 may recover under current admission; no
invented complete-snapshot bit or native-global-order guarantee is introduced. These are volatile
observation ordering fences, not new runtime persistence/lifetime guarantees.

Pi reports only real native events. Claude/Codex display the hook name/covered transitions and **partial**
coverage, never screen detection or idle inferred from silence. Do not map a hook to a stronger state
than the native inventory proves. Identity and state share the bounded nonblocking observer work budget, but have SEPARATE stream-scoped
writer incarnations/counters: agent-state never consumes an agent-session sequence position. State-only
NotApplicable never emits identity Unknown/gap. State coalescing/cancellation cannot cancel identity or
shutdown work. Identity/shutdown is serviced FIRST; only bounded remaining state work is allowed, never
a state queue that delays/starves identity. Qualification covers contention/lost second packets and
shutdown within the existing200ms total observer budget. No retry, background worker, persistent counter,
watch loop or deferred filesystem workaround is added to conceal a lost fact.

## 9. Native writes and one entry point

Reuse existing ownership-aware planners and approved literal executable prefixes. Runtime owners must
confirm native discovery/merge grammar at qualified versions before finalizing entry paths.

The table pins the target footprint; a layout remains unavailable until its platform/version grammar and
backend verifier are qualified. The existing one-file allowlist must be expanded ONLY to this table, in the SAME native-writer change,
never bypassed. Until platform accepts this table, work may start only on inert/schema/registry/consumer
parts, NOT native-config writers.
Let `P` be the selected native config root and `S` the selected private state root. `B` below is a safe
measured bundle-digest directory key, NEVER an arbitrary registry revision string used as a path.

| Runtime | Target/asset placement and removal | Must NOT do |
|---|---|---|
| Pi/pi1 | `P/extensions/vqro/index.ts` is the ONE child-package native entry, containing a bounded binding/config snapshot; reviewed helper/modules in `S/integrations/packages/<package-id>/B/`. On remove, delete only unchanged owned native entry; preserve siblings and retained helper bytes | Create root extensions/index, autoload feature files separately, expand aliases, alter auth/models/sessions, or callback config reads |
| Claude | Owned nodes only in `P/settings.json`; measured shared reporter/full-hook assets in the versioned private package tree above; selected event union has one activation owner. Remove only unchanged owned hook nodes; retain executable bytes | Replace hooks maps, erase other plugins, infer unsupported events or enable inbox for hand starts |
| Codex | Owned nodes only in `P/hooks.json`; same versioned measured reporter tree. Identity OR state selects SessionStart/SessionEnd; state adds UserPromptSubmit/PermissionRequest/Stop/Interrupt, ONE combined command per event. Remove only unchanged owned nodes; retain executable bytes | Bypass native trust, synthesize review hashes or silently enable managed/disabled hooks |

For Codex0.170.0, `[features] hooks` defaults TRUE: vqro writes nothing to config.toml. If explicitly
false, show the manual enable step rather than overriding it. Native hook-review/trust stays the user's own
step, including review consequences of changed owned definitions; no native trust hash is synthesized.
No `config.toml` writer is added here. Until native prerequisites are observed through the qualified path,
show awaiting native enable/trust, not On. No automatic login or sign-in is part of install.
Codex inbox is **not offered in v0**: show "Codex has no native idle wake; not offered in v0". Source-level
additionalContext at SessionStart/UserPromptSubmit is not an autonomous inbox; do not offer a misleading
safe-point-only mode or port Claude's Notification/asyncRewake machinery.

Legacy footprint remains `P/extensions/vqro-session.ts` and `S/integrations/bin/vqro-session-report`.
Migration may remove an unchanged legacy native autoload entry after the replacement verifies, but must
RETAIN the legacy shared reporter AND measured legacy source/catalogue bytes needed by unupgraded
profiles/cached code. New package versions use new immutable measured asset directories: withdrawal is
not permission to delete/overwrite shared executable/modules that old native code may still reference.
Removal reports retained code assets explicitly; no automatic garbage collection/unload proof in v0.
The package subtree is NOT a wildcard write grant: only the finite authenticated manifest asset list
(exact relative path, role, measured hash and platform access policy) is writable, within existing byte/
count limits. Reject absolute/traversing/linked/duplicate-alias targets and unlisted helpers. C's installed
snapshot and backend verifier cover the identical complete list. Pi helper roles are identity/pull/testing/
account modules and explicit testing-helper closure; Claude roles are metadata reporter/full-inbox hook;
Codex is the shared reporter with its registered decoder. No arbitrary native-profile helper directory.

The native Pi child directory `P/extensions/vqro/` has exactly the one expected `index.ts` entry;
extra package.json/index.js/other source/subdirectory/link refuses both front-end snapshot and backend
verification (UNKNOWN/plain shell). Membership is set equality from the retained directory FD, not
just reads of expected names. No deleting/replacing the human's extra entries or discovering a shadow
entry. The eight helper assets live in the separate immutable private tree, not this native child.
The writer has no target grant for persistent extras in the native child.

Permissions are platform-tagged native policy, not shared POSIX masks. Existing Linux/macOS rules retain
owner-private state directories/data, executable reporter access and native-config original modes;
Windows next-phase needs equivalent handle/ACL/execution checks, not a numeric-mode translation.
Runtime owners supply the native command execution grammar; A's existing planner owns final literal
argv/quoting. D's pure fragment builder receives that admitted command descriptor and never invents
another shell/Windows quoting layer. Shell/execution ownership must be qualified separately per platform. Reuse the opaque core endpoint/
transport abstraction: no Unix socket or shell assumption in public DTOs, no endpoint discovery/Herdr
fallback. Metadata-only errors/timeouts exit neutrally for the native hook and never block input/approve
permissions/kill the runtime; only the reporter's own bounded helper work may be cancelled. Granted
inbox/testing/accounts retain their separately qualified native semantics (including existing explicitly
selected-account fail-closed input safety), never inherited by the metadata lane. Windows next phase
must inventory native hook argv-versus-shell execution/quoting, endpoint/handle semantics, permissions
and neutral hook-exit behavior before a writer/layout is enabled.

Preview lists exact operations per selected feature, including shared assets and registration overlap.
Turning a feature OFF may still leave shared entry/assets needed by another feature; deleting a file is
not revocation. Existing unsupported Claude raw-root guard, Pi autoload-conflict checks, shared-root
collision/preferred-profile rules and edited/moved owned-hook conflicts remain in force.

## 10. Install, feature change, removal and uncertainty

Only the core-known owner can approve native mutations. After local serialization take a fresh,
nondegraded owner/profile/version cut before private/native access. No eager version probes at startup;
PATH discovery is a recommendation, never installation or qualification. Preview alone may run the
existing bounded, sanitized literal `--version` query; it reads only the selected supported profile.

- `preview {id, features?:{...}}` creates a private one-shot consent plan. Omitted flags use current
  applied selection (or fresh-install defaults); unknown/nonboolean flags refuse. No native write.
- `install {token}` consumes exactly that plan after all identity/digest/mode/parent/profile/version
  checks. A feature switch opens this Preview/Apply path, not a direct enabling registry write.
- Render the requested feature set as constants in the owned native entry/config at install or feature
  change, covered by its exact digest; the plugin never reads registry files for feature admission.
  Inbox remains fresh server-enforced (real receive grant plus Coordinator.take package policy).
  Client-only testing/accounts take effect at the next agent start. Settings re-renders the entry and
  says **"applies when the agent restarts"**; a running agent keeps its loaded set. This is not a stop
  promise. Raw observations remain consumer-gated; clients never infer qualification.
- For update/migration/feature changes, first confirm public withdrawal of the old revision before
  file/lock effects, then reuse existing durable originals/receipt and individual atomic replacements.
  Publish the new enabled revision only AFTER all required files and receipts verify.
- Internal `Store.preview(...,update=True)` is an explicit v2-only, newer-revision path, not a
  receipt bypass or implicit legacy migration. It fixes runtime/argv/config/mode identity; retains
  the authenticated original backup and CAS snapshots; the SAME retained receipt snapshot supplies
  derivation and the Apply/under-lock CAS base (never reread human drift as a new base); requires every old native target in the plan;
  derives hook removals/additions as owned spans, never generic private-file diff. Install confirms
  old-revision withdrawal before Store file/lock access, rechecks retained sources before AND under
  the lock, then reuses normal originals/receipt/enable-last handling. Uncertain enable never replays.
  Human foreign-node/mode drift makes later cleanup selective; it never restores an older private
  original over that drift. Original backups/shared code remain retained for inspection.
- `remove {id}` confirms public disable/revision withdrawal BEFORE even private lock creation. Unknown
  acknowledgement stops all further filesystem work. Remove only unchanged owned nodes/bytes; preserve
  human edits, moved registrations, other plugins and exact private originals/modes.
- Unknown final enable ACK permits neither filesystem compensation nor native/command replay. Failure
  cleanup first requires confirmed withdrawal and uses retained admitted/last-owned CAS snapshots,
  never a fresh human edit as permission to overwrite it. Partial/conflict states stay inspectable.

There is no multi-file atomicity or continuous ownership guarantee. Running native code is not forcibly
unloaded/stopped/restarted. UI explains configured/current revision versus loaded old revision and the
native reload needed. Disabling/removing must not claim wire silence, cancelled in-flight work or an
agent's exit. Existing explicit coordination pause/revoke controls remain available for granted agents.

## 11. Migration from #244, never implicit expansion

Legacy v1 registry/receipts stay readable by shared validators and remain identity-only until an explicit
upgrade Preview/Install. No startup writes, aliases or automatic native reload. The migration plan:

1. Identifies the exact legacy profile, approved config root, owned entry/spans, original backup and
   current receipt; edited/unknown legacy content conflicts rather than being overwritten.
2. Preserves profile id and explicit runtime/config/argv choice; increments revision; selects the new
   measured package. **Only identity_restore is requested ON** (or remains OFF if legacy disabled).
   State/inbox/testing/accounts/tasks stay OFF even though fresh-install defaults differ.
3. Shows removal/replacement of the old owned autoload entry or hook nodes, and guarantees one selected
   entry path at verified completion, not concurrent legacy and new feature registrations. In-progress
   multi-file writes do not claim atomic native autoload; public gates stay withdrawn and native cached
   registrations may require reload. Private legacy activation metadata is
   custody only, never authority; retain required originals/journals rather than rewrite unknown schema.
4. Applies the withdraw-first/enable-last sequence above, updating the same registry to v2 in place.
   Any other legacy profiles remain represented/readable with their original scope, not silently upgraded.

Old builds seeing v2 are unsupported/inert, not safe downgrade installers. Recovery/removal needs the
new shared validator and retained originals; never replay an old Install token across schema migration.

## 12. Tier-1 selection without duplication or replay

This changes existing Pi/Claude tier-1 preparation only; Codex gains no fabricated pull launcher.
Before dispatch, tier-1 preparation chooses installed **only if** the exact package/profile/assets/feature
selection is current and usable on the execution host. A local receipt is not proof about another host.
Otherwise it may retain today's per-launch packaging/injection, but a package-bound launch retains
its authoritative package feature-policy cut and durable binding through that fallback. `injected` changes
packaging, NEVER the policy class; OFF/revocation cannot become legacy ON because installed bytes are
missing/stale/unqualified. A genuinely unbound legacy launch keeps its existing behavior. Never spawn
once then relaunch as a fallback after an unknown outcome; existing pre-dispatch-only fallback rules remain.

Fallback/activation matrix (runtime marker is not the server policy source):

| Case | Native activation owner | NEW inbox claim policy |
|---|---|---|
| Current installed package, feature ON/qualified | Installed-selected entry only | Durable package binding +fresh current feature policy +real receive grant |
| Installed package, inbox OFF/disabled/revoked | Installed entry cannot enable inbox | Refused/held, never injected legacy ON |
| Missing/stale/unusable installed bytes for a package-bound launch | Injected packaging only if existing pre-dispatch rules permit, retaining the SAME binding/policy cut | Refused when OFF/unqualified/stale; valid current ON still requires all original grants |
| Genuinely unbound legacy injected launch, VQRO_AGENT and no marker | Installed global entry stands down entirely | Existing positively validated legacy policy unchanged |
| Genuine hand start, no launch indicators | Installed metadata lane only | No inbox, principal, receive grant or team adoption |
| Missing/malformed/unknown required selection or durable context | No guessed alternate activation owner | NEW claim refused; no optional-argument downgrade; admitted recovery unchanged |

A non-authority launch-selection marker distinguishes `installed` from `injected` and is the SINGLE
activation owner when global hooks and per-launch settings coexist; native hook merging/dedup is not assumed.
Proposed concrete marker: `VQRO_PLUGIN_SELECTION` is bounded nonsecret JSON, either
`{v:1,source:"installed",profile,revision,package_id,asset_revision}` or `{v:1,source:"injected"}`.
The installed binding and current launch declaration must agree with the installed selection; malformed,
stale or mismatched selection never activates grant-only features. Under `injected` the installed global
entry stands down before registering ANY duplicate feature handlers. With no selection AND no launch indicators, only the genuine hand-started metadata lane is eligible.
No selection plus VQRO_AGENT/VQRO_TIER1_LAUNCH or a legacy granted launch makes the installed global
entry stand down; it must not duplicate legacy injected handlers or reinterpret a legacy launch as a
hand start. Existing injected code needs no new marker to retain its behavior.
This marker expresses selection only, not proof of a native root or a defense against copied environments;
existing launch binding/principal/grants remain mandatory.
Installed inbox/testing/account launch wiring checks that selection; legacy injection must not load the same
handlers again. The installed package's identity/state can still run for a hand start with pane context,
but its inbox cannot. B/C review exact marker/nonce/declaration handling, autoload precedence and restored
bundle custody before code. Pi supports a CHILD extension directory with index.ts/index.js or explicit package
entries; NEVER create a root extensions/index or root manifest that suppresses unrelated sibling discovery.
Testing's default factory performs filesystem/helper resolution: do not invoke it while OFF/inactive, and
package relocation must use explicit trusted helper selectors instead of its old relative-path heuristic. Existing agent-pane bridges and independent user-loaded extensions are not
silently rewritten. For an installed-selected package, old pull's unconditional native status emissions
must not bypass state OFF or duplicate the pane-observation state lane. Feature OFF also prevents old
per-launch testing/account injection from silently re-enabling it; incompatible selected account flags
must refuse before spawn rather than bypass OFF. Inbox may retain native session bookkeeping for its
ledger, but installed-package-origin restore still checks the current identity_restore gate. Missing
installed features must be visibly inactive; do not bypass an explicit OFF selection by injecting that
same feature from the legacy path.

Saved-session restore proof is **custody + name/root binding, NOT transcript content**. The dedicated
restore guard hashes only the exact observed bytes of the approved named file: Claude
`config/projects/<project>/<uuid>.jsonl`, Codex `config/{sessions,archived_sessions}/rollout-*-uuid.jsonl`,
and Pi's existing exact saved file. It never parses, retains, summarizes or publishes transcripts,
and never scans other sessions to guess a match. This is not installer/metadata-lane session access.
A digest is not native capability, liveness, identity/state promotion or qualification. Changed
bytes/name/root fail the pre-dispatch guard (UNKNOWN/plain shell); no native retry/replay is implied.

## 13. Acceptance and review gates

Before A2/runtime code: review v2 registry/projection, per-feature gate enforcement and launch deduplication;
B/C/D supply native event/config inventories and exact preconditions. Qualification tables start empty
for the new package until reviewed evidence explicitly permits each tuple/feature.

Tests explicitly cover state-only admission without identity/lifecycle promotion, identity-only rejecting
agent-state, affected stale revisions/revocations rejecting each lane, and unknown/unqualified features
remaining inactive. Tests reuse private homes/cores and the existing gate: dormant-without-context including denied filesystem,
no credential fallback, no hand-start inbox, grant/revision/off/unknown negatives, one native entry,
owned edits/drift/moved hooks, legacy upgrade with no feature expansion, no double insertion/registration,
existing testing/accounts safety, partial state/gaps and native start/end/restore boundaries. Every declared
non-family view and dependency retains the bundled startup contract regression. Native sign-in, model
spend, live accounts and installed cutover require their separate human/coordinator approvals.

Quick only while iterating; one full only when coordinator permits the single shared full slot.
Do not run repeated suites during a full. No install/merge/push from stream agents.

## 14. Implementation ownership (coordinator ruling)

One owner per shared file/layer. Other streams send a small patch/request to that owner; no parallel
replacement of shared validators, reporters or launcher methods.

| Owner | Shared responsibility |
|---|---|
| A pane-copy | Registry v2, shared feature/package validator and identity AND state projections; Settings; coordination_engine NEW-claim gate and common package-policy helper |
| C tier1-claude | Shared Rust vqro-session-report/reporter core; session_observer consumer; agent_integrations_assets installed/restore verification; tier1.py/identity_restore shared restore and launcher layer, exposing per-runtime registration hook |
| B tier1-pi | Pi package and Pi-specific modules; requests launcher changes through C and validator/gate changes through A |
| D adopt-impl | Codex-specific hook adapter as a separate reporter module; Codex restore entry registered through C's hook; requests shared changes through A/C |

A helpers and C shared-layer commits land first, small and early; B/D build on those interfaces. All
runtime owners own their declaration/selection/native-consumer semantics, with common-file edits applied
by its designated owner. No A2 code until the revised contract receives coordinator GO.

## 15. Shared helper and runtime registration seam (A/C proposal)

A owns ONE pure validator module, proposed `extensions/vqro_plugin.py`; no consumer builds another
registry/package/qualification parser. Source signatures freeze with A's first small helper pin after GO:

| A helper | Input | Return / invariant |
|---|---|---|
| `parse_registry(value)` | Raw v1/v2 public value | Normalized profiles plus schema classification, preserving descriptor identity; malformed data yields fixed refusal code, no I/O |
| `feature_projection(profile,feature,catalogue,tuple)` | A-normalized profile, feature id, measured catalogue, explicit runtime/version/platform/mode tuple | ONE FeatureProjection shape below; no version probe/filesystem/current-process inference |
| `identity_projection(...)` / `state_projection(...)` | Same inputs | Thin feature-specific projections, NOT independent parsers; state has no identity/lifecycle prerequisite |
| `parse_binding(value)` | Durable binding DTO below | Validated package/legacy classification; unknown/malformed never defaults legacy |
| `new_claim_policy(declaration,restore_record,registry,catalogue,context)` | Server-admitted launch facts and FRESH registry cut, not optional caller envelope | Fixed allow/hold/refusal decision for NEW claims only; engine owns real receive check/commit |

`FeatureProjection` is `{profile,profile_revision,runtime,family,native_mode,native_version,package_id,asset_revision,
feature,requested,supported,qualified,admitted,reasons,qualification}`. `profile` here is the safe profile id, not a second parsed profile object. Here admitted means POLICY-admissible
only (enabled/requested/supported/exact qualification); NOT installed-byte proof, native activity or a
grant. `qualification` carries bounded evidence/subclaim scope; identity lifecycle/resume remain separate.
Qualification scope includes installed versus injected activation source; old injected evidence never
qualifies global installed callbacks by name alone. Identity may expose verified reporting while lifecycle/
resume remain not verified; UI must show those subclaims, never aggregate them into a fully verified
restore feature. Unknown tuple/data => admitted false with fixed reasons. C's `InstalledSnapshot` adds registry/record
cuts, approved argv/config root, the SAME per-feature projections, complete measured entry/module/binding
asset set and read-only native policy descriptors. Backend verification covers that WHOLE set, never a
renamed-basename shortcut. No private original/config contents are serialized to the public registry.

ONE durable field/DTO in BOTH terminal declaration and durable restore record:
`plugin_binding={v:1,kind:"package",profile,profile_revision,package_id,asset_revision,
selection:"installed"|"injected"}`. New explicitly
unbound records use `{v:1,kind:"legacy"}`. New record envelopes have an explicit plugin-schema/version
discriminator so omission of plugin_binding cannot look pre-plugin legacy. C freezes that envelope with
A's shared validator; old records need positive existing legacy validation, not a missing-argument test.
Any package-origin evidence in either record requires matching validated binding in both; disagreement,
missing package context or unavailable facts refuses new claims/restore rather than legacy fallback.
The non-authority VQRO_PLUGIN_SELECTION describes packaging choice and must agree; it is not this DTO.

A owns pure native-write planning in its module; C applies glue changes in its owned shared assets file.
`vqro_plugin_plan.package_manifest(normalized_profile,catalogue)` validates the finite authenticated
asset closure; `package_bundle(normalized_profile,catalogue,source_bytes,state_root)` checks exact
bytes and returns immutable package `root`, `writes` and a complete verifier `assets` set. `state_root`
is the approved state directory, not Store.root (which already includes integrations). The physical
bundle-directory key is a canonical manifest SHA256, never the opaque public asset revision. These
helpers do no I/O and grant no native qualification; the guarded reader retains source CAS snapshots.
`render_native_entry(profile,bundle)->bytes` renders Pi's measured `integrations/pi/vqro-plugin-entry.ts`
(the fourth source alongside the metadata helpers). The full Pi closure is EIGHT exact files: that
entry, `integrations/pi/vqro-plugin.ts`, `integrations/pi/vqro-plugin-metadata.ts`,
`extensions/vqro-session.ts`, `integrations/pi/vqro-pull.ts`, `integrations/pi/vqro-testing.ts`,
`extensions/pi_accounts/index.mjs`, `extensions/pi_accounts/provider.mjs`; no wildcard/relocation.
Existing pull/testing/accounts may gain explicit package options; defaults preserve legacy behaviour.
Package-selected pull disables its legacy identity/status writers rather than duplicating/intercepting
RPC. Retaining v1 means keeping installed/cached old bytes, NOT freezing repository source. C owns the
separate explicit backend Python testing assets/selectors and complete backend verification set.
Template has exactly one expression marker
`/* VQRO_PLUGIN_CONFIG */ null` and one `/* VQRO_PLUGIN_PACKAGE_ROOT */ null`; substitutions affect
original source spans only, never inserted data. B owns its import/factory semantics, not A's renderer.
`entry_config(profile)` is `{v:1,binding,runtime,requested:{all six booleans}}`: producer requests only,
NOT current projections/grants/native version. Shared tasks, unsupported accounts and Codex inbox stay OFF.
`reporter_argv(profile,bundle)` returns `[reporter,"--plugin-config",COMPACT_JSON]`, with NO legacy
runtime positional argument; the legacy CLI is unchanged. `reporter_command` performs Linux/macOS
shell quoting without execution. C supplies Claude `build_hooks(profile,requests,command_descriptor)`;
D supplies the same Codex signature. C's first metadata registration does NOT qualify inbox/wait handling.
Build order is deliberately source-first: B commits the inert fourth-file Pi template (not referenced
by native config); A authenticates/renders those measured bytes; C includes them in its complete
snapshot. Any activation that makes Pi load it still waits for C's verified snapshot AND A's writers.
These are byte-generation seams, never proof that the runtime factory/reporter ABI has been implemented
or natively qualified. Outer native-policy/source/owner checks and Store's finite write gate still apply.
D owns `extensions/codex_plugin.py`: `build_hooks(validated_profile,requests,command_descriptor)` returns
owned fragments/descriptors only; `native_policy(admitted_named_snapshots)` returns fixed prerequisite/
refusal codes only. A supplies measured/platform-finalized reporter argv/command and feature binding;
D does not open files, probe, merge, write TOML or synthesize trust. C's installed verifier calls the SAME
D policy interpreter with admitted config.toml/hooks.json snapshots, while retaining receipt/hash/mode/
source checks. Unknown native policy refuses. C exposes runtime registration for D's
`extensions/codex_identity_restore.py` pure resume/policy adapter; C's Rust parent supplies fact types to
D's pure `src/session_observer/codex.rs` decoder. Unknown registrations refuse, no broad launcher imports.
B uses A/C snapshots/helpers and its Pi-specific adapter only. These are extension seams over existing
public primitives, not new core capabilities. Exact code-level signatures are sent before B/D depend on
an early helper pin; semantic DTOs above cannot diverge across owners.

## 16. Source map and open review items

Existing mechanisms inspected at baseline (links are repository-relative):

- [decisions D14–D19](../decisions.md), [observation primitive](core-protocol.md#opt-in-pane-observation-metadata-only).
- [legacy profile/activation/status ABI](../research/agent-integrations-profile-abi.md).
- `extensions/agent_integrations_store.py`: profile/marker validation, private receipts, install/remove;
  `agent_integrations_assets.py`: literal version probes, qualification and native write planning.
- `extensions/identity_restore.py`: fresh inspect + registry/record fencing;
  `extensions/tier1.py`: prepare_spawn/restore_identity and existing launch grants/bundle custody.
- `integrations/pi/vqro-pull.ts`: grant-bound safe-point claim/reconcile/report and native status;
  `vqro-testing.ts`: cooperative setup evidence, not a native/prose veto;
  `extensions/pi_accounts/index.mjs`: native provider registration and account input guards.
- `src/bin/vqro-claude-hook.rs`: existing hooks, bounded pull and partial native status;
  `extensions/session_observer_policy.py`: actual identity stream/ambiguity/qualification rules.

Review must close: final package/native entry paths; schema v2 and mixed legacy projection; exact installed
pull policy enforcement point; launch-selection marker and native autoload order; state payload/mapping;
feature-specific testing/account contexts; Codex enable/trust UX; provenance carry versus new qualification.
These are not permission to infer missing native semantics.

Claude identity-only restore IS stream C scope and Codex identity-only restore IS stream D scope:
extend the existing piece-4 guarded installed-asset verification, claim/final re-read, backend proof,
artifact custody/confirmation and native resume-template path. BOTH families are Pi-only/missing in
that path at baseline (`agent_integrations_assets.py:194–202`, `tier1.py:289–291`). Reporting identity,
an existing preview template or full Claude/rich Codex restore is not an implementation or qualification
of hand-started installed-plugin restoration. Until implemented AND native-qualified, each family's
resume subclaim remains installed/not verified. No full principal/pull/grant setup shortcut or authority
upgrade; this is existing feature1 scope, not a new feature.

Windows next-phase note: current installer requires POSIX descriptor/no-follow/lock safety
(`agent_integrations_files.py:42–47,123–128`) and version probing explicitly supports Linux/macOS only
(`agent_integrations_assets.py:83–84`). Porting needs equivalent Windows path/handle/ACL/locking/atomic-write
qualification plus native callback/transport/autoload tests for each feature. This is not just changing a
platform allowlist. The public schema must stay platform-neutral. The human has chosen the next phase, not permanent
exclusion; no new Unix-only shortcut is allowed outside existing guarded implementation boundaries.
