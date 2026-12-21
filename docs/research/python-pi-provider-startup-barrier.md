# Python Pi provider test startup barrier

## Gate 104b7dcc: root cause (2026-12-21)

The supplied gate log contains five `test_pi_provider.BridgeTests` errors. The
assigned backoff test is **not** a three-second ready-wait failure: its traceback
ends in the one-second `retries()` observation (`tests/test_pi_provider.py:651`
at the failing pin). Four other tests time out waiting for bridge readiness.

Before any source edits, the backoff test passed 10/10 with eight busy workers
sharing one CPU with the test. With 32 busy workers on that same CPU, it failed
6/10 with the same retry-observation timeout. Additional read-only instrumentation
showed four failures in five runs: each failed bridge had **zero connector attempts**
and had already ended with `Pi did not accept startup metadata request`. Its native
fixture had exited cleanly, not crashed.

The fake Pi interpreter had not answered the initial `get_state` within the test's
0.5-second RPC budget. `PiRpcClient.start` returns after OS subprocess creation,
not after the child interpreter/fixture is ready (`extensions/pi_bridge/client.py:104–118`).
`Bridge.run` then immediately requests metadata (`extensions/pi_bridge/program.py:515–523`).
A startup timeout ends the bridge before its reconnect loop begins. The backoff
test nevertheless waited for retries, while other tests could only see their
three-second ready wait expire. The same mechanism can explain the other four
errors; their exact original failure state was not recorded in the supplied log.

## Test-only fix

- The existing fake Pi has an **opt-in** `--ready-event` notification immediately
  before its stdin request loop (`tests/fixtures/fake_pi.py`). Other fixture users
  are unchanged.
- This provider test suite wraps the real native-client factory and waits for that
  notification through its journal revision/wake primitive. Only then is the client
  handed to `Bridge`, so its first RPC deadline no longer measures interpreter
  imports. The existing three-second readiness bound and 0.5-second RPC deadline
  are unchanged. A cancelled/failed factory wait closes its owned native client.
- The backoff test waits for the first actual connector attempt before starting its
  one-second retry observation. A third-attempt event replaces ten-millisecond
  polling. Its measured delay floors and shutdown checks remain intact.
- A barrier test proves that spawn/another native event is insufficient, and that
  the waiter subscribes after the observed revision and completes on `test_ready`.

No production code, deadline, retry policy or automatic replay is changed.

## Verification

- Before: 6/10 target failures under 32-worker, one-CPU contention; 0/10 with eight
  workers. Diagnostic repetitions independently observed the pre-reconnect startup
  metadata failure, not a reconnect scheduling failure.
- After: **0/20** target failures under the same 32-worker, one-CPU setup.
- Complete provider module: **45/45**; native client module: **36/36**, no warnings.
- Additional loaded repetitions of the four other ready cases were not admitted
  through the shared quick pool during two bounded waits. They were not executed
  or counted as test failures; their ordinary provider-module runs passed.
- Evidence names: `fpt-py-before-hard-results.json`, `fpt-py-diagnose-*.log`,
  `fpt-py-after-results.json`, `fpt-py-provider-suite.log`, and
  `fpt-py-client-suite.log` in the private task evidence directory. The runner used
  a private HOME/TMPDIR, a clean environment and pidfd cleanup/reaping of only its
  own processes; no live core/backend/agent was involved.

## Separate product-policy assessment (report only)

**The 0.5-second deadline is test-only.** This suite supplies `PiLimits(deadline=.5)`;
the Python native client's normal default is **5 seconds**
(`extensions/pi_bridge/client.py:26`), and the legacy Python CLI does not override
it (`extensions/pi_bridge/__main__.py:40–45`). The deadline is computed when the
request starts, before its write, not when the first stdout byte arrives
(`extensions/pi_bridge/client.py:245–276`). It follows OS spawn completion and thus
includes any remaining native interpreter/application startup.

Consequently, a real Pi startup that takes more than that remaining five-second
budget to answer `get_state` can produce the same Python diagnostic and shutdown
path (`extensions/pi_bridge/program.py:519–523,554–558`). That is a source-qualified
possibility, not a measured real-Pi failure in this task.

The default Rust bridge also calls `get_state` with a five-second budget immediately
after `Native::spawn`; it does not wait for readable native stdout first
(`src/bin/vqro-bridge-pi/main.rs:142–165`). Its native call computes an absolute
request deadline before submission (`src/native_process.rs:362–366`), and unconfirmed
startup enters its termination/owned-child-stop path. This test fix does not change
that product policy or claim a native-runtime readiness capability which Pi does
not report. Any startup-policy change requires separate qualification/decision.
