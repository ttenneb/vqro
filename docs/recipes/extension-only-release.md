# Extension-only releases (Unix)

`./scripts/dev-install.sh --extensions-only` installs a **qualified pure extension commit** without building binaries,
stopping the core, reconnecting UIs or restarting backend-owned agents. It is still an installation: obtain the human's
usual approval and run required gates privately first. There is no force flag for a mixed/unqualified release.

## Establishing the baseline and normal recovery

The normal `./scripts/dev-install.sh` builds, stages the complete extension closure using the existing map, test-suite and
observer/package producers, and validates it privately **before replacing installed bytes**. Regular custom extras are
carried byte-for-byte into the staged snapshot, hashed in its inventory/receipt and reported; they do not disqualify an
otherwise clean, verified baseline. Extension-only snapshots preserve those same pinned custom bytes. Dirty or unversioned
source remains unqualified.

Retired bundled files are identified by BOTH installed destination and exact historical content hash, never by filename
alone. The installer reads regular Git blobs selected by ancestor JSON install maps, including source edits between map
changes. Before the JSON map (`8de811a0`), the audited predecessor rule is the checked-in Unix line
`cp extensions/*.py extensions/defaults.json "$HOME/.local/share/vqro/extensions/"`, present from the vqro rename
`707995cc` through the pre-map ancestry. Old scripts are read, never executed. For example, the 9802-byte
`40063fba^:extensions/account_profiles.py` is one of four historical content versions found by that rule.
A matching retired asset is archived under the full-install backup's `retired-assets/`, with hash, source and matching Git
commit logged, and omitted from the new active closure. Old immutable snapshots remain untouched for readers/revert; no
asset is deleted outright. Unknown hashes are user customizations: carry them unchanged and record their hashes, rather
than guessing they are obsolete or making the baseline unqualified.

The full installer backs up existing binaries/receipt, replaces the binaries atomically, requests one old-core shutdown
if a core is reachable, and requires observed shutdown. A failed/uncertain stop aborts; it is never ignored or replayed.
The old executable is never run, and a stopped/broken old image does not block recovery. The conventional extensions path
is then switched to the new read-only snapshot. An open TUI may already have started a successor: that is checked, not
blindly rejected or stopped again. On Linux, the connected peer PID, stable process birth, running executable bytes,
pidfile, state and epoch must identify the NEW installed image. Otherwise the installer starts that image itself. An old
or unidentifiable competing image aborts plainly without qualification. **Only then** does a transaction repin
installer-owned Python declarations and publish the baseline receipt. Customized paths are preserved and cannot use
bundled qualification. A mismatched package root/defaults version is reported and remains unqualified.
Every post-publication failure lists the binary paths/pointer/receipt/core-start effects already performed and the backup;
it does not claim nothing changed or automatically roll back uncertain effects. Inspect that report before recovery.

The receipt binds the clean source commit, installed binary digests, complete immutable closure and **observed new-core
epoch**. A later unrelated core restart invalidates that qualification until another approved full cutover. No guessed
installed commit, old-runtime assumption or offline protected-workspace edit establishes qualification.

## Shared installer records and checker selection

`doc/vqro/extension-install` and `doc/vqro/extension-release` are installer-owned shared conventions, not extension-owned
capabilities or arbitrary `doc/vqro/*` keys. Other extensions may read them; only the installer/recovery workflow authors
these receipts. The first record's v2 `base_closure` names the installed baseline assessment root. The second records
selective declaration pins and retained physical closures; it does not replace that baseline or qualify released tests.
The manifest dependency lint admits exactly these two shared keys without pretending an extension provides them.

A checker with an explicit/sealed selection must match a present baseline before it can observe or persist setup evidence.
A retired selection refuses plainly: this agent was started before the last install; restart it to test the current setup.
There is no automatic closure switch or qualification transfer. A legacy/private setup without an installer record retains
its explicit selection; a malformed present record is not treated as absence. Genuine declaration/closure changes remain
fingerprinted, so a real release still invalidates prior evidence once. Private test copies exclude both live installer
receipts rather than borrowing their runtime/installation qualification.

Already-running agents can retain immutable checker code as well as a selected root. Installing a new guard does not patch
those old bytes: refresh/restart their testing contexts through the approved launch workflow. No session is restarted or
input resent automatically.

## Selective eligibility and switch

The extension-only command requires clean committed source and compares the last installed/active release commit to HEAD.
Qualification reads the map, defaults, suite metadata and selected files from the requested NEW commit in a disposable
Git snapshot validated by the existing producers, never from a later checkout HEAD. Historical pairs therefore remain
stable when subsequent commits add mapped files or change test/default metadata.
Only installed inputs count: unchanged-map Python/manifest sources and unit-suite files selected by `extensions/tests.json`
are extension inputs. Uninstalled documentation, research notes, tests and scripts are ignored, including additions/deletions
of those uninstalled files. Mapped tests restart their declared extension owners. Install-map shape changes, unsupported
mapped assets, defaults, clients, bridge/native packages, wire SDK or Rust/native changes still require the normal full
install. Installed non-extension package provenance also refuses (for example the observer producer's shipped protocol
spec/build-check source); merely living under `docs/` or `scripts/` does not make an installed input ignorable.

Both old and new installed-shaped Python import graphs qualify owners, including literal Python asset references. Shared
helpers restart their qualified bundled users. Unknown ownership, dynamic code loading, modified installed bytes,
missing/customized affected declarations and an unmatched workspace/receipt/epoch refuse. This conservative static
packaging check is not a sandbox or a general Python dependency solver.

Existing package producers stage a complete fresh physical closure. Manifest dependency/syntax checks and an isolated
fake-core load validate it with private HOME/state/socket and disabled real backend access. Source/installed identities
are rechecked before freezing/fsyncing it. One CAS-fenced `workspace.apply` switches affected script/manifest paths and
records release identity. Attribution follows the vqro **CLI** exactly: configured `VQRO_PRINCIPAL` (except `undeclared`),
otherwise no asserted identity. In that latter case a nonempty `VQRO_HOST_CONTEXT` is presented for the core's established
tool-host verification, exactly as the CLI does; a retired/invalid context refuses, never downgrades. An explicit principal
takes precedence. Tokens are not put in reports/receipts, passed to validation cores, or inherited by newly started cores.
The installer never silently selects owner or claims hello proves human approval. The report names identity/actor/principal
and compares it with observed TUI principals (or the configured TUI rule when none are open).
Existing supervision handles lifetimes; no extra restart RPC. Off/safe-mode admission and built-in recovery are intact.

The JSON result names affected declarations, observed generations/status/failure, old/new commit and unchanged core epoch.
It reports supervisor observations, not native agent health/completion. A definite CAS rejection discards the unpublished
stage only if the switch request itself was definitely not adopted. Once applied or uncertain, the closure is NEVER
deleted because a later observation/report fails; explicit indeterminate qualifiers are honored. **Never replay
an uncertain effect.** Default TUI Undo is promised only for a matching attributed principal; otherwise the report
instructs the exact `workspace.revert` transaction instead. Physical snapshots survive later full installs and revert.

## Evidence and running agents

- **Installed `test.unit` covers the BASELINE version of released extensions until the next full install. Its evidence is
  NOT APPLICABLE to the released versions.** The release report marks this explicitly. Rerunning Unit does not repair this
  coverage gap. This release does not modify the sealed testing extension or claim candidate behavioral coverage.
- Restarted extension lifetimes may revoke notice arms and invalidate other setup/native evidence.
- Existing bridges keep their loaded image. Subsequent launches from changed launchers select the new closure/assets.
- No agent input, native session creation, native profile change or uncertain effect is replayed.

## Retention and explicit maintenance pruning

**Nothing is pruned automatically.** Every release reports retained directory count and allocated disk bytes. Snapshots
are about 8.5 MB each in the reviewed local setup (sizes vary); skipping pruning is always safe.

`./scripts/dev-install.sh --prune` only plans. It retains every current declaration/resource and entire bounded Undo-history
reference (500 records), the current installed filesystem target, independently identified live core package root and
installation receipt references, unknown/modified trees, interrupted quarantines and one additional unused backup.
Unidentifiable live package roots retain everything and forbid destructive pruning. Missing/empty/invalid HOME without
an exact override, or a relative/uncertain root, is unidentifiable: the installer never guesses the core's fallback from
its own home/cwd. A plan is not permission to delete.
Binary/full-install backups are retained separately, not removed by this closure-pruning command.

Destructive `./scripts/dev-install.sh --prune --apply --confirm-quiescent` is an explicitly approved **maintenance** operation
for a quiet moment. The operator must guarantee no concurrent workspace writer or external/retiring process uses the named
closures, then type the exact `DELETE [<absolute closure names>]` confirmation in a human terminal. It refuses an install
lock held by another release, non-safe mode, visible resources/providers/active or retiring extensions, other clients/writers,
or a changing epoch/sequence. It waits through the supervisor cleanup bound, renames candidates aside, rechecks references
and quietness, and only then deletes, with a receipt. New observed references restore the candidates instead. Observation
is not a built-in reference-admission fence: the confirmed maintenance exclusion is essential. Never manually remove a
referenced snapshot; the core cannot detect arbitrary external processes a user started outside its primitives.

## Private controls and limits

`python3 scripts/test-extension-release.py --binary-dir <private-built-binaries> --root <new-private-root>` uses a real TUI
and the actual shell installer in isolated roots. Its fixture cargo command reuses copied prebuilt binaries: it tests
cutover mechanics, not compiler provenance. Controls cover matching configured TUI Undo with unrelated history,
affected-only generations and epoch/connection continuity, safe mode, mixed refusal, CAS cleanup, lost reply/adopted-read
retention, pre-publication failure, failed shutdown, stopped/broken-old-image recovery, a competing new-image start with an
actual TUI open through full cutover, refusal of a different running executable image before qualification, retained
revert bytes and custom-asset reporting. Focused controls cover endpoint replacement during shutdown without a second stop,
HOME-less root refusal, valid/retired tool-host selection and principal precedence, private credential isolation, prune dry
runs, explicit maintenance, retiring/writer refusal and rename/recheck restoration. `--retired-variant known|edited` seeds
real historical account-helper bytes (or an edited copy) into the fixture; both full installs remain qualified, with
known bytes archived and edited bytes carried/hash-pinned. The real `0a3d2941..92e72e15` docs/tests/extension shape is a
qualification regression control.
Run with a clean environment, without inherited `HERDR_*` variables. No live installation, credentials or real native
sessions are used. Native macOS execution is unverified; the installer remains Unix-only. Competing runtime-image/package-root
inspection is Linux-qualified; other platforms refuse an independently unidentifiable competitor or destructive prune.
