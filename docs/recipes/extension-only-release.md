# Extension-only releases (Unix)

`./scripts/dev-install.sh --extensions-only` installs a **qualified pure extension commit**, without building binaries,
stopping the core, reconnecting UIs or restarting backend-owned agents. It is still an installation: obtain the
human's usual approval first. Run required release gates privately before installation; this command is not a gate waiver.

## Qualification, not a force flag

A clean normal full install establishes an installed commit, binary digests and a complete package inventory. While its
core is running, the installer stages a physical read-only baseline and transactionally pins bundled Python declarations
to it. The receipt must agree with the running workspace. A fresh/offline install cannot pin declarations: start its UI,
then repeat the approved full install before using extension-only releases. Dirty developer full installs remain possible,
but their baseline is explicitly unqualified. No manually guessed installed commit or unchecked copier is accepted.

The extension-only command requires a clean committed checkout and compares the last installed/active release commit to
HEAD. Every changed file must already be a Unix install-map source under `extensions/`. It refuses additions, deletions,
unmapped assets, defaults, clients, Python/native bridge packages, wire SDK changes and **any** non-extension path, including
Rust, protocols, documentation, tests and installer changes. Such mixed commits use the normal approved full install.

Python ownership is qualified using both old and new installed-shaped import graphs, including literal Python asset
references. Shared helpers restart their qualified bundled users. A changed file with no owner, unresolved/dynamic code
loading, or unsupported asset ownership is refused. Customized/missing affected declarations and modified installed bytes
also refuse. This is a conservative static packaging check, not a sandbox or a general Python dependency solver.

## What changes

The installer uses the existing map, test-suite and observer/package producers to stage a **complete** closure in a fresh
physical `extension-releases/` directory. Manifest dependency checks, Python syntax checks and a private fake-core load
qualify it before publication. Validation has its own HOME, state, socket and disabled real backend access. Source and
installed identities are rechecked after staging. Published files/directories are read-only; no running source tree is edited.

One ordinary CAS-fenced `workspace.apply` switches only affected declarations' script/manifest paths and records release
identity. The existing supervisor reconciles declaration versions; there is no extra restart RPC or new supervisor.
Disabled extensions and safe-mode-disallowed extensions remain stopped. Built-in recovery is unchanged.

The JSON result names every affected declaration and its observed old/new generation, running/status/failure facts,
transaction, old/new commit, retained closures and old/new core epoch. A generation is a supervisor observation, not agent
health or native completion. A preflight refusal changes no installed files or declarations. If dispatch or its reply is
uncertain, the new closure is retained and the command says so: inspect workspace/history, **never replay automatically**.

**Undo returns to the previous extension version.** The original baseline and previous releases are physical snapshots,
so a later full install cannot overwrite the bytes that Undo references. A normal full install transactionally repins
installer-owned declarations to its new baseline; customized paths are never overwritten. Undoing the full-baseline
transaction makes its on-disk receipt inapplicable until a new qualified full install.

Pruning retains every observed current declaration/resource reference and the entire bounded Undo history (500 records),
plus one unreferenced previous backup. Unknown/modified trees are left for manual inspection; kept/pruned paths are logged
in the result. Referenced closures are active/Undo dependencies, not disposable backups. Do not manually delete them.
Backend observation does not reveal arbitrary external processes that a user started outside these primitives.

## Effects that still matter

- Restarted extension lifetimes can revoke notice arms and invalidate setup/native evidence; testing may need to run again.
- Existing bridges keep their loaded image. Only subsequent launches from changed launchers select the new closure/assets.
- No agent input, native session creation, native profile change or uncertain effect is replayed.
- Restarting policy extensions such as agents, notices, testing or settings has a wider workspace effect than a theme update.
- Normal full installs still restart the core; this selective path does not make mixed releases non-disruptive.

## Private verification

`python3 scripts/test-extension-release.py --binary-dir <private-built-binaries> --root <new-private-root>` runs the real TUI
against a private fake core. It checks unchanged epoch and TUI connection identity, affected versus unaffected generations,
Undo, safe-mode admission, a later full-baseline repin, retained Undo bytes and a mixed Rust refusal with no install effects.
Run it with a clean environment (no inherited `HERDR_*` variables). The fixture contains no credentials or real runtime sessions.
Native macOS execution and Windows support are not established by the Linux fixture; this installer remains Unix-only.
