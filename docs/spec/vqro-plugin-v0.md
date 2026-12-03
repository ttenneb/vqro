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
package. Environment strings and feature flags alone are not authority. Hand-started agents never
get an inbox, receive grant, Unpause or team adoption from this plugin. Preserve existing framing,
claim/reconcile/report, safe-point and no-replay semantics.

**Required join for review:** installed pull calls carry profile/revision/package context through the
existing grant-checked pull path, which fresh-checks current package/feature admission before new claims.
A cached baked flag is not sufficient. This is extension policy on existing public primitives, not a new
core service or grant. Claims admitted before withdrawal retain existing ledger reconciliation; no
universal atomicity across native input/setting changes and no replay of uncertain insertion is promised.
B/C must identify the common enforcement point before implementing this join; if unavailable, flag it
as a blocker rather than claim immediate revocation.

Per the assignment, v0 hand-start activation is identity/state only. Testing/accounts use only selected
launches and their existing explicit contexts and separately qualified native APIs. A pane
credential is never converted into the ordinary principal/context they need. Missing context => inactive
with a reason. No side-channel owner/supervisor identity or credentials are inherited as a fallback.

## 8. Metadata routing and partial state

Keep identity on existing `agent-session` packets/consumer semantics. State uses a separately versioned opaque stream (proposed `agent-state`) through the SAME observation
primitive; no new core transport/capability is needed. Current agents.status is owner/launcher-principal-only:
a hand start MUST NOT call it, enable pull to reach it, or adopt owner credentials. Extend the existing
observation consumer to validate the pane-bound state facts, publish them in its live status, and let the
existing agents/UI projection consume that data without changing the agents.status authority check.
The current reporter's identity-only whitelist needs an explicit bounded state whitelist, never entry into
the full Claude transcript/files/waiter path.

Candidate payload inside the existing terminal.observe envelope, for runtime/generic review:

```json
{
  "v": 1, "profile": "<id>", "profile_revision": 1,
  "family": "pi", "native_mode": "tui", "root": "native-root",
  "writer": {"id": "<native writer>", "seq": 1},
  "event": "<actual native event>", "state": "running",
  "coverage": "partial", "session": {"id": "<native id>"}
}
```

State vocabulary is existing running/requires_action/idle plus unknown; native_mode may be not-reported.
Exact native event-to-state mappings and session/writer availability must be accepted from B/C/D inventories,
not invented to populate this example. A missing native id or stronger state mapping remains unknown. Pi
settled is not agent_end; Claude Esc may leave working stale; Codex Stop is not definitive settled idle.
For independently invoked hooks without native ordering, display the last RECEIVED hook fact as partial,
not a globally ordered/current-state guarantee. Core receipt seq is not native lifecycle seq.

State records carry core-derived pane provenance plus profile/revision, native writer/event and the
qualified scope. Correlation reuses existing native-root/session ambiguity rules; multiple writers do not
become an inferred foreground winner. `state` alone grants no identity, lifecycle or restore eligibility,
even if session metadata is needed for correlation. Missing/reordered/gapped evidence remains unknown.

Pi reports only real native events. Claude/Codex display the hook name/covered transitions and **partial**
coverage, never screen detection or idle inferred from silence. Do not map a hook to a stronger state
than the native inventory proves. Identity and state must share bounded nonblocking observation work;
qualification covers contention/lost packets, including shutdown. No retries, watch loops or deferred
filesystem work are added to the observation path to hide missing native evidence.

## 9. Native writes and one entry point

Reuse existing ownership-aware planners and approved literal executable prefixes. Runtime owners must
confirm native discovery/merge grammar at qualified versions before finalizing entry paths.

| Runtime | Candidate native writes | Must NOT do |
|---|---|---|
| Pi/pi1 | One native-autoload entry in the explicitly selected extension root plus reviewed package assets; one literal binding/config snapshot | Autoload multiple feature files, expand aliases, alter auth/models/sessions, or read workspace config from a callback |
| Claude | Owned `settings.json` command-hook nodes and reviewed `vqro-claude-hook`/`vqro-session-report` assets; event set depends on selected features | Replace hooks maps, erase other plugins, infer unsupported events or enable inbox for hand starts |
| Codex | Owned `hooks.json` command-hook nodes and reviewed reporter assets | Bypass native trust, synthesize review hashes or silently enable managed/disabled hooks |

For Codex0.170.0, `[features] hooks` defaults TRUE: vqro writes nothing to config.toml. If explicitly
false, show the manual enable step rather than overriding it. Native hook-review/trust stays the user's own
step, including review consequences of changed owned definitions; no native trust hash is synthesized.
No `config.toml` writer is added here. Until native prerequisites are observed through the qualified path,
show awaiting native enable/trust, not On. No automatic login or sign-in is part of install.
Codex inbox is **not offered in v0**: show "Codex has no native idle wake; not offered in v0". Source-level
additionalContext at SessionStart/UserPromptSubmit is not an autonomous inbox; do not offer a misleading
safe-point-only mode or port Claude's Notification/asyncRewake machinery.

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
- For update/migration/feature changes, first confirm public withdrawal of the old revision before
  file/lock effects, then reuse existing durable originals/receipt and individual atomic replacements.
  Publish the new enabled revision only AFTER all required files and receipts verify.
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
Otherwise it retains today's per-launch injection. Never spawn once then relaunch as a fallback after
an unknown outcome; existing pre-dispatch-only fallback rules remain.

A non-authority launch-selection marker distinguishes `installed` from `injected` and is the SINGLE
activation owner when global hooks and per-launch settings coexist; native hook merging/dedup is not assumed.
Proposed concrete marker: `VQRO_PLUGIN_SELECTION` is bounded nonsecret JSON, either
`{v:1,source:"installed",profile,revision,package_id,asset_revision}` or `{v:1,source:"injected"}`.
The installed binding and current launch declaration must agree with the installed selection; malformed,
stale or mismatched selection never activates grant-only features. Under `injected` the installed global
entry stands down before registering ANY duplicate feature handlers. With no selection, only the
hand-started metadata lane is eligible. Existing injected code needs no new marker to retain its behavior.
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

## 13. Acceptance and review gates

Before A2/runtime code: review v2 registry/projection, per-feature gate enforcement and launch deduplication;
B/C/D supply native event/config inventories and exact preconditions. Qualification tables start empty
for the new package until reviewed evidence explicitly permits each tuple/feature.

Tests reuse private homes/cores and the existing gate: dormant-without-context including denied filesystem,
no credential fallback, no hand-start inbox, grant/revision/off/unknown negatives, one native entry,
owned edits/drift/moved hooks, legacy upgrade with no feature expansion, no double insertion/registration,
existing testing/accounts safety, partial state/gaps and native start/end/restore boundaries. Every declared
non-family view and dependency retains the bundled startup contract regression. Native sign-in, model
spend, live accounts and installed cutover require their separate human/coordinator approvals.

Quick only while iterating; one full only when coordinator permits the single shared full slot.
Do not run repeated suites during a full. No install/merge/push from stream agents.

## 14. Source map and open review items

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

Codex identity restore IS stream D scope: extend the existing piece-4 guarded installed-asset verification,
claim/re-read and native resume-template path. It is Pi-only at baseline; a preview template alone does not
implement or qualify Codex resume. Do not route it through rich-bridge authority or add inbox rights.

Windows next-phase note: current installer requires POSIX descriptor/no-follow/lock safety
(`agent_integrations_files.py:42–47,123–128`) and version probing explicitly supports Linux/macOS only
(`agent_integrations_assets.py:83–84`). Porting needs equivalent Windows path/handle/ACL/locking/atomic-write
qualification plus native callback/transport/autoload tests for each feature. This is not just changing a
platform allowlist. The public schema must stay platform-neutral. The human has chosen the next phase, not permanent
exclusion; no new Unix-only shortcut is allowed outside existing guarded implementation boundaries.
