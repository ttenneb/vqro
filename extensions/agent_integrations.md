# Agent integrations (identity only)

The separate `agent-integrations` extension adds **Settings -> Agent integrations** via
`settings.page.agent-integrations`. It does not install anything on startup. Only the
core-known workspace owner's explicit **Preview -> Install** can change native configuration.

Each approved profile records literal executable argv, actual config directory, runtime family,
identity-only mode and revision in `doc/settings/agent-integrations = {v:1,profiles:[...]}`.
Defaults resolve Claude `CLAUDE_CONFIG_DIR` / `~/.claude`, Pi `PI_CODING_AGENT_DIR` /
`~/.pi/agent`, separate selected pi1 `~/.pi/agent1`, and Codex `CODEX_HOME` / `~/.codex`.
Alternate roots/argv are explicit selections, never discovered through aliases or other homes.
Profiles sharing a directory require an explicit preferred resume profile. The page shows the
resolved roots and approved exact-session resume template; observation is not a restoration promise.

## Consent and qualification

Preview reads only selected native hook settings and packaged assets. It performs a bounded
literal `argv + --version` query only when the runtime has a reviewed asset qualification. Unknown
versions/assets stay **not supported yet**. No model, authentication or session-store reads are
used to qualify an installation. Windows is unsupported; missing POSIX descriptor/flush guards
have no pathname-write fallback.

The preview includes exact changed byte ranges, SHA-256 hashes, permissions and config, observer,
activation, private-original, journal and receipt paths. Both start and end hook definitions are
included for Claude/Codex. Pi/pi1 use only auto-discovery of `extensions/vqro-session.ts`, never a
second `settings.json` extensions-array registration. Plugin configuration binds profile id,
revision and activation path; it adds no input, inbox hooks, coordination rights or context text.

Codex native `/hooks` approval is a separate human action. Install does not synthesize trust hashes,
replace notify or bypass disabled/managed-only policy. Unknown TOML/policy/feature qualification is
unsupported and `config.toml` is never written by this release. Installed Codex remains awaiting
native trust/observation, not falsely active.

## Filesystem effects and removal

Private originals (including existence and mode), planned after-hashes and step receipts are durable
under the selected vqro state `integrations/profiles/<id>/` **before** native writes. Originals never
enter workspace transactions, logs or command results. Parent descriptors, no-follow regular-file
checks, ownership/single-link checks and immediate identity/digest/mode checks fence ordinary
concurrent drift. Each adjacent-temp/file-flush/rename/parent-flush is atomic independently; the
multi-file operation is **not** one atomic transaction, and this is not a lock against arbitrary
non-cooperating same-user editors. No uncertain install is replayed.

Assets precede references; activation is last. Partial or uncertain work remains inspectable through
the private receipt, originals and journal. **Remove** revokes activation first, then removes unchanged
owned references before per-profile assets. Exact unchanged files restore their original bytes/mode
or original nonexistence. Human-edited settings get selective removal of unchanged owned hook nodes,
not whole-backup restoration. Edited owned fragments/assets conflict and remain in place for a new
human decision; unrelated edits are retained. An unchanged shared reporter is reused without rewriting,
retained on removal for cached commands, and never overwritten by a different asset version.

Successful removal reports **revoked-loaded**: already-running native code may remain cached until
the human reloads/restarts it, while the next callback sees revocation and stays inert. No runtime is
stopped or reloaded. Reinstalling uses a strictly newer profile revision so cached old callbacks cannot
adopt a new activation. Private originals/journals are intentionally retained for recovery.

Tests in `tests/test_agent_integrations.py` use only private fake homes/assets and fake version runners.
They never install into the human's configuration, contact a real backend or spend model tokens.
