# Native tier-1 terminal restore

Tier-1 restoration is extension policy in `extensions/agent_restore.py` and `extensions/tier1.py`.
It uses ordinary workspace transactions, protected operational claims, backend spawn and coordination scopes;
there is no core runtime classifier, transcript discovery, input replay or process supervisor.

## Platform boundary

Native restore requires the public fresh D23 `files_shared_posix(original_resource)` affirmative result and
current matching source/provider-generation, POSIX, shared-root and epoch facts. Unknown/remote evidence,
unavailable sources and Windows do not qualify; names, sibling resources and cached availability prove nothing.
D23's nonce read proves only that file/read instant, not a subtree, physical identity or future lifetime.

Restore-owned static artifacts are copied into a private atomic bundle under the exact challenged core state
root: wrapper/transport, Claude hook/fresh settings, Pi pull, selected account imports and selected testing
plugin/skill/Python/manifest closure. Bounds: 64 members, 128 MiB/member (the debug hook is about 100 MiB),
256 MiB total. Sources and destination hierarchy reject symlinks; existing nonces are never overwritten.
The backend wrapper checks all members' confined regular paths, sizes/hashes, executable access, manifest
hash and nonce before native exec, and refuses an unbound endpoint. Native executable, session/cwd and user
profiles remain backend-owned, not copied or attested; no credential/profile/session-store discovery occurs.
Only a fresh matching hook/plugin session report carrying `{v:1,launch,bundle_sha256}` confirms resume.
Without it, unknown stays closed/fenced; a positive startup exit may permit the existing shell fallback.
Optional testing remains separately verified (or `NOT VERIFIED`) when invoked. Bundles survive unknown
outcomes and are swept only after exact owned launch/resource/manifest-digest intent binding plus positively
available terminal completion. `restore_bundle` records that cleanup intent, never native execution proof;
resource titles do not qualify. Every ancestor is opened without symlink following; recursive content deletion
retains the exact inspected bundle descriptor, so a real-directory name replacement is not traversed. Only
non-recursive best-effort `rmdir` of the entry follows; nonempty replacements stay untouched, and empty
owned directories may remain. Unknown/unbound bundles are retained.

Evidence: `test_tier1_staged_restore.py`, `test_tier1_assets.py`, native reporter fixtures and the private Linux
herdr E2E now execute the actual staged pull/hook reporters. The tmux E2E demonstrates unknown-proof shell
fallback with zero native resumes. No native macOS runtime qualification is claimed.

The Unix-only Claude hook and wrapper spawn/exit lifetime
are not qualified on Windows. Windows creates no tier-1 reservation/adoption record, registers no resume
command and removes persisted tier-1 Unpause affordances. Direct restore refuses before any record read or
native spawn using the explicit pre-spawn kind and the visible cause `tier-1 restore is not supported on
Windows yet`; pre-existing reservations take the owned plain-shell fallback. Portable tests cover that
branch; they do not claim native Windows execution support.

## Evidence and ownership

- Claude reports the hook's native `session_id` and `cwd` on SessionStart/UserPromptSubmit. Pi reports
  its native session ID/file/cwd on hello/reconnect and session switch. Both preserve the launch declaration
  with CAS under the endpoint principal; missing rows are not recreated and uncertain writes are not replayed.
- Launch reserves `doc/agent-restore/views/term-<rN>` before exposing the pane, even before a session is known.
  The observer follows later native reports, including a final durable report loaded after a core restart.
  Session identity is never inferred from titles, argv, filesystem scans or native profile stores.
- Existing live declared tier-1 terminals can be adopted through the same create-only bounded record helper.
  An explicit launcher argv is preferred; older wrappers require an exact configured argv match. Missing
  restart argv does not invent a configuration: the owned fallback is a plain shell.
- A named Pi account retains its nonsecret exact account/alias descriptor and registry revision. Restore
  re-resolves that same selection; a missing or changed binding refuses resume visibly, never selects shared login.

## Restore

The pass waits for the shell-restore epoch receipt. Tier-1 views defer per host until a fresh workspace snapshot
reports that provider connected with its inventory synced; cached live/unavailable sources remain deferred.
Authoritatively live sources are left running, while absent/restart-ended sources can resume. Deferred/unclaimed
views are reconsidered on provider/resource facts, with one worker and no second attempt for a dispatched view
in the same epoch. Facts arriving during that worker are consumed afterwards rather than lost. A single coalesced
readiness timer also wakes deferred/unclaimed views after transient reads, without requiring another external
event: delays back off from 0.5 to 5 seconds, never run a second worker, and stop when no eligible view remains.
Claimed/unknown native effects are never eligible for this scheduled retry.

The pass claims each native runtime/session in the existing operational domain before any native effect. It starts a new backend terminal, with fresh principal and
per-launch hook/plugin wiring, using literal `claude --resume <id>` or `pi --session <file>`. No input is sent.
A live terminal plus the requested native session report is confirmation; terminal spawn alone is not.
A live/disconnected original terminal or an already-running matching native session refuses another launch.
Known validation/preparation refusals use `restore_pre_spawn_refused`, only before `resource.spawn` is called.
Generic dispatch errors are never reclassified as evidence that nothing spawned. The helper also reads a fresh
provider snapshot before its attempt fence: `restore_provider_not_ready` means no native spawn was attempted,
so only that view's own un-dispatched claims can defer for a later ready inventory. Source/same-session exclusion
uses that same synced snapshot, not an earlier list. The plain-shell fallback rechecks source liveness in its
last fresh inventory too; a live source is preserved without a shell spawn or pane rebind. Both helper-only kinds are
demoted to `indeterminate` if returned by native spawn dispatch, never trusted as lower-layer proof.
Claude and Pi tier-1 keys share the corresponding structured runtime's de-duplication identity.

The original terminal view is CAS-repointed, never typed into or replaced with an agent panel. Known
non-applicability/observed native failure gets a new plain shell in the recorded folder, with no pane note.
Uncertain native/shell effects remain fenced across extension and core restarts; they are not called failures
and never authorize another spawn. A concurrently edited pane wins its CAS and is preserved.

Restore issues no receive grant. It uses an existing owner-issued pause-only grant where applicable;
otherwise the endpoint remains default-denied and the missing explicit restart pause is visible. Only the
owner's explicit Unpause grants the exact new principal receive and opens the recorded restart/default gate.
A newer unrelated pause stays closed. Reporting re-key and cascades reuse the existing protected receipts.

## Qualification

- `tests/test_tier1_claude_session.py` and `tests/test_pi_pull_session.py`: synthetic native observations,
  configured principal/CAS, no native models or logins.
- `tests/test_tier1.py`: fresh wiring/resume argv, source-live refusal, account binding, wrapper resolution,
  exact native confirmation and failed/unknown outcomes.
- `tests/test_tier1_restore.py`: reservations/adoption, same-pane binding, session de-duplication, owned shell
  fallback, across-epoch no-replay, explicit Unpause and concurrent pane edits.
- `tests/test_tier1_restore_connector.py`: actual launcher-to-policy missing-account-plugin refusal,
  owned shell fallback and visible cause, without mocking the native restore helper.
- `tests/tier1_restore_e2e.py`: private core/tmux and fake native Claude/Pi CLIs, persisted native reports,
  backend/core restart, same pane/session/folder, closed restart gates and owner Unpause. The fake Pi runtime
  emits the documented native observation shape; actual plugin hooks are tested separately above. This is not
  a real-runtime, model, login or native Windows qualification.

Ordinary Claude resume retaining its ID is supported by the upstream CLI reference's `--fork-session`
definition (new ID *instead of reusing the original*). The hook always records what it actually receives;
this work adds no new real-Claude measurement. See `extensions/tier1.md` for that source link.
