# Core startup independent of its caller

## Observed failure (2026-12-27, EST)

Read-only live diagnostics distinguished the installed core's log from a client's log:

- `<state>/install-core.log`: a protocol cutover at13:51:30.600/.650, then a **terminate signal** stop at14:31:29.401.
- `<state>/serve.log`: a replacement started at14:31:29.497, matching its native process birth. It had already been
  reparented to the user manager but still shared an existing terminal shell's session and the terminal's cgroup.
- There was no corresponding stop/start record at the12:27 Herdr cutover in either file. No contemporaneous epoch
  sample was retained, so absence of a log record is not an independent continuity proof.
- Herdr's owner confirmed its server uses a user unit with `KillMode=control-group`. Reparenting, nohup, setsid or a
  new process group cannot escape a stop of that containing cgroup. The vqro logs identify termination, not a sender
  PID or a particular historical tree-walk syscall. The currently observed terminal unit itself had not restarted.

The installer already used `start_new_session=True`; the client used a reaped `__detach` intermediate plus
`process_group(0)`. Neither was a separate unit. Preserve the existing client-exec/reaper regression; escaping a parent
is not sufficient evidence of escaping its session or containing group.

## Mechanism and boundaries

The production Linux installer and client auto-start share the internal `__detach` launch boundary. A reachable user
manager starts a unique transient service with `Type=exec`, `Restart=no`, and explicit original log destinations.
Admission is not readiness: clients still observe the endpoint, and the installer retains connected-core PID, executable,
state and package-root verification. The launcher PID is never substituted for the actual core PID. The lifetime state
lock remains the one-core-per-state-directory authority, not the service name. Submitted/uncertain starts are never
replayed through a fallback. Caller-selected state, socket and package root remain pinned across launch.

`KillMode=process` is deliberate: a core service's teardown must not sweep backend-owned daemons merely because they
were originally reached through a provider. The core still shuts down its own supervised extensions. This is not a new
backend host, watchdog or persistence policy. Stopping the whole user manager, logging out under its native policy, or
machine shutdown remains outside this caller-unit isolation.

Caller environment values are supplied through `systemd-run --setenv=NAME`, not command-line values or a global manager
environment change. **That overlay alone is insufficient:** protected review P2 found that manager-only keys absent in
the caller would otherwise reach the core and its descendants. The service now enters a private exec-only bootstrap
with a whitelist taken from the caller **before** submission. It reads only those named values, clears the environment,
and execs exactly that selected environment into the direct core `serve` entry. Empty values remain present; omitted
keys remain absent. No values are stored in files or argv. The same service PID, file descriptors, cwd and umask survive
exec; the bootstrap cannot select UI/auto-start/launcher modes or another executable, and does not launch a second core.
UI-only identity/layout context is stripped, the caller's working directory/umask is retained, and
log paths remain `serve.log` for auto-start versus `install-core.log` for installation. Paths/arguments sent to the user
service require UTF-8; unsupported data reports an error rather than silently selecting a weaker mechanism.
The checked systemd259 D-Bus path carries argv/environment/working directory literally; do not double percent signs as
if writing unit-file text. See upstream [run.c](https://github.com/systemd/systemd/blob/v259/src/run/run.c#L1488-L1644)
and [property handling](https://github.com/systemd/systemd/blob/v259/src/core/dbus-execute.c#L3243-L3285); native controls
include percent/space paths. A private backend socket does not require hiding the runtime used to contact the user
manager: tests keep that orchestration runtime scoped while disabling/private-routing every backend.

When no user manager is reachable before submission, the Unix intermediate creates a new session and forks the core;
it exits before the long-lived UI can exec. This avoids retaining a core child or controlling terminal, **not** a later
containing-cgroup kill. The limitation is printed plainly at launch and carried as the generic optional hello
`startup_notice: "caller_restart_unprotected"` for `vqro status`. No notice is a protection guarantee.

- **Linux:** separate user service when available. Limited session fallback is explicit, never silent.
- **macOS:** client session/double-fork fallback; Unix installer retains its known new-session child. Both warn. No
  launchd job or survival of arbitrary external process-tree cleanup is claimed; native macOS qualification is pending.
- **Windows:** existing `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` core launch remains unchanged. It has no UI console;
  these flags do not establish escape from a containing Job Object. Windows remains experimental; no new native result
  is inferred from a cross-check.
- Explicit `vqro serve` and deliberately temporary qualification/test cores keep their existing foreground/owned
  lifetimes. `vqro call` is connect-only at this base. No core, UI or native input is automatically replayed/restarted.

## Qualification requirements

Mock-only controls cover literal arguments, log selection, inherited environment without values in argv, actual-PID
reports, visible limited-launch warning, uncertain-submission no-replay, and strict PID/birth observations. Rust launch
argument controls and the real client-exec/no-zombie regression remain required.

Native tests must use only private state, home, bin, extensions and backend endpoints and owned caller units. For installer and
client auto-start, assert the native core cgroup is **outside** the caller unit, stop that caller with `systemctl --user
stop`, and observe the same core PID/birth/epoch and successful status. Also exercise caller tree/group termination,
normal `vqro stop` with native exit proof, competing state ownership, existing log routing, a backend-lifetime sentinel,
and the visibly limited no-manager fallback. Environment controls additionally inject inert manager-side configuration
only into private test service properties (never the real manager globally): a copied pre-fix image must actually leak
those keys, and the fix must preserve their absence in the target, provider and native stand-in on **both** routes.
Observe delivery in the service's real Environment property, selected empty/literal values, target PID/entry/cwd/umask,
and one start, not only configured overrides. This is an explicitly labelled per-unit overlay model, not a claim of a
separate manager daemon or a live-user reproduction of P2. A session-only baseline/fallback surviving a single kill is not a passing
cgroup-isolation test. Never use the live core or actual user panes as test subjects. Native results must be receipted
separately; this document records requirements, not an unexecuted pass.
