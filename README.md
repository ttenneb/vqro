# vqro

One lean, standardized layer of workspace primitives over any multiplexer and any agent runtime. Humans and agents use
the same primitives to build and change their agent workspace; coordination is workspace behaviour too. Backends
(herdr-core, Rex, tmux, Zellij, ...) own execution; vqro adapts to them through thin adapters that declare capabilities.

Status: **a working prototype, and fluid.** It is usable daily over herdr-core, but protocols, extension APIs and
UI will keep changing as we learn (`docs/roadmap.md` for direction, `docs/build-plan.md` for the build log).

## Licence and contributions

All original vqro material—core, bundled extensions, SDKs, documentation and protocol specifications—is licensed
under **Apache-2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Dependencies and other third-party material keep
their own terms; [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) is the offline-generated Cargo notice inventory.
Contributions use [DCO sign-off, no CLA](CONTRIBUTING.md). Apache-2.0 grants no trademark rights: the vqro
name/branding, official builds and maintained extension repository identify the project, not every modified build.
The final name is **vqro** (D27); see [TRADEMARKS.md](TRADEMARKS.md).

## Install and run

Requires stable Rust, Python 3.11+, git and **Zig 0.17.1** for the vendored terminal engine.
Use `brew install zig` (check `zig version`), or `mise install zig@0.17.1`; set `ZIG` to its binary
or put it at `~/.local/zig-0.17.1/zig`. The first build fetches about 18 MB of Zig packages into
`~/.cache/vqro/zig-pkg` (override with `LIBGHOSTTY_VT_ZIG_PKG_DIR`), so it needs network once.

```sh
./scripts/dev-install.sh        # release build to ~/.local/bin/vqro, extensions to ~/.local/share/vqro/extensions
vqro tui                        # starts the core in the background if needed (herdr-core must be installed)
vqro status                     # core, extensions and connected UIs (flags out-of-date UIs)
vqro stop                       # stop the core; terminals keep running in herdr-core
```

In the UI, everything starts from the prefix (Ctrl-g by default, rebindable) or by clicking the `vqro` badge:
`n` new tab, `h`/`v` split, `x` close pane, `z` zoom, `s` sidebar, `w` switch workspace (each has its own
tabs), `,` settings, `:` all commands, `u` undo,
`!` safe mode, `q` quit. Settings has pages for extensions, interface, themes, keys (profiles: vqro, tmux,
screen) and more. The [Extensions guide](docs/extensions.md) covers the searchable catalogue, detail/actions and static manifests.
Agents and scripts drive the same primitives with `vqro call <method> '<json>'` and
`vqro run <command> '<json args>'`. Discover a bounded page with `vqro commands --prefix tabs.` or inspect
extension-authored arguments with `vqro help tabs.close`; add `--text` for short purpose/args/example/impact help
([discovery and quoting](docs/recipes/command-discovery.md)). `run` and `call command.invoke` use script
interaction: all commands still run without a script declaration; required chooser requests refuse with a next action.
The named `--legacy-interaction` path retains interactive chooser results. Errors give one
display-only `next:` action (`run --json` preserves the structured error); nothing resends an uncertain effect.
Start with the checked [identity/inbox recipe](docs/recipes/agent-identity-inbox.md)
and [assigned-work report/ACK recipe](docs/recipes/assigned-work-report.md); idle or own-pane final text is not a return report.
**Restart agent…** is in the agent pane menu and palette; **Restart all agents…** is in the palette and Settings → Agents.
Both confirm first, preserve Pi's native conversation/account/model/thinking and original pane, wait for idle with
cancellation, and never replay input. A runtime missing the native guard needs explicit risk confirmation and a
causal native status read after owned input drains. A bridge missing both checks can wait until its bridge
reports its turn finished with nothing queued in one live consecutive-sequence publication, or accept a separate
per-agent human idle confirmation. The bridge publication is coalesced, not native-event-bound queue evidence.
Snapshots and quiet timers never authorize a stop; bulk never supplies human confirmation. Raw recovery sends
made directly through `resource.invoke` are not held.
**Reopen saved Pi session…** is the owner-only command for a closed Pi pane whose saved restore record
remains. Confirm with Cancel initially selected, quit all other Pis using its file first, and check the new
paused tab before normal Unpause. It keeps saved configuration/testing and never replays input; managed
inventory is not a global file lock ([reopen guide](docs/recipes/reopen-saved-pi.md)).
**Agent settings → Session** shows the reported session id and native file separately, with exact Copy path.
Pi's local **/session** opens the same panel without sending input. Missing files are not guessed, and filename/id
mismatches stay explicit. **Open in Pi is omitted** until its single-writer protection is complete; Export is also
omitted ([session guide](docs/recipes/agent-session.md)).
Pi's bounded saved-file/cache observation can fence **new** input after a saved-session change. One plain warning
offers **Restart safely**, which keeps the conversation; it never identifies a writer. Slow/unavailable checks
are transient checking, not a permanent change fence. **Reload saved history** changes only the view, not Pi's active context or the fence;
quit other copies before guarded Restart. Pi still owns already-admitted work; nothing clears or replays it
([saved-session change guide](docs/recipes/pi-saved-session-change.md)).
New Pi bridges keep the same native process through Core stop/restart, registration unavailability/timeouts,
and hard remote identity-IO errors. Reconnect rechecks the current native session/identity, republishes facts,
and never replays input or clears Pi's own queue or saved-session fences. After three unsuccessful connection
attempts a plain warning says Pi is still running; retries have bounded backoff. Genuine authorization/protocol
refusals still end cleanly. **Existing bridges keep their old code:** the first full install needs the normal
idle/cutover checks and a human-approved guarded restart round afterward.
Protected launch-notice links follow an attested same-session successor without rewriting original receipts.
Both legacy routes use the same protected boundaries without upgrading their weaker idle evidence; a disarmed or
aborted restart carries nothing. Off and pause still win; later ordinary inbox moves need an explicit owner action.
A bridge/plugin-changing install report offers the bulk confirmation, never runs it automatically
([restart guide](docs/recipes/agent-restart.md)).
On Linux, installer and UI auto-start place the core in its own transient user service when a user systemd
manager is reachable: ending the calling terminal's unit does not stop that service. It does not auto-restart.
Without that manager, session detachment is limited: a containing group shutdown can still kill the core;
a plain warning appears at launch and in `vqro status`. `vqro call` remains connect-only. Explicit `vqro serve`
remains foreground, and `vqro stop` still stops the core without taking over backend process lifetimes.
See [platform limits and launch evidence](docs/research/core-caller-detachment.md), including macOS/Windows limits.

A normal reinstall restarts the core and any open UI restarts into the new build. For a qualified pure extension commit,
`./scripts/dev-install.sh --extensions-only` switches an immutable closure through the existing extension lifecycle without
a core/UI restart; unqualified or mixed changes refuse ([eligibility, effects and Undo](docs/recipes/extension-only-release.md)).

**Native Windows:** experimental. The background-extension console-window storm has a local fix,
with detached-core restart and installed desktop/TUI smokes passing. Services were stopped after testing.
The full gate is still not green and `dev-install.sh` is Unix-only. See the [Windows install attempt and friction log](docs/research/windows-native-install.md)
for prerequisites, the tested local installation, private fixture reproduction and remaining failures. Those native
results cover the human patch predecessor; the consolidated follow-ups still require a native rerun. Treat it as experimental.

Upgrading a pre-rename installation is a one-time offline operation: use the copy-only migration utility in
`scripts/` (`--help` first), with old UIs/launchers closed and the old core stopped. It retains the old state as a
backup, refuses an existing destination and never changes live backends or creates compatibility links. The
operator installs the new binaries/extensions and chooses any temporary endpoint handoff for existing clients.

### New Codex agent

Choose **New Codex agent** from commands. The bundled `codex` extension starts `vqro-bridge-codex` and
`codex app-server --stdio` on the terminal host. The launcher waits on resource events within its caller's command
budget. When the agent is observed, it
records the actual SDK caller's request-route default (human for human starts, coordinator preference for
coordinator starts, with human fallback), creates one empty session and opens a new agent tab. Each launch
gets its own `p:<uuid>` identity. No prompt is sent; Codex's native `admit` delivery remains an explicit choice,
not a fabricated strict start mode. If registration outlasts that command budget, the reply plainly says
`starting`: its route and session are **not set up yet**. Once it appears, explicitly run
`vqro run agents.finish_launch '{"host":"<host from the launch reply>"}'` as the original launching principal or
workspace owner. Use the optional `launcher` hint from `finish_launch.args` if locator publication is still pending;
the dispatcher verifies the current command owner either way. This finishes setup only; it never spawns or sends
a prompt. Repeating it reports `already set up` without repeating effects; a partial attempt is never replayed.
A launcher restart loses its in-memory callbacks and reports that loss instead of guessing or replaying.

`codex.settings` / `doc/settings/codex` configure a list of literal `{name, argv, bridge_argv?, bridge_env?,
codex_home?, home?}` runtimes. Optional profile paths resolve on the terminal host and become `CODEX_HOME` / `HOME`;
absent settings use Codex's own normal login/profile, as if started by hand. vqro and its adapter never read,
copy or write credentials or native profile files; Codex owns its own authentication/state. Do not put credentials
in workspace settings. Disabling the launcher does not stop existing agents. Failed UI/routing/session setup
leaves the already-observed host visible for recovery and never replays a launch or native session creation.

### New Claude Code agent (headless route 1)

`claude-code.new` starts `vqro-bridge-claude` and the explicit native Claude executable on the execution
host, using the existing agent UI and request-routing primitives. The separate native-TUI Claude route is
unchanged. No prompt is sent on startup, no bare mode is selected, and vqro does not read/copy native
credentials, profiles or transcripts. Claude owns its own login/settings. Each launch gets a fresh explicit
endpoint principal, not a claim about native tool-process identity.

`claude-code.settings` / `doc/settings/claude-code` configure `{name, argv, bridge_argv?, bridge_env?}`
runtimes. The bridge owns stream formats/permission transport and refuses positional startup prompts,
conflicting transport flags and unsupported launch options. Never put credentials in workspace settings.
Only text admission is declared, not strict-start placement; receipt admission and native completion remain
separate. Literal `client_composed` input is currently source-qualified for CLI **2.1.329**; an unknown
version remains observable without a guessed literal-send capability. Native hooks can still transform input:
receipts retain `may_transform:"unknown"` rather than claiming no transformation.

This adapter projects conversation/tools, bounded consent forms, interrupt, startup metadata and
turn-scoped availability, plus native task/child observations, scoped child items and structured tool-output
plans. Qualified native `stop_task` is exposed as `agent.object` cancel for observed tasks/children; an ACK is
accepted, not an observed stop. Child send/resume/close, plan writes and settings mutation are absent, never
emulated. Native root interrupt remains all-work; no first-attach flags or per-task pane affordance are added.
It does not claim native-TUI parity, complete native queues or transcript history. Native queue stays unknown; the separately named
vqro input ledger is not native evidence. The private execution-host restart helper enables guarded
`claude.restart`: default refusal for unknown/running background, explicit background-loss override only,
observed old exit before exact-session resume, and no adapter input replay. A missing helper never prevents
ordinary initial launch. Helpers/auth/model behaviour remain separately qualified; see
`docs/research/claude-code-route1.md` for boundaries and evidence.

Development: `cargo test`; `.run/harness.py` (ignored) drives `vqro tui` in a pty for UI checks against a scratch
core (`VQRO_STATE_DIR`, `VQRO_SOCKET`, `VQRO_EXTENSIONS_DIR`, `vqro serve --fake`).

Protocol: `docs/spec/core-protocol.md`.

## Read in this order

1. `docs/vision.md`: why, principles, non-goals, risks
2. `docs/decisions.md`: what is decided (D14 is the center; D15–D19 shape everything since)
3. `docs/architecture.md`: how it fits together
4. `docs/spec/core-protocol.md` (living primitives) and `docs/spec/provider-v0.md` section9 (implemented providers);
   `workspace-v0.md` / `backend-adapter-v0.md` are superseded sketches, not alternative wire APIs
5. `docs/roadmap.md`: milestones, exit tests, kill questions
6. `docs/test-plan.md`: what to test now and why; `docs/experiments/` for details
7. `docs/open-questions.md`
8. `docs/research/`: evidence (backends, agent runtimes, protocols and UI, extension models, prior-art tools, execution hosts, two reviews; `withdrawn/` holds superseded specs)
9. `docs/setup.md`: reference clones and tools for a new machine
