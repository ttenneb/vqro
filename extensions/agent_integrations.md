# Agent integrations (identity only)

The separate `agent-integrations` extension adds **Settings -> Agent integrations** via
`settings.page.agent-integrations`. It does not install anything on startup. Only the
core-known workspace owner's explicit **Preview -> Install** can change native configuration.

Each approved profile records literal executable argv, actual config directory, runtime family,
identity-only mode and revision in `doc/settings/agent-integrations = {v:1,profiles:[...]}`.
Defaults resolve Claude `CLAUDE_CONFIG_DIR` / `~/.claude`, Pi `PI_CODING_AGENT_DIR` /
`~/.pi/agent`, separate selected pi1 `~/.pi/agent1`, and Codex `CODEX_HOME` / `~/.codex`.
Claude directory selection preserves raw override presence: explicit empty `CLAUDE_CONFIG_DIR` is unsupported,
never silently replaced by `~/.claude`. Following the Claude transcript reader's exact-mapping subset, empty,
non-ASCII/non-NFC, dot/dotdot or duplicate-separator Claude roots (including explicit profiles) refuse before
any configuration I/O. The page shows the unsupported default separately; another directory requires an
explicit new supported profile, not a fallback. Pi/pi1/Codex semantics are not normalized by this Claude guard.

Alternate roots/argv are explicit selections, never discovered through aliases or other homes. Profiles accept one
executable, or an exact loader + absolute-script prefix qualified by the packaged catalogue; no prompt, auth,
session or subcommand flags. Never put credentials in profile argv.
Profiles sharing a directory require an explicit preferred resume profile. The page shows the
resolved roots and approved exact-session resume template; observation is not a restoration promise.

## Consent and qualification

Preview reads only selected native hook settings and packaged assets. It performs a bounded
catalogue-owned `version_query_argv` query only when the runtime has a reviewed asset qualification.
The single-executable form is `["{executable}","--version"]`; a loader/script form uses
`["{executable}","{script}","--version"]` only when both absolute words match an exact row in
`qualified_prefixes`. A template alone cannot authorize an arbitrary script. Arbitrary suffixes are never probed. Unknown
versions/assets stay **not supported yet**. No model, authentication or session-store reads are
used to qualify an installation. Windows is unsupported; missing POSIX descriptor/flush guards
have no pathname-write fallback.

The preview includes ownership-recorded insertion spans with byte offsets and stage hashes, never generic
alignment over private native settings (which can expose unchanged secrets). Final config bytes must be derived
only from those recorded owned insertions against the same before hash. It includes permissions and config, observer,
activation, private-original, journal and receipt paths. Both start and end hook definitions are
included for Claude/Codex. Pi/pi1 use only auto-discovery of `extensions/vqro-session.ts`, never a
second `settings.json` extensions-array registration. Plugin configuration binds profile id,
revision and legacy activation path; it adds no input, inbox hooks, coordination rights or context text.
Current no-FS producers ignore that legacy path: the private marker is compatibility/receipt metadata, not
admission authority. Only the current public registry's enabled/revision state gates consumer eligibility.

Installation qualification is separate from `lifecycle_qualified` (default false). Hand-typed profiles are explicitly
`native_mode:"tui"`; missing mode is unqualified, and there is no user toggle that turns RPC proof into TUI proof.
Evidence must match the descriptor's exact native mode. The lifecycle flag can be true only from the owner's
explicit runtime flag plus matching reviewed private-native start/end controls; fixture-only evidence or a start
observation never upgrades it. Matching-revision live status reports counts/events, not foreground-process
proof or guaranteed restoration. Without end/liveness qualification, identity may be installed but remains
ineligible for automatic native restoration.

Codex native `/hooks` approval is a separate human action. Install does not synthesize trust hashes,
replace notify or bypass disabled/managed-only policy. Unknown TOML/policy/feature qualification is
unsupported and `config.toml` is never written by this release. Installed Codex remains awaiting
native trust/observation, not falsely active.

## Filesystem effects and removal

Every mutating action takes a fresh authoritative owner/profile/version cut after local serialization and refuses
degraded/unavailable state before filesystem admission; cached command delivery is not consent evidence.
Private originals (including existence and mode), planned after-hashes and step receipts are durable
under the selected vqro state `integrations/profiles/<id>/` **before** native writes. Originals never
enter workspace transactions, logs or command results. Parent descriptors, no-follow regular-file
checks, ownership/single-link checks and immediate identity/digest/mode checks fence ordinary
concurrent drift. Each adjacent-temp/file-flush/rename/parent-flush is atomic independently; the
multi-file operation is **not** one atomic transaction, and this is not a lock against arbitrary
non-cooperating same-user editors. No uncertain install is replayed.

Assets precede references. All private activation and receipt writes are verified before the public registry's
enabled commit, which is the last successful effect. A lost enable acknowledgement stops without filesystem
compensation or install replay; the public registry, not a private activation file, controls consumer admission. Partial or uncertain work remains inspectable through
the private receipt, originals and journal. Failure cleanup first confirms a public disabled withdrawal; unknown
withdrawal stops without further filesystem effects. Any marker/receipt cleanup uses only the retained preview or
verified last-owned CAS snapshot, never a fresh read that would consent to human drift. Changed bytes remain
preserved and partial/conflicted.

**Remove** commits public disable before even filesystem lock effects, then revokes private activation and removes unchanged
owned references before per-profile assets. Exact unchanged files restore their original bytes/mode
or original nonexistence. Human-edited settings get selective removal of unchanged owned hook nodes,
not whole-backup restoration. Edited owned fragments/assets conflict and remain in place for a new
human decision; unrelated edits are retained. Parsed reporter/profile/activation argv markers detect even
re-spaced or re-quoted edited commands, rather than falsely treating them as already removed. Moving a selected
profile's reference into another native hook event also conflicts; removal scans the whole hook registration map
before claiming cleanup complete. An unchanged shared reporter is reused without rewriting,
retained on removal for cached commands, and never overwritten by a different asset version. The shared reporter
has a finite 128 MiB bound; unchanged binary source/target rechecks stream hashes without per-profile binary backups.

Successful removal reports **revoked-loaded**: already-running native code may remain cached until
the human reloads/restarts it and may still send local raw identity metadata. The consumer rejects its eligibility
from the public disabled/revision gate; this is not a stop-before-wire confidentiality promise. No runtime is
stopped or reloaded. Reinstalling uses a strictly newer profile revision so cached old callbacks cannot
adopt a new activation. Private originals/journals are intentionally retained for recovery.

Tests in `tests/test_agent_integrations.py` use only private fake homes/assets and fake version runners.
They never install into the human's configuration, contact a real backend or spend model tokens.
