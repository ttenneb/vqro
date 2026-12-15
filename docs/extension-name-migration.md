# Explicit extension public-name migration

The core index/projection contract is in [core-protocol](spec/core-protocol.md#public-names-over-stable-declarations-extension-names1).
This tool supplies no naming policy: it does not perform the proposed bundled renames, move source, install files,
register command aliases or touch native work. The operator supplies and reviews an exact plan for their approved
workspace and installed artifacts. Preview is the default; there is no automatic migration or repair.

## Plan

Example using generic fixture identifiers (not a bundled migration):

```json
{
  "version": 1,
  "entries": [{
    "id": "public-agent",
    "backing": "old-agent",
    "aliases": ["old-agent"],
    "expected": {"argv": ["python3", "/approved/extensions/old.py"]},
    "artifacts": [{"path": "/approved/extensions/old.py", "sha256": "<actual SHA-256>"}]
  }]
}
```

`expected` contains the recognized declaration's exact `argv` and optional `cwd`/`manifest`; absent optional fields
must also be absent in the declaration. Enabled state and arbitrary custom fields are retained, never replaced
by defaults. An installed selected backing must be recognized in the existing `doc/vqro/defaults.installed` ledger.
Removed or never-installed declarations are skipped, never reconstructed. Existing matching mappings are reused;
a differing mapping, custom program, collision, cycle, bad schema or changed artifact refuses the whole preview.

Artifacts must be existing files with the supplied actual SHA-256. Relative artifact paths resolve against the plan's
directory, not cwd. Optional `manifest` on an item names a new manifest reference: it must be one of the checked
artifacts and its name must resolve to that same backing. The tool writes an explicit absolute reference and retains
all other declaration fields. A reference change can replace a supervised extension once; omit it in an index-only
release to keep declaration versions and healthy processes untouched. Keep old compatible artifacts available for undo.
No artifact is installed or executed by the tool.

## Preview, apply, undo

Use an **explicit approved endpoint**, never the live core for tests:

```sh
python3 scripts/migrate-extension-names.py --socket /private/core.sock --plan /private/plan.json
# Inspect all ops, skipped declarations, artifact checks and preconditions before approval.
python3 scripts/migrate-extension-names.py --socket /private/core.sock --plan /private/plan.json \
  --apply --expect-preview PREVIEW_DIGEST_FROM_OUTPUT --backup /private/new-snapshot-backup.json
# Save the returned transaction receipt. Undo that one transaction:
python3 scripts/migrate-extension-names.py --socket /private/core.sock \
  --undo <transaction> --backup /private/new-before-undo.json
```

A mutation requires a new backup file (exclusive creation, owner-only permissions, flushed/fsynced before RPC).
The tool checks advertised core support, uses legacy/backing snapshots and never inherits extension credentials or
implicitly selects a principal. Raw transactions retain ordinary core attribution. Endpoint discovery, core startup,
installer effects, native profile/credential reads and mutation retries are absent. A timeout/uncertain result must
be inspected through ordinary history/state, never blindly repeated.

Preview returns `preview_digest`, binding the exact operations, version preconditions, skipped declarations and
snapshot epoch. Apply requires `--expect-preview` and recomputes/checks that digest **before** backup or mutation;
changed conclusions require a new explicit review, never silently expand or shrink the approved transaction.

Apply submits one `workspace.apply`: the complete index, migration bookkeeping and any approved manifest reference
changes together, with ordinary CAS plus no-write declaration/defaults/index/bookkeeping preconditions. Concurrent
namespace collisions are additionally rejected by core's resulting-state validation. No-op repeated previews have
no writes. A mapping may remain as a non-running tombstone after removal; it is not installation permission.

Undo uses ordinary `workspace.revert`; reverting the undo transaction is redo. Application values and entry
presence restore exactly. Untouched declaration versions remain unchanged; touched entries receive fresh versions,
history and sequence remain append-only, and operational custody/claim files remain byte-identical. Intervening edits
to touched entries conflict rather than being overwritten. This is not workspace-file rollback or native effect undo.

Install both command spellings and compatible artifacts separately **before** applying the naming transaction.
Saved document schemas, native executable IDs, protected domains, owners, commands/keymaps and old receipts retain
their original strings. Canonical command aliases are direct registrations of the same handlers by extension policy,
not index prefix substitution. Undo must not strand their targets. An older unaware core is not qualified to read
migrated canonical manifests: undo with the name-aware core first, then restore old compatible artifacts/binary.

## Defaults

`defaults.json` may add optional `extension_names` with the same complete index schema. A fresh install publishes
selected mappings and their **stable backing** declarations in the existing defaults transaction, including explicit
`manifest` fields. Default extension `name` resolves through the supplied index; `installed` ledger entries remain
backing identities. A default cannot borrow an existing reserved alias without that explicit source mapping. Rows for absent
backings are not installed. An upgrade never silently installs this index: existing workspaces use explicit migration.
Existing `since`/installed-name removal bookkeeping remains authoritative; do not offer canonical declarations as new
defaults beside old backings. This change does not alter bundled defaults or choose any names.

## Checker closure compatibility

The pure `vqro_extension_names.py` SDK helper is part of newly staged fixed checker runtimes and newly captured
installed-testing descriptors. Those are **new asset revisions**, with new normal closure hashes; no old sealed
bundle or receipt is edited, no native plugin census/profile/path is changed, and no approval is performed automatically.

Old sealed checker bytes without this helper still verify and run under their original seal receipt: the historical
five-file checker fixture tests both `--help` and an isolated read-only offline report, before and after a new closure
is staged, and compares every old file/manifest byte. This does not claim live native runtime qualification.
An old five-file installed-testing descriptor presented to the current verifier is instead explicitly unavailable
(`testing_helper_set_changed`). The native wrapper gives plain instructions to **re-approve or reinstall the testing
plugin through its existing Preview/Apply**, and refuses native execution. It never fills in new fingerprints or
silently re-blesses the old descriptor. Source fixture provenance: `tests/fixtures/checker-legacy/README.md`.

## Evidence

- `tests/extension_names.rs`: RED-before-implementation protocol fixture; alias reads/CAS, projection, dependencies,
  atomic invalid writes, tombstones, no-write fences and undo.
- `tests/extension_names_identity.rs`: unchanged process/generation/authentication/domain custody/claims, frozen event
  index and opaque evidence bytes.
- `tests/extension_name_defaults.rs`: fresh publication, explicit manifest pass-through, no automatic upgrade rename
  and no resurrection.
- `tests/extension_name_migration.rs`: private-root Python tool preview/apply/undo/redo through real public RPC.
- `tests/test_extension_name_migration.py`: deterministic policy/artifact validation, custom/removal handling, retained
  receipt bytes and SDK opt-in/authenticated-name separation.

No actual bundled naming migration, live install or platform source move is qualified by these fixtures.
