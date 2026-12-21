# Rust process-test failures at gate 371bbc28

## Findings (2026-12-21)

This change is test-side only. It adds no retries and increases no existing test or
product deadline. CPU contention did not reproduce the original failures by itself:
30 baseline iterations of each affected test passed (eight busy workers sharing
one or four CPUs with the tests). Deterministic witnesses isolate the assumptions.

### Session observation is not publication acknowledgement

The original `items::process_stop_bypasses_a_hung_history_read_and_reaps_owned_native_child`
panicked in `Core::effect` while setting up the session, before testing Stop.
The gate's error retained `native_outcome: observed`, the actual native session,
`outcome: indeterminate`, and `publication_kind: timeout`. Native session creation
or resume was not the failed operation. Its later core-publication acknowledgement
did not arrive within the effect's one-second budget.

`src/bin/vqro-bridge-codex.rs:382–400` deliberately distinguishes these outcomes.
The supplied log cannot distinguish scheduler delay, slow IPC, or publication-lock
contention within that budget; calling this a reproduced sleep race would be false.
Holding exactly one `provider.sync` ACK reproduces the same failure deterministically.

The Stop test now waits for a matching public session and changed epoch, then for
the actual `thread/items/list` ledger event. It checks the effect reply separately:
only observed success or the specifically evidenced post-native publication timeout
is allowed. It waits for the first session request to finish before issuing resume;
queuing resume behind a held publisher can otherwise consume its dispatch budget.
Native creation/resume/history calls must each occur exactly once. Other tests still
require successful session-publication acknowledgements.

### Ignored SIGINT survives exec

`ctrl_c_interrupts_a_live_hello_wait` already waits for the real stderr progress
line before signaling the child. The missing assumption was signal disposition,
not child readiness. A non-job-control Bash background job inherits ignored SIGINT
and SIGQUIT. Exec preserves ignored signals, so a signal sent after the progress
barrier can still do nothing.

A private background Bash -> gate-slot -> Python probe observed ignored SIGINT.
The rerun log starts directly at gate-slot and Cargo, unlike a supervised full gate.
`gate-slot.sh` does not restore a signal ignored on entry; its shell traps cannot
undo that inherited Bash state. `scripts/check_lifetime.py:95–98` explicitly resets
SIGINT, SIGTERM and SIGHUP on both outer and inside paths, so full gates using that
supervisor do not have the same inherited-disposition problem. Nohup itself ignores
SIGHUP, not SIGINT. The original rerun's complete initiating shell command was not
included in the supplied log; the exact launching command is therefore unverified.

The test alone resets its CLI child's SIGINT to default in pre-exec. The product
CLI does not override a caller's deliberate signal policy. A subprocess regression
runs the original test with inherited SIGINT ignored; it fails before the reset and
passes afterward.

### Panic killed the process which owned the reaper

The original fixture launcher used Tokio `Child::kill_on_drop(true)` for the bridge.
Panic killed only that bridge. Its native-child monitor could no longer run, while
the fixture remained synchronously blocked waiting for a history release file.
The gate's leftover argv names exactly this test's never-release history fixture.

The test fixture now retains the bridge handle during unwind, closes shutdown-only
stdin, and observes/reaps its exit. The bridge's existing monitor closes native RPC,
then kills and waits for an unresponsive native child after its existing grace period
(`src/bin/vqro-bridge-codex.rs:173–193`). Cleanup uses a private process group only
as an emergency fallback; it polls owned exit state during synchronous unwind,
not sleeps to order test actions. A deliberate assertion after the history-start
barrier verifies that both bridge and native PID have been reaped. Reinstating the
former immediate-kill panic path makes that regression fail and leaves a live
native fixture; the private RED runner identified and killed only that new fixture
through a pidfd.

## Verification

- Deterministic RED -> GREEN: inherited ignored SIGINT; held publication ACK; panic
  during a native history read.
- Baseline CPU-only loops: 0/30 failures per original test. This is not evidence that
  the original scheduling-specific publication delay has been recreated.
- Fixed warm CPU-contention runs: 0/20 completed iterations per group. Each Codex
  group runs the three Stop/unwind cases plus the existing reconnect case; each CLI
  group runs the direct SIGINT case plus the inherited-ignore subprocess regression.
  The fixed loop launcher deliberately ignores SIGINT as well.
- The first fixed-loop invocation spent 12 seconds rebuilding under contention and
  hit the external runner's 25-second whole-invocation watchdog during its last test.
  It is recorded separately, not counted as a completed iteration. Nineteen following
  warm iterations and one additional warm iteration passed. No test timeout changed.
- Complete integration binaries: `cli_hello` 4/4 and `codex_provider` 23/23; zero
  warnings. Full release/quick gate and independent review remain integration work.

Raw logs are named `fpt-red-cli-regression.log`, `fpt-red-codex-held-ack.log`,
`fpt-red-unwind.log`, `fpt-before-results.json`, `fpt-before-hard-results.json`,
`fpt-after-results.json`, `fpt-after-warm-extra-results.json`, and `fpt-suites.log`
in the task's private evidence directory.

## Separate product-lifetime finding (not fixed here)

The private RED check uses the actual production Codex bridge binary. Killing just
its PID while native history is blocked leaves the native process alive. This is
not merely a fake test-runner ownership error: an uncatchable bridge-only termination
cannot execute its native reaper. Codex launch (`src/bin/vqro-bridge-codex.rs:117–126`)
and Pi's shared native launch (`src/native_process.rs:273–301`) set kill-on-drop but
no Unix parent-death signal or new process group. Unix background-command setup
adds no such mechanism (`src/program.rs:7–13`). Pi has the same structural exposure;
the follow-up below confirms survival with its blocked native fixture. A real Pi
runtime/model workload was not used.

Do not equate a bridge-only kill with normal backend terminal termination:

- vqro routes terminal kill through `vqro-herdr` and `terminal.kill`
  (`src/bin/vqro-herdr.rs:110–124`, `src/adapter/herdr.rs:300`).
- The available herdr-core source snapshot **1b0393f**, not attested to the installed
  binary, escalates HUP/TERM/KILL in `crates/herdr-core/src/runtime.rs:854–887`.
  Holder signal dispatch reaches `Pty::signal`, which signals both the original and
  foreground process groups (`platform/unix.rs:751–758`; `holder.rs:260`). Native
  Codex/Pi children inherit the bridge's group unless their runtime changes it.
  Thus that backend path should terminate non-detached native children as a group;
  this branch does not claim a private installed-backend resource-kill verification.
- A vqro core shutdown deliberately does not terminate backend-owned terminals
  (D14). Herdr-core shutdown is a different operation; the source snapshot sends
  holder GOODBYE/Shutdown and signals program groups (`runtime.rs:891–927`,
  `holder.rs:281–296`). Crash/holder recovery and actual installed behavior were
  not qualified here. A whole execution-host OS crash cannot leave a process running
  on that same OS; losing only a remote control connection is different.

Smallest follow-up to evaluate: backend-owned group/job lifetime, with explicit
platform-specific mechanisms behind a neutral contract. Linux parent-death signaling
(with its parent-change race checked) could cover a bridge-only loss, but not detached
native descendants by itself; merely making the bridge a group leader does not kill
that group when its leader dies. Windows needs qualified Job Object behavior and
macOS needs its backend's supported lifetime mechanism. Do not silently add a Linux-only
lifetime promise or a new supervisor in this test fix (D12/D14).

## Pi follow-up qualification (2026-12-21)

**Confirmed with the production Pi bridge and `fake_pi --no-read`: killing only the
bridge PID leaves the blocked native fixture alive.** This is a private Linux check,
not a live agent, model call or installed-backend terminal-kill qualification.

The probe used the existing built `vqro-bridge-pi` at test-only source pin `c2490846`,
a fresh private HOME/state/runtime root, an unused private core endpoint and a disabled
Herdr provider. No inherited `HERDR_*` environment or native bootstrap credential
reached the fixture. Gate-slot admitted the probe through the quick pool.

The actual readiness barrier was the fixture's `test_ready` emission, followed by
its kernel-observed `futex_do_wait` state (`tests/fixtures/fake_pi.py:99–102`). This
blocks before the initial `get_state` read, so it qualifies **startup-blocked native
lifetime**, not a registered endpoint running an admitted turn. Before the kill,
bridge PID 3306965 directly owned native PID 3306966; both shared process group and
session 3306965.

A pidfd sent SIGKILL to **only** the bridge identity. Its wait returned signal 9.
The native retained its original start identity, remained sleeping in `futex_do_wait`,
and was adopted by the disposable harness's private subreaper. Its pidfd was not
exit-ready. Thus a process group/session shared with the bridge does not, by itself,
terminate the native when only the group leader is killed.

Cleanup separately sent SIGKILL through the native pidfd, observed exit readiness,
and reaped it with `waitpid`. Both owned PIDs were absent afterward. No product change
or broader backend lifetime promise follows from this check.

Evidence: `fpt-pi-orphan-check.log` and its private `receipt.json` record the readiness,
parent/group/session/start identities, both wait results and verified cleanup. The
production bridge binary SHA-256 was
`6f8fa30ce5f10b05d85b0a43fbc53e4a45140c09c7a5758a2b8e5f2ae4168864`.
