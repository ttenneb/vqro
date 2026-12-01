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
