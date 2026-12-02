# tier1: Claude Code and Pi agents with vqro's inbox plugin

`tier1` adds two launch commands (the command list; no tab-bar button):
- **New Claude agent** (`tier1.claude`);
- **New Pi agent (tier 1)** (`tier1.pi`).

Each starts the runtime in a new backend terminal tab, as you would by hand. It also wires vqro's tier-1 pull plugin
(coordination-v0 §7) **for that launch only**. Your own `~/.claude` and `~/.pi` are never read or written by vqro.

- **Claude Code:** `claude --settings <file>`. The file holds only the hooks block of `vqro-claude-hook settings`. It is
  written per launch into `<vqro state>/tier1/claude-<nonce>.json` (directory 0700, file 0600). It is removed once its
  terminal has ended.
- **Pi:** `pi -e <extensions dir>/tier1/vqro-pull.ts`. `scripts/dev-install.sh` installs the plugin there.

`vqro-claude-hook` is found in this order: `doc/settings/tier1.hook`; beside the running `vqro` (where dev-install
installs it); `PATH`. Without it, New Claude agent refuses before starting anything.

## What a launch does

1. **Spawn.** `resource.spawn` runs `tier1_run.py -- <runtime argv>` in a terminal named `<runtime>-<nonce>`, with
   `VQRO_PRINCIPAL=p:<fresh uuid>` and `VQRO_TIER1_LAUNCH=<nonce>`. This happens exactly once and is never retried. The
   core records that principal as the terminal's `principal`; the plugin binds the same one at its hello.
2. **Declaration.** In your command (attributed to you), `tier1` records `doc/agents/terminals/<rN>` = `{pull: <the
   plugin's own declaration>, launch: <nonce>, app}`. The declaration comes from `vqro-claude-hook declaration` or the
   Pi plugin's `PULL_DECLARATION`.
3. **Grant.** Through `coord.grants`, it grants the new principal `receive` on `agent:<rN>`.
4. **Resume.** It resumes the new agent's inbox (`coord.scope resume agent:<rN>`): starting the agent is your intent.
   If coord refuses (no coord extension, a missing grant, or a stale preview), the inbox stays paused, and the launch
   notice says why. Nothing is retried.
5. **Wrapper.** `tier1_run.py` finds its own terminal by name, waits up to 10 s for the declaration with its nonce and
   for the grant, and then execs the runtime with `VQRO_AGENT=<rN>`. On a timeout or a core problem it still starts
   the runtime without `VQRO_AGENT`, so the plugin stays inert, and prints one line saying why. It never blocks you.
6. **Tab.** The terminal opens in a new tab (`tabs.show`). No prompt is sent.

**Request routing (AS10c'):** for an agent the workspace owner starts (the core's record of who invoked the
command, never its arguments), the same transaction as the declaration records `doc/agents/request-routes/<rN>` =
`{route: "human"}` (coordination-v0 §6.2). It is a creation (`expect: 0`): an existing endpoint's route is never
rewritten, and nothing is retried; a refused write is named in the launch notice. A launch by another principal
records no route (missing means human); coordinator-launched routing is the coordination layer's.
No launch mints restore authority. The restore pass uses an existing owner-issued pause-only grant when
its scope covers the new endpoint; without one, delivery stays default-denied and the missing restart pause
is reported. The owner's explicit Unpause grants receive on that exact restored endpoint before opening only
the recorded restart/default gate.

## Restore launch wiring

Native restore requires a fresh affirmative D23 `files_shared_posix` observation for the **original terminal**,
with its current provider generation/root/epoch still matching the final inventory cut. Unknown, unavailable,
Windows or unshared contexts refuse before native dispatch and take the owned plain-shell fallback. Provider
names, sibling resources, connected flags and machine IDs are not substitutes. The nonce read proves only that
file at that instant, not an entire directory, physical co-location or a future mount lifetime.

Each restore stages a private, no-overwrite bundle under that exact state root: wrapper/transport, copied Claude
hook and fresh settings, or Pi pull plus selected account/testing dependency closure. Missing required sources,
symlinks or incomplete copies refuse before dispatch. Staging uses retained no-follow directory descriptors
for all writes, publication and unpublished cleanup, with parent identities checked before publication; no
pathname-write fallback exists. The producer also runs the shared verifier before dispatch to catch already
observable local failures. Only the backend reads establish backend access. The backend wrapper checks the launch nonce, manifest
hash, every required regular confined file, size/digest and executable access **before native exec**; it also
requires the fresh endpoint declaration to bind. Native executable/session/cwd and user-owned native profiles
remain backend-owned inputs, not copied credentials or attested assets. Claude hook state is bundle-local.

A matching fresh native hook/plugin report of `{v:1,launch,bundle_sha256}` is required before `resumed`.
File checks alone, a spawn reply or silence cannot confirm it; unconfirmed dispatch remains closed and fenced.
Optional setup-testing is separately qualified when used, otherwise `NOT VERIFIED`. Cleanup has its own
`restore_bundle: {v:1,resource,launch,manifest_sha256}` declaration binding (intent, **not** native execution
evidence). It requires that exact owned terminal's available finished state and matching manifest/launch/digest;
names never qualify. Missing/unknown bindings remain. POSIX cleanup opens every ancestor without following
symlinks and recursively clears through the **same verified bundle descriptor**, never re-opening its nonce
name. Only non-recursive best-effort `rmdir` follows; a nonempty replacement is untouched, and an empty
owned directory may remain if its entry moved or removal fails. Private Linux
herdr evidence covers actual staged reporters; native macOS/Windows runtime qualification is not claimed.

On Windows it creates no launch/adoption
reservation and registers no native resume command. Any direct restore path refuses before record reads,
bootstrap/wiring or spawn with `restore_pre_spawn_refused`: **tier-1 restore is not supported on Windows yet**.
An existing reserved pane falls back to a plain shell with that visible cause, never native resume or an
Unpause advertisement. Ordinary explicit initial launches are unchanged. Portable branch tests establish
this refusal, not native Windows hook/wrapper lifetime qualification.

An initial launch records the known `term-<rN>` pane through agent-restore's `tier1_record_launch` helper
**before** `tabs.show` publishes the pane. The terminal declaration also retains
`launcher: {runtime, argv, cwd, account}` for adoption, before account-provider and per-launch
settings/plugin/testing wiring is appended. Named Pi account metadata includes the exact nonsecret
`{id, provider, native_provider, kind, revision}`; restore re-resolves the same registry selection and refuses
missing, changed or unusable bindings rather than falling back to shared login.

The internal `tier1.restore {view, record}` command verifies the fresh durable record matches and spawns a **new** terminal on the recorded provider, with a fresh
principal and hook/plugin wiring, and exact native resume (`claude --resume <id>` or
`pi --session <file>`). It never opens a tab, resumes the inbox or sends input. Only a live terminal plus a fresh
native declaration reporting the requested session id and this launch's verified bundle returns `resumed`; observed terminal exit returns `failed`,
and an unavailable core or expired confirmation window returns `unknown` with the new resource/principal.
Restore never issues receive grants. Missing receive is a warning, not a native resume failure: the restore
wrapper resolves the new endpoint from its nonce/declaration without receive authority, so native observations
still work while the inbox remains default-denied. Owner Unpause must explicitly grant receive. Unknown is not permission to duplicate a launch or open a fallback shell; repeat attempts
for the same native session are fenced for the extension's lifetime. The confirmation polling window is
10 seconds; each public RPC retains the SDK's own bounded call deadline.

Recorded startup prompts, session/fork/transport flags and unrecognized options are refused before spawn.
Only source-checked configuration flags are accepted for restore; normal explicit initial launches are unchanged.
Unknown session/file or folder also refuses before spawn. Proven preparation/validation refusals use
`restore_pre_spawn_refused`, allowing agent-restore to open a plain shell with a visible cause. The refusal
boundary ends before `resource.spawn` is dispatched: spawn and post-spawn unavailable/timeout errors never
become that kind, and remain fenced without fallback or replay. Changed durable records and may-live/repeat
conflicts also retain their non-fallback classification. Agent-restore owns binding to the old pane, restart
pause, deduplication and plain-shell fallback; terminal spawn alone is never a native resume receipt.

## Native session observations

The Claude hook writes `session: {id, cwd?}` on its existing `doc/agents/terminals/<rN>` declaration at
`SessionStart` and `UserPromptSubmit`, using the launcher's principal. These are only the native hook's
`session_id` and `cwd`, not a title, argv guess or transcript lookup. New observations replace the session
object while preserving the launcher fields. An unchanged observation makes no write; a missing declaration
is not created, and a refused or uncertain CAS is not retried. Subagent hooks do not report a parent session.

Claude's [CLI reference](https://code.claude.com/docs/en/cli-reference#cli-flags) specifies that `--fork-session`
creates a new ID **instead of reusing the original** with `--resume`/`--continue`: ordinary `--resume <id>`
therefore retains that ID. This is upstream documentation, not a new real-runtime measurement. The hook always
records the ID actually reported, including a new ID after `/clear` (the existing real-TUI evidence is in
`docs/research/claude-code-hooks.md`). No model or real login is needed for the synthetic session-report tests
in `tests/test_tier1_claude_session.py`.

## Native Pi session observations

At hello (including a reconnect) and on `session_start` (startup, switch, fork or reload), the Pi pull plugin
updates the existing `doc/agents/terminals/<rN>` declaration with
`session: {id, cwd, file?}`. These are Pi's `sessionManager.getSessionId()`, `ctx.cwd`, and
`sessionManager.getSessionFile()`; an ephemeral session has no `file`. No transcript, title or argv is inspected.
The write preserves the rest of the declaration and uses its version as a compare-and-set, attributed to the
plugin's hello principal. Missing declarations are not created; refused or uncertain operations are not replayed.
A later reconnect hello makes a fresh observation: it reads the current native session and declaration/version
again, rather than resending the previous CAS. Reporting failure does not prevent inbox startup. This observation
alone makes no restore guarantee.

Synthetic coverage: `tests/test_pi_pull_session.py` runs public Pi hook fakes against a private wire peer
(no Pi runtime, model or login), covering startup/switch, preserved declarations, CAS, missing declarations,
refused/lost writes, ephemeral sessions and unavailable identity.

## Settings

`doc/settings/tier1` holds `{claude?: argv, pi?: argv, hook?: path}`. The default argv is `["claude"]` and `["pi"]`;
argv are literal, never shell strings.

## Off and recovery

- Nothing else depends on `tier1`. With it off, or in safe mode, already-launched agents keep running as plain
  terminals, and their plugins keep working while the core is reachable.
- With coord off, agents still start; the notice says the inbox is not open.

## Tests

- `tests/test_tier1.py` (fake core):
  - argv per runtime, the private settings file and its modes;
  - a fresh principal and nonce per launch;
  - the declaration, grant and resume order;
  - a refused resume;
  - a missing hook;
  - the settings-file sweep;
  - the wrapper's resolution, timeout and exec.
- `tests/tier1_e2e.py` (opt-in; real Claude Code and Pi, fake models, a private tmux backend through vqro-tmux):
  - both launches;
  - the principal, declaration and grant;
  - a boundary message reaching Claude Code at its next turn point;
  - a start message waking the idle Pi;
  - the private HOME's `~/.claude/settings.json`, `~/.pi/agent/settings.json` and `models.json` byte-identical
    afterwards.
