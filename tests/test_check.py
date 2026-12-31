"""Gate outcome/receipt regressions: actual shell/Python blocks, private files, no backends."""
import sys
import unittest

if sys.platform == "win32":
    raise unittest.SkipTest("check.sh controls require POSIX shell, flock and executable-bit fixtures; native gate is check.ps1")

import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "scripts/check.sh").read_text()
RECEIPT_PROGRAM = SOURCE.rsplit("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
SCHEDULER = SOURCE[SOURCE.index("# Registration order"):SOURCE.index("sensitive()")]
MODEL = SOURCE[SOURCE.index("opentui_model() {"):SOURCE.index("\nstep opentui-model")]
RUNNER = SOURCE[SOURCE.index("# Registration order"):SOURCE.index("\nno_warnings()")]
DURABILITY_SUITES = ('e2e-coordination-review', 'e2e-testing-unit', 'e2e-testing-integration',
                     'e2e-testing-finish-gate', 'e2e-agents-ui', 'e2e-upgrade', 'e2e-upgrade-opentui-matrix')


def select_bash(path=None, initial='/bin/bash'):
    """Match check.sh: keep a suitable initial Bash, else first PATH Bash >= 4.4."""
    path = os.environ.get('PATH', '') if path is None else path
    candidates = [initial] + [str(Path(directory or '.')/'bash') for directory in path.split(os.pathsep)]
    for candidate in candidates:
        try:
            probe = subprocess.run([candidate, '-c',
                '(( BASH_VERSINFO[0] > 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4) ))'],
                capture_output=True, timeout=5)
            if probe.returncode == 0:
                return str(Path(candidate).resolve())
        except OSError:
            pass
    raise unittest.SkipTest('Bash 4.4+ required for gate shell fixtures')


# Resolve before fixtures narrow PATH to private fake tools or system-only directories.
BASH = select_bash()


def shell_function(name):
    start = SOURCE.index(name + "() {")
    return SOURCE[start:SOURCE.index("\n}", start) + 2]


def clock_fixture(value=None):
    """Explicit synthetic evidence; never read the host for shell fixture receipts."""
    value = dict(value or {'status': 'available', 'boottime_seconds': 100., 'monotonic_seconds': 90.})
    value.setdefault('system', 'Linux')
    value['source'] = 'synthetic-fixture'
    row = {'status': 'available', 'boot_id_before': '12345678-1234-1234-1234-123456789abc',
           'boot_id_after': '12345678-1234-1234-1234-123456789abc',
           'monotonic_before_ns': 0, 'monotonic_after_ns': 0,
           'values': {'success': value.pop('success', 0), 'fail': value.pop('fail', 0)}}
    value.setdefault('counter_samples', [row, row])
    if 'boottime_seconds' in value:
        mono = round(value['monotonic_seconds'] * 1e9)
        radius = round(value.get('uncertainty_seconds', 0.) * 1e9)
        value.update(boottime_ns=round(value['boottime_seconds'] * 1e9),
                     monotonic_before_ns=mono-radius, monotonic_after_ns=mono+radius)
    return value


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="check-evidence-")
        self.root = Path(self.temporary.name)
        self.env = {"HOME": str(self.root), "PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin",
                    "PYTHONDONTWRITEBYTECODE": "1", "VQRO_PYTHON": sys.executable,
                    "PYTHON_BIN": str(Path(sys.executable).parent),
                    "CHECK_SYSTEM": "Linux"}  # Explicit fixture classification; never inferred by helpers.
        self.env["VQRO_GATE_SLOT_DIR"] = str(self.root / "slots")
        self.env["VQRO_GATE_SLOT_HELD"] = "slot-1.lock"
        self.env["VQRO_GATE_EXCLUSIVE"] = "0"  # Never inherit real caller admission facts.
        (self.root / "slots").mkdir()
        (self.root / "slots/slot-1.lock").touch()
        self.latest = self.root / "check-receipt.json"
        self.steps = self.root / "steps.tsv"

    def tearDown(self):
        self.temporary.cleanup()

    def receipt(self, statuses, stamp="20261120-000000-1", latest=None, provenance=(), mode="quick"):
        self.steps.write_text("".join(f"step-{i}\t{status}\t0\t{self.root}/step-{i}.log\n"
                                      for i, status in enumerate(statuses)))
        return subprocess.run([sys.executable, "-", str(self.steps), str(latest or self.latest),
                               mode, "fixture", str(self.root), "", "private fixture", stamp, *map(str, provenance)],
                              input=RECEIPT_PROGRAM, text=True, capture_output=True, env=self.env, umask=0o077)

    def gate(self, commands, mode="full", jobs=2, cleanup="", clocks=None, system="Linux"):
        """Actual scheduler -> atomic step results -> ordered table -> actual receipt/exit status.

        Only the supplied private commands run; never source the real gate's backend/cgroup setup.
        """
        clock_setup = clock_finish = ''
        if clocks is None:
            clocks = {}
        if clocks is not None:
            injected = self.root/'clock-input.json'
            clocks = {key: clock_fixture(value) for key, value in clocks.items()}
            injected.write_text(json.dumps(clocks))
            reader = self.root/'clock-input.py'
            reader.write_text('import json,sys\nfrom pathlib import Path\n'
                              'samples=json.loads(Path(sys.argv[1]).read_text())\n'
                              'print(json.dumps(samples.get(sys.argv[2]+":"+sys.argv[3], '
                              + repr(clock_fixture()) + ')))\n')
            clock_setup = ('suspend_sample() { python3 ' + shlex.quote(str(reader)) + ' ' +
                           shlex.quote(str(injected)) + ' "$1" "$2"; }\n'
                           'suspend_sample gate start > "$LOGS/gate-clock-start.json"')
            clock_finish = ('suspend_sample gate end > "$LOGS/gate-clock-end.json"\npython3 ' +
                            shlex.quote(str(ROOT/'scripts/suspend_clock.py')) +
                            ' compare "$LOGS/gate-clock-start.json" "$LOGS/gate-clock-end.json" "$LOGS/gate-clock.json" > /dev/null || :')
        body = '\n'.join(['set -u', f'CHECK_SYSTEM={shlex.quote(system)}', 'SKIP_EXIT=77', f'MODE={shlex.quote(mode)}',
                          f'CHECK_JOBS={jobs}', f'REPO={shlex.quote(str(ROOT))}',
                          'LOGS=$1', 'STEPS=$LOGS/steps.tsv', ': > "$STEPS"',
                          RUNNER, clock_setup, shell_function('no_warnings'), commands, 'run_steps', cleanup, clock_finish,
                          'python3 - "$STEPS" "$LOGS/check-receipt.json" "$MODE" fixture "$LOGS" "${LEFT:-}" "${SCOPE:-fixture}" stamp <<\'RECEIPT\'',
                          RECEIPT_PROGRAM, 'RECEIPT'])
        logs = Path(tempfile.mkdtemp(dir=self.root))
        result = subprocess.run([BASH, '-c', body, 'gate-fixture', str(logs)],
                                capture_output=True, text=True, env=self.env, timeout=15)
        latest = logs/'check-receipt.json'
        receipt = json.loads(latest.read_text()) if latest.exists() else None
        return result, receipt, logs

    def leftover_evidence(self, *pids):
        # Execute only the actual pre-kill capture block; no gate, cgroup setup
        # or signals. Keep this bound to the production block, not a mirror.
        start = SOURCE.index('  LEFT_LOG="$LOGS/leftovers.log"')
        end = SOURCE.index('\n  if [ -n "$CGROUP" ]', start)
        body = 'LOGS=$1; LEFT=$2\n' + SOURCE[start:end]
        result = subprocess.run([BASH, '-c', body, 'leftover-evidence', str(self.root), ' '.join(map(str, pids))],
                                capture_output=True, text=True, env=self.env, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return [json.loads(line) for line in (self.root / 'leftovers.log').read_text().splitlines()]

    @unittest.skipUnless(sys.platform == 'linux', 'real process evidence requires Linux /proc')
    def test_leftover_log_preserves_full_argv_parent_cwd_state_and_birth(self):
        directory = self.root / ('private-cwd-' + 'x' * 120)
        directory.mkdir()
        marker = 'private-socket-' + 'y' * 1024
        command = [sys.executable, '-c', 'import time; print("ready", flush=True); time.sleep(30)', marker, '']
        process = subprocess.Popen(command, cwd=directory, env=self.env, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True)
        try:
            self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'private child did not start')
            self.assertEqual(process.stdout.readline(), 'ready\n')
            rows = self.leftover_evidence(process.pid, 999999999999)
            self.assertEqual(len(rows), 2, 'each selected PID needs its own evidence row')
            self.assertEqual(rows[1]['pid'], 999999999999)
            self.assertIn('stat', rows[1]['errors'])
            row = rows[0]
            self.assertEqual(row['pid'], process.pid)
            self.assertEqual(row['ppid'], os.getpid())
            self.assertEqual(row['argv'], command, 'argv must not be cut at 100 or 120 bytes')
            self.assertEqual(row['cwd'], str(directory.resolve()))
            self.assertEqual(len(row['state']), 1)
            self.assertGreater(row['start_ticks'], 0)
            self.assertGreater(row['started_unix_ms'], 0)
            self.assertGreaterEqual(row['observed_unix_ms'], row['started_unix_ms'])
            self.assertEqual(row['errors'], {})
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            process.stdout.close()

    @unittest.skipUnless(sys.platform == 'linux', 'process evidence requires Linux /proc')
    def test_leftover_exit_during_capture_is_explicit_not_an_empty_line(self):
        row = self.leftover_evidence(999999999999)[0]
        self.assertEqual(row['pid'], 999999999999)
        for field in ('argv', 'ppid', 'cwd', 'state', 'start_ticks', 'started_unix_ms'):
            self.assertIsNone(row[field])
        self.assertIn('stat', row['errors'])
        self.assertIn('argv', row['errors'])
        self.assertIn('cwd', row['errors'])

    @unittest.skipUnless(sys.platform == 'linux', 'bounded /proc collection requires Linux')
    def test_collector_failure_and_timeout_still_kill_the_selected_private_child(self):
        start = SOURCE.index('  LEFT_LOG="$LOGS/leftovers.log"')
        end = SOURCE.index('\nelif [ -z "$CGROUP" ]', start)
        block = SOURCE[start:end]  # Includes the real scoped kill branch, no census/gate.
        tools = self.root / 'collector-tools'
        tools.mkdir()
        for mode in ('failure', 'timeout', 'log-failure'):
            with self.subTest(mode=mode):
                fake = tools / 'python3'
                fake.write_text('#!' + sys.executable + '\n' + (
                    'raise SystemExit(23)\n' if mode == 'failure' else 'import time; time.sleep(3)\n'))
                fake.chmod(0o700)
                env = dict(self.env, PATH=str(tools) + ':' + self.env['PATH'])
                log = self.root / 'leftovers.log'
                if mode == 'log-failure':
                    log.unlink(missing_ok=True)
                    log.mkdir()  # Deterministic EISDIR, including when the test runs as root.
                child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                         env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    body = ('set -eu\nLOGS=$1; LEFT=$2; CGROUP=private-fixture\n' + block
                            + '\necho kill-branch-completed\nprintf "%s\\nlog:%s\\n" "$LEFT_DETAIL" "$LEFT_LOG"\n')
                    result = subprocess.run([BASH, '-c', body, 'collector-fault', str(self.root), str(child.pid)],
                                            capture_output=True, text=True, env=env, timeout=8)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('kill-branch-completed', result.stdout)
                    self.assertEqual(child.wait(timeout=3), -9, 'existing scoped kill must actually run')
                    if mode == 'failure':
                        evidence = json.loads(log.read_text())
                        self.assertFalse(evidence['complete'])
                        self.assertEqual(evidence['error'], 'collector_failure')
                    else:
                        # The parent cannot safely reopen a blocked/unwritable
                        # path. Its existing summary reports status after kill.
                        self.assertIn('evidence incomplete', result.stdout)
                        self.assertIn('log:-', result.stdout)
                        self.assertIn('elapsed_time_cap' if mode == 'timeout' else 'collector_failure', result.stdout)
                finally:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=3)
                    if log.is_dir():
                        log.rmdir()

    @unittest.skipUnless(sys.platform == 'linux', 'bounded /proc collection requires Linux')
    def test_large_argv_is_explicitly_truncated_and_total_output_is_capped(self):
        command = [sys.executable, '-c', 'import time; print("ready", flush=True); time.sleep(30)', 'x' * 70000]
        child = subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            self.assertTrue(select.select([child.stdout], [], [], 5)[0])
            self.assertEqual(child.stdout.readline(), 'ready\n')
            rows = self.leftover_evidence(*([child.pid] * 8))
            first = rows[0]
            self.assertFalse(first['complete'])
            self.assertEqual(first['truncated']['argv'], 'truncated at 65536 bytes')
            self.assertEqual(rows[-1]['error'], 'total_output_cap')
            self.assertFalse(rows[-1]['complete'])
            self.assertLessEqual((self.root / 'leftovers.log').stat().st_size, 256 * 1024)
        finally:
            child.terminate()
            child.wait(timeout=3)
            child.stdout.close()

    @unittest.skipUnless(sys.platform == 'linux', 'bounded readlink control requires Linux')
    def test_long_cwd_is_explicitly_truncated_at_the_read_cap(self):
        program = ('import os,time\nfor i in range(8):\n'
                   ' name="x"*200; os.mkdir(name); os.chdir(name)\n'
                   'print("ready",flush=True); time.sleep(30)\n')
        child = subprocess.Popen([sys.executable, '-c', program], cwd=self.root, env=self.env,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            self.assertTrue(select.select([child.stdout], [], [], 5)[0])
            self.assertEqual(child.stdout.readline(), 'ready\n')
            row = self.leftover_evidence(child.pid)[0]
            self.assertFalse(row['complete'])
            self.assertEqual(row['truncated']['cwd'], 'truncated at 1024 bytes')
            self.assertLessEqual(len(os.fsencode(row['cwd'])), 1024)
        finally:
            child.terminate()
            child.wait(timeout=3)
            child.stdout.close()

    def test_suspend_no_gap_preserves_pass_and_original_status(self):
        result, receipt, logs = self.gate('step build-zero-warnings true\nstep probe true', mode='quick', clocks={})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(receipt['result'], 'pass')
        self.assertFalse(receipt['suspend']['event_recorded'])
        self.assertEqual(receipt['steps'][1]['command_exit_code'], 0)
        self.assertEqual(receipt['steps'][1]['suspend']['gap_seconds'], 0)

    def test_suspend_inside_only_one_step_invalidates_gate_without_product_failure(self):
        end = {'status': 'available', 'boottime_seconds': 112., 'monotonic_seconds': 90., 'success': 1}
        for mode in ('quick', 'full', 'timing'):
            with self.subTest(mode=mode):
                result, receipt, logs = self.gate('step build-zero-warnings true\nstep probe bash -c "exit 7"\nstep after true',
                    mode=mode, jobs=1, clocks={'probe:end': end, 'gate:end': end})
                self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
                self.assertEqual(receipt['result'], 'invalid')
                self.assertEqual(receipt['invalid'], ['probe'])
                self.assertEqual(receipt['failed'], [])
                self.assertEqual([row['result'] for row in receipt['steps']], ['PASS', 'INVALID', 'PASS'])
                probe = receipt['steps'][1]
                self.assertEqual(probe['command_exit_code'], 7)
                self.assertEqual(probe['graded_exit_code'], 7)
                self.assertEqual(probe['suspend']['gap_seconds'], 12.)
                self.assertIn('kernel suspend request recorded (success)', result.stdout)
                self.assertIn('12.000000', result.stdout)
                self.assertIn('probe\tINVALID\t', (logs/'steps.tsv').read_text())

    def test_suspend_between_steps_invalidates_gate_but_not_steps(self):
        result, receipt, _ = self.gate('step build-zero-warnings true\nstep probe true', mode='quick', clocks={
            'gate:end': {'status': 'available', 'boottime_seconds': 106., 'monotonic_seconds': 90., 'success': 1}})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertEqual(receipt['result'], 'invalid')
        self.assertEqual(receipt['invalid'], [])
        self.assertEqual(receipt['suspend']['gap_seconds'], 6.)
        self.assertTrue(all(row['result'] == 'PASS' for row in receipt['steps']))

    def test_suspend_during_leftover_census_invalidates_its_row(self):
        end = {'status': 'available', 'boottime_seconds': 112., 'monotonic_seconds': 90., 'success': 1}
        classification = SOURCE[SOURCE.index('LEFT=${LEFT% }'):SOURCE.index('\nrm -rf "$RUN"')]
        cleanup = ('suspend_sample no-leftover-processes start > "$LOGS/no-leftover-processes-clock-start.json"\n'
                   'LEFT=\nCGROUP=fixture\n' + classification)
        result, receipt, logs = self.gate('step build-zero-warnings true', mode='quick', cleanup=cleanup,
            clocks={'no-leftover-processes:end': end, 'gate:end': end})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertEqual(receipt['invalid'], ['no-leftover-processes'])
        self.assertEqual(receipt['failed'], [])
        self.assertIsNone(receipt['steps'][-1]['command_exit_code'], 'census has no subprocess exit')
        self.assertEqual(receipt['steps'][-1]['suspend']['gap_seconds'], 12.)
        self.assertIn('no-leftover-processes\tINVALID\t', (logs/'steps.tsv').read_text())

    def test_suspend_during_build_does_not_invent_downstream_product_failures(self):
        end = {'status': 'available', 'boottime_seconds': 112., 'monotonic_seconds': 90., 'success': 1}
        for code, after in ((0, 'PASS'), (7, 'skip')):
            result, receipt, _ = self.gate(f'step build-zero-warnings bash -c "exit {code}"\nstep after true',
                mode='quick', clocks={'build-zero-warnings:end': end, 'gate:end': end})
            self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
            self.assertEqual(receipt['invalid'], ['build-zero-warnings'])
            self.assertEqual(receipt['failed'], [])
            self.assertEqual(receipt['steps'][1]['result'], after)
            self.assertEqual(receipt['steps'][0]['command_exit_code'], code)

    def test_suspend_gate_end_is_sampled_by_receipt_after_workload(self):
        checkout = self.root/'checkout'
        (checkout/'scripts').mkdir(parents=True)
        helper = checkout/'scripts/suspend_clock.py'
        helper.write_text('import runpy\nclock=runpy.run_path(' + repr(str(ROOT/'scripts/suspend_clock.py')) + ')\n'
                          'compare=clock["compare"]\n'
                          'def sample(system): return ' + repr(clock_fixture({'status': 'available', 'boottime_seconds': 107., 'monotonic_seconds': 90., 'success': 1})) + '\n')
        (self.root/'gate-clock-start.json').write_text(json.dumps(
            clock_fixture()))
        result = self.receipt(['PASS'], provenance=(checkout, self.root/'target', 'fixture', 'suspend-required', 'Linux'))
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        receipt = json.loads(self.latest.read_text())
        self.assertEqual(receipt['result'], 'invalid')
        self.assertEqual(receipt['suspend']['gap_seconds'], 7.)
        self.assertEqual(receipt['suspend']['sources'], ['synthetic-fixture', 'synthetic-fixture'])
        self.assertTrue((self.root/'gate-clock-end.json').exists())

    def test_suspend_clock_failure_is_invalid_not_a_product_failure(self):
        error = {'status': 'error', 'reason': 'injected clock read failure'}
        result, receipt, _ = self.gate('step build-zero-warnings true\nstep probe true', mode='quick',
                                      clocks={'probe:end': error, 'gate:end': error})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertEqual(receipt['result'], 'invalid')
        self.assertEqual(receipt['failed'], [])
        self.assertEqual(receipt['suspend']['status'], 'error')
        self.assertNotIn('host suspended', result.stdout)

    def test_uncertain_suspend_check_is_visible_invalid_not_host_suspended(self):
        uncertain = {'status': 'uncertain', 'boottime_seconds': 100., 'monotonic_seconds': 90.,
                     'uncertainty_seconds': 2., 'reason': 'suspend check uncertain'}
        result, receipt, logs = self.gate('step build-zero-warnings true\nstep probe true', mode='quick',
                                          clocks={'probe:end': uncertain, 'gate:end': uncertain})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertEqual(receipt['invalid_reason'], 'suspend check uncertain')
        self.assertEqual(receipt['failed'], [])
        self.assertEqual(receipt['steps'][1]['reason'], 'suspend check uncertain')
        self.assertFalse(receipt['steps'][1]['suspend']['event_recorded'])
        self.assertAlmostEqual(receipt['steps'][1]['suspend']['uncertainty_seconds'], 2.)
        self.assertIn('suspend check uncertain', result.stdout)
        self.assertIn('uncertainty=2.000000 s', result.stdout)
        self.assertNotIn('host suspended', result.stdout)
        self.assertIn('probe\tINVALID\t', (logs/'steps.tsv').read_text())

    def test_suspend_non_linux_is_explicitly_unavailable(self):
        unavailable = {'system': 'Darwin', 'status': 'unavailable', 'reason': 'Linux suspend observation unavailable'}
        clocks = {name + ':' + phase: unavailable for name in ('gate', 'build-zero-warnings', 'probe')
                  for phase in ('start', 'end')}
        result, receipt, _ = self.gate('step build-zero-warnings true\nstep probe true', mode='quick',
                                      clocks=clocks, system='Darwin')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(receipt['result'], 'pass')
        self.assertEqual(receipt['suspend']['status'], 'unavailable')
        self.assertIsNone(receipt['suspend']['gap_seconds'])
        self.assertEqual(receipt['steps'][1]['suspend']['status'], 'unavailable')

    def test_counter_only_success_and_failure_labels_survive_missing_clocks(self):
        for field, label in (('success', 'success'), ('fail', 'failure')):
            with self.subTest(field=field):
                end = {'status': 'unavailable', field: 1, 'reason': 'synthetic missing clock'}
                result, receipt, logs = self.gate('step build-zero-warnings true\nstep probe bash -c "exit 7"',
                    mode='quick', clocks={'probe:end': end, 'gate:end': end})
                self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
                reason = 'kernel suspend request recorded (' + label + ')'
                self.assertEqual(receipt['invalid_reason'], reason)
                self.assertEqual(receipt['steps'][1]['reason'], reason)
                self.assertEqual(receipt['steps'][1]['command_exit_code'], 7)
                self.assertEqual(receipt['steps'][1]['graded_exit_code'], 7)
                self.assertIsNone(receipt['steps'][1]['suspend_gap_seconds'])
                self.assertIn(reason, result.stdout)
                self.assertIn(reason, (logs/'probe.log').read_text())
                self.assertNotIn('host suspended', result.stdout)
                self.assertNotIn('hardware sleep', result.stdout)

    def test_delayed_failed_phase_publication_keeps_boundary_reason(self):
        start = clock_fixture()
        end = clock_fixture()
        for row in start['counter_samples']:
            row['values']['failed_freeze'] = 0
        for row in end['counter_samples']:
            row['values']['failed_freeze'] = 1
        result, receipt, logs = self.gate('step build-zero-warnings true\nstep probe true', mode='quick',
            clocks={'probe:start': start, 'probe:end': end, 'gate:start': start, 'gate:end': end})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertIn('failed phase; completion boundary ambiguous', receipt['invalid_reason'])
        self.assertIn('failed phase; completion boundary ambiguous', (logs/'probe.log').read_text())
        self.assertEqual(receipt['suspend']['counters']['deltas'], {'success': 0, 'fail': 0})

    def test_counter_zero_gap_between_steps_and_build_artifact_reuse(self):
        end = {'status': 'available', 'boottime_seconds': 100., 'monotonic_seconds': 90., 'success': 1}
        result, receipt, _ = self.gate('step build-zero-warnings true\nstep after true', mode='quick',
                                      clocks={'gate:end': end})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertEqual(receipt['invalid'], [])
        self.assertTrue(all(row['result'] == 'PASS' for row in receipt['steps']))
        for code, after in ((0, 'PASS'), (7, 'skip')):
            result, receipt, _ = self.gate(f'step build-zero-warnings bash -c "exit {code}"\nstep after true',
                mode='quick', clocks={'build-zero-warnings:end': end, 'gate:end': end})
            self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
            self.assertEqual(receipt['steps'][0]['result'], 'INVALID')
            self.assertEqual(receipt['steps'][0]['command_exit_code'], code)
            self.assertEqual(receipt['steps'][1]['result'], after)

    def test_failed_counter_during_leftover_census_has_failure_label(self):
        classification = SOURCE[SOURCE.index('LEFT=${LEFT% }'):SOURCE.index('\nrm -rf "$RUN"')]
        cleanup = ('suspend_sample no-leftover-processes start > "$LOGS/no-leftover-processes-clock-start.json"\n'
                   'LEFT=\nCGROUP=fixture\n' + classification)
        end = {'status': 'unavailable', 'fail': 1}
        result, receipt, _ = self.gate('step build-zero-warnings true', mode='quick', cleanup=cleanup,
                                      clocks={'no-leftover-processes:end': end, 'gate:end': end})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertIn('no-leftover-processes', receipt['invalid'])
        self.assertIn('kernel suspend request recorded (failure)', result.stdout)
        self.assertNotIn('host suspended', result.stdout)
        self.assertIsNone(receipt['steps'][-1]['command_exit_code'])

    def test_precise_subsecond_gap_without_counter_is_not_labeled_suspend(self):
        end = {'status': 'available', 'boottime_seconds': 100.918, 'monotonic_seconds': 90.}
        result, receipt, logs = self.gate('step build-zero-warnings true\nstep probe true', mode='quick',
                                          clocks={'probe:end': end, 'gate:end': end})
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertEqual(receipt['invalid_reason'], 'suspend check uncertain')
        self.assertFalse(receipt['suspend']['event_recorded'])
        self.assertIn('suspend check uncertain', (logs/'probe.log').read_text())
        self.assertNotIn('host suspended', result.stdout)

    def scale_fixture(self, case, supplied='current', extra=0, mode='timing', cargo_success=False):
        root = self.root/case
        target, logs = root/'target with spaces', root/'logs'
        deps = target/'release/deps'
        deps.mkdir(parents=True)
        logs.mkdir()
        current, ran = deps/'scale-current', root/'ran'
        current.write_text('#!/bin/sh\nprintf current > ' + shlex.quote(str(ran)) +
                           '\nprintf \'{"failure_class":"pass"}\\n\' > "$VQRO_SCALE_RECEIPT"\n')
        current.chmod(0o700)
        for index in range(extra):
            stale = deps/f'scale-stale-{index}'
            stale.write_text('#!/bin/sh\nexit 49\n')
            stale.chmod(0o700)
        nonexec = deps/'scale-nonexec'
        nonexec.write_text('not executable')
        outside = root/'outside'
        outside.write_text('#!/bin/sh\nexit 48\n')
        outside.chmod(0o700)
        bin_dir = root/'bin'
        bin_dir.mkdir()
        cargo = bin_dir/'cargo'
        if cargo_success:
            messages = [dict(reason='compiler-artifact', manifest_path=str(ROOT/'Cargo.toml'),
                package_id='fixture-vqro', target=dict(name='scale', kind=['test'], src_path=str(ROOT/'tests/scale.rs')),
                profile=dict(test=True), executable=str(current), fresh=False), dict(reason='build-finished', success=True)]
            cargo.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" > ' + shlex.quote(str(root/'cargo-invoked')) +
                '\nprintf \'%s\\n\' ' + shlex.quote('\n'.join(map(json.dumps, messages))) + '\n')
        else:
            cargo.write_text('#!/bin/sh\nprintf forbidden > ' + shlex.quote(str(root/'cargo-invoked')) + '\nexit 81\n')
        cargo.chmod(0o700)
        path = {'current': current, 'nonexec': nonexec, 'outside': outside, 'missing': deps/'scale-absent'}.get(supplied)
        env = dict(self.env)
        if path is not None: env['VQRO_SCALE_TEST_EXE'] = str(path)
        body = '\n'.join(['set -u', f'MODE={mode}', f'REPO={shlex.quote(str(ROOT))}',
            f'TARGET={shlex.quote(str(target))}', f'LOGS={shlex.quote(str(logs))}', f'RUN={shlex.quote(str(root))}',
            f'CARGO=(env -i HOME="$HOME" PATH={shlex.quote(str(bin_dir))}:/usr/bin:/bin CARGO_TARGET_DIR="$TARGET")',
            shell_function('timing_python'), shell_function('scale_harness'), 'scale_harness'])
        result = subprocess.run([BASH, '-c', body], env=env, capture_output=True, text=True, timeout=10)
        return result, logs, target, current, ran

    def test_non_linux_clean_path_keeps_selected_bash_without_tmux(self):
        tools = self.root/'selected-bash'
        tools.mkdir()
        (tools/'bash').symlink_to(BASH)
        for name in ('env', 'dirname'):
            (tools/name).symlink_to('/usr/bin/' + name)
        arrays = SOURCE[SOURCE.index('CARGO=(env'):SOURCE.index('STEPS=$LOGS/steps.tsv')]
        body = '\n'.join(['set -u', 'CHECK_SYSTEM=Darwin', 'TARGET=$HOME/target',
                          'command -v tmux && exit 49', arrays,
                          '"${CLEAN[@]}" bash -c \'printf "%s\\n" "$BASH"\''])
        # A private directory holding only python3 keeps this about Bash selection; a bash beside the chosen Python
        # is covered by the shadow test below.
        python_dir = self.root/'selected-python'
        python_dir.mkdir()
        (python_dir/'python3').symlink_to(sys.executable)
        env = dict(self.env, PATH=str(tools),  # No tmux or system directories at discovery.
                   VQRO_PYTHON=str(python_dir/'python3'), PYTHON_BIN=str(python_dir))
        result = subprocess.run([str(tools/'bash'), '-c', body], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), str(tools/'bash'))

    def test_non_linux_clean_path_selected_bash_wins_over_one_beside_python(self):
        tools = self.root/'selected-bash'
        tools.mkdir()
        (tools/'bash').symlink_to(BASH)
        for name in ('env', 'dirname'):
            (tools/name).symlink_to('/usr/bin/' + name)
        # The chosen Python's directory also holds an older bash (e.g. /usr/local/bin): it must not shadow the selection.
        python_dir = self.root/'python-with-old-bash'
        python_dir.mkdir()
        (python_dir/'python3').symlink_to(sys.executable)
        shadow = python_dir/'bash'
        shadow.write_text('#!/bin/sh\necho shadowed\n')
        shadow.chmod(0o700)
        private = self.root/'python-bin'
        private.mkdir()
        (private/'python3').symlink_to(sys.executable)
        arrays = SOURCE[SOURCE.index('CARGO=(env'):SOURCE.index('STEPS=$LOGS/steps.tsv')]
        for system, expected in (('Darwin', str(tools/'bash')), ('Linux', 'shadowed')):
            body = '\n'.join(['set -u', f'CHECK_SYSTEM={system}', 'TARGET=$HOME/target', arrays,
                              '"${CLEAN[@]}" bash -c \'printf "%s\\n" "$BASH"\''])
            env = dict(self.env, PATH=str(tools), VQRO_PYTHON=str(python_dir/'python3'), PYTHON_BIN=str(private))
            result = subprocess.run([str(tools/'bash'), '-c', body], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, system + ': ' + result.stdout + result.stderr)
            # Linux keeps its pinned order (Python directories, then /usr/bin:/bin); only other systems put Bash first.
            self.assertEqual(result.stdout.strip(), expected, system)

    def test_zig_reaches_clean_build_arrays_and_windows_cross_check(self):
        fake = self.root/'bin'
        fake.mkdir()
        for name, body in [('rustup', 'echo x86_64-pc-windows-gnu'),
                           ('cargo', 'printf "%s\\n%s\\n%s\\n" "$ZIG" "$CARGO_TARGET_DIR" "$*" >> "$HOME/invocations"')]:
            path = fake/name
            path.write_text('#!/bin/sh\n' + body + '\n')
            path.chmod(0o700)
        env = dict(self.env, PATH=str(fake) + ':' + self.env['PATH'], ZIG='/fixture/compiler with spaces/zig')
        arrays = SOURCE[SOURCE.index('CARGO=(env'):SOURCE.index('STEPS=$LOGS/steps.tsv')]
        body = '\n'.join(['set -u', 'CHECK_SYSTEM=Linux', 'SKIP_EXIT=77', 'TARGET=$HOME/target', arrays,
                          '"${CARGO[@]}" cargo build', '"${CLEAN[@]}" /bin/sh -c \'test "$ZIG" = "/fixture/compiler with spaces/zig"\'',
                          shell_function('windows_check'), 'windows_check'])
        result = subprocess.run([BASH, '-c', body], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = (self.root/'invocations').read_text().splitlines()
        self.assertEqual(lines, ['/fixture/compiler with spaces/zig', str(self.root/'target'), 'build'] +
                         ['/fixture/compiler with spaces/zig', str(self.root/'target/windows'),
                          'check --target x86_64-pc-windows-gnu --all-targets'] * 2)

    def test_claude_launcher_platform_selection_preserves_linux_coverage(self):
        for name in ('e2e-claude-launcher', 'e2e-claude-restart'):
            for system, expected in [('Darwin', 'skip'), ('Linux', 'PASS')]:
                result, receipt, logs = self.gate('CHECK_SYSTEM=' + system + '\nstep build-zero-warnings true\nstep ' + name + ' bash -c \'echo linux-command-executed\'')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(next(row['result'] for row in receipt['steps'] if row['name'] == name), expected)
                output = (logs/(name+'.log')).read_text()
                self.assertEqual('linux-command-executed' in output, system == 'Linux')

    def test_claude_launcher_non_linux_entrypoint_refuses_before_imports_or_effects(self):
        program = '''import sys,runpy
from unittest import mock
sys.platform='darwin'
sys.argv=['claude_launcher_e2e.py','--run']
sys.path.insert(0, TESTS)
with mock.patch('pathlib.Path.mkdir',side_effect=AssertionError('platform guard must precede local effects')), mock.patch('os.readlink',side_effect=AssertionError('platform guard must precede namespace probes')), mock.patch('subprocess.run',side_effect=AssertionError('platform guard must precede subprocesses')):
    runpy.run_path(ENTRY,run_name='__main__')
'''.replace('TESTS', repr(str(ROOT/'tests'))).replace('ENTRY', repr(str(ROOT/'tests/claude_launcher_e2e.py')))
        result = subprocess.run([sys.executable, '-c', program], env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 77, result.stdout + result.stderr)
        self.assertIn('SKIP claude_launcher_e2e', result.stdout)

    def test_platform_skips_are_receipted_and_linux_commands_unchanged(self):
        commands = '''
step build-zero-warnings true
step opt-in:tmux bash -c 'exit 42'
step e2e-agent-stop bash -c 'exit 43'
step scale-harness bash -c 'exit 44'
step portable true
'''
        result, receipt, logs = self.gate('CHECK_SYSTEM=Darwin\n' + commands, mode='quick')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(receipt['skipped'], ['opt-in:tmux', 'e2e-agent-stop', 'scale-harness'])
        self.assertIn('Linux', (logs/'opt-in:tmux.log').read_text())
        result, receipt, _ = self.gate('CHECK_SYSTEM=Linux\n' + commands, mode='quick')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(receipt['skipped'], [])
        self.assertIn('opt-in:tmux', receipt['failed'])

    def test_bash_resolver_rejects_43_and_selects_44_before_path_narrowing(self):
        old, modern = self.root/'old', self.root/'modern'
        old.mkdir(); modern.mkdir()
        (old/'bash').write_text('#!/bin/sh\nexit 1\n')  # Simulated 4.3 fails the 4.4 predicate.
        (modern/'bash').write_text('#!/bin/sh\nexit 0\n')
        (old/'bash').chmod(0o700); (modern/'bash').chmod(0o700)
        with self.assertRaises(unittest.SkipTest):
            select_bash(path=str(old), initial=str(old/'bash'))
        self.assertEqual(select_bash(path=str(old) + ':' + str(modern), initial=str(old/'bash')),
                         str((modern/'bash').resolve()))
        self.assertTrue(Path(BASH).is_absolute())
        result, _, _ = self.gate('step build-zero-warnings true')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_or_empty_uname_refused_before_work(self):
        fake = self.root/'uname-bin'
        fake.mkdir()
        uname = fake/'uname'
        for body in ('exit 1', 'exit 0'):
            uname.write_text('#!/bin/sh\n' + body + '\n')
            uname.chmod(0o700)
            env = dict(self.env, PATH=str(fake) + ':' + self.env['PATH'], CARGO_TARGET_DIR=str(self.root/'target'))
            result = subprocess.run([BASH, str(ROOT/'scripts/check.sh'), 'quick'],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn('cannot determine platform', result.stderr)
            self.assertFalse((self.root/'target').exists())

    def test_non_linux_timing_rejected_before_admission_or_steps(self):
        fake = self.root/'bin'
        fake.mkdir()
        uname = fake/'uname'
        uname.write_text('#!/bin/sh\necho Darwin\n')
        uname.chmod(0o700)
        env = dict(self.env, PATH=str(fake) + ':' + self.env['PATH'], CARGO_TARGET_DIR=str(self.root/'target'))
        result = subprocess.run([BASH, str(ROOT/'scripts/check.sh'), 'timing'],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('timing mode requires Linux (/proc, pidfds)', result.stderr)
        self.assertFalse((self.root/'target').exists())
        self.assertNotIn('vqro check (', result.stdout)

    def test_non_linux_snapshot_and_leftovers_do_not_probe_proc(self):
        body = 'set -u\nCHECK_SYSTEM=Darwin\npython3() { exit 49; }\n' + shell_function('snapshot') + '\nsnapshot'
        result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        classification = SOURCE[SOURCE.index('LEFT=${LEFT% }'):SOURCE.index('\nrm -rf "$RUN"')]
        result, receipt, _ = self.gate('CHECK_SYSTEM=Darwin\nstep build-zero-warnings true',
            cleanup='suspend_sample no-leftover-processes start > "$LOGS/no-leftover-processes-clock-start.json"\nLEFT=\nCGROUP=\n' + classification)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt['steps'][-1]['name'], 'no-leftover-processes')
        self.assertEqual(receipt['steps'][-1]['result'], 'skip')
        self.assertIn('/proc leftover scan requires Linux', result.stdout)

    def test_old_bash_bootstrap_reexecs_path_candidate_or_fails_clearly(self):
        bootstrap = SOURCE[:SOURCE.index('# Release gate.')]
        # Simulate the version values that Apple's Bash would expose. Candidate probes
        # remain untouched and must establish their own version before exec.
        bootstrap = bootstrap.replace('if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then', 'if true; then', 1)
        script = self.root/'bootstrap'
        script.write_text(bootstrap + '\nexit 99\n')
        old = self.root/'bash43'
        old.mkdir()
        (old/'bash').write_text('#!/bin/sh\nexit 1\n')  # 4.3 fails the 4.4 version predicate.
        (old/'bash').chmod(0o700)
        env = dict(self.env, PATH=str(old))
        result = subprocess.run(['/bin/bash', str(script)], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('Bash 4.4+', result.stderr)
        modern = self.root/'modern'
        modern.mkdir()
        candidate = modern/'bash'
        candidate.write_text('#!/bin/sh\nif [ "$1" = -c ]; then exit 0; fi\nprintf "%s\\n" "$@"\nexit 17\n')
        candidate.chmod(0o700)
        env['PATH'] = str(old) + ':' + str(modern)
        result = subprocess.run(['/bin/bash', str(script), 'quick', 'two words'], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 17)
        self.assertEqual(result.stdout.splitlines(), [str(script), 'quick', 'two words'])

    def test_scale_explicit_path_runs_current_amid_stale_binaries(self):
        result, logs, target, current, ran = self.scale_fixture('extras', extra=4)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(ran.read_text(), 'current')
        self.assertFalse((ran.parent/'cargo-invoked').exists(), 'timing mode must not invoke Cargo at all')
        selected = json.loads((logs/'scale-artifact.json').read_text())
        self.assertEqual(selected['path'], str(current.resolve()))
        self.assertEqual(selected['sha256'], hashlib.sha256(current.read_bytes()).hexdigest())
        self.assertEqual(selected['mtime_unix_ns'], current.stat().st_mtime_ns)

    def test_scale_explicit_path_missing_outside_or_non_executable_fails_without_execution(self):
        for supplied in (None, 'missing', 'outside', 'nonexec'):
            with self.subTest(supplied=supplied):
                result, logs, target, current, ran = self.scale_fixture(str(supplied), supplied=supplied)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('prebuild the release scale test and pass its path', result.stdout + result.stderr)
                self.assertFalse(ran.exists(), 'invalid/missing explicit path must never run any stale executable')
                self.assertFalse((ran.parent/'cargo-invoked').exists(), 'failure must not start a hidden build')

    def test_full_scale_explicit_prebuild_selects_and_runs_the_cargo_artifact(self):
        result, logs, target, current, ran = self.scale_fixture('full', supplied=None, extra=4,
                                                              mode='full', cargo_success=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(ran.read_text(), 'current')
        args = (ran.parent/'cargo-invoked').read_text()
        self.assertIn('--no-run --message-format=json', args)
        selection = json.loads((logs/'scale-artifact.json').read_text())
        self.assertEqual(Path(selection['path']).resolve(), current.resolve())
        self.assertEqual(selection['selection']['method'], 'cargo compiler-artifact')

    def test_failed_full_prebuild_never_runs_a_stale_binary(self):
        result, logs, target, current, ran = self.scale_fixture('failed-full', mode='full')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(ran.exists())
        self.assertFalse((logs/'scale-artifact.json').exists())

    def test_sampler_and_grader_receive_only_explicit_sanitized_environment(self):
        repo = self.root/'fake-repo'
        (repo/'scripts').mkdir(parents=True)
        (repo/'scripts/suspend_clock.py').write_text((ROOT/'scripts/suspend_clock.py').read_text())
        (repo/'scripts/timing_contention.py').write_text('''import json,os,pathlib,sys
path=pathlib.Path(sys.argv[sys.argv.index('--output')+1])
with pathlib.Path(str(path)+'.env').open('a') as output:
    output.write(json.dumps(dict(os.environ))+'\\n')
if '--grade' not in sys.argv:
    path.write_text(json.dumps(dict(status='available',contended=False)))
else:
    sys.exit(0 if sys.argv[sys.argv.index('--grade')+1]=='0' else 1)
''')
        forbidden = dict(HERDR_TEST_SENTINEL='not-a-real-session', PYTHONPATH='/not-an-import-root',
                         PYTHONSTARTUP='/not-a-startup-file', TEST_CREDENTIAL='not-a-real-secret')
        self.env.update(forbidden)
        self.env['VQRO_GATE_EXCLUSIVE'] = '0'
        result, receipt, logs = self.gate(f'REPO={shlex.quote(str(repo))}\n'
            'step build-zero-warnings true\nstep scale-harness /bin/true')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        observed = [json.loads(line) for line in (logs/'scale-harness-contention.json.env').read_text().splitlines()]
        self.assertEqual(len(observed), 2)
        for env in observed:
            self.assertFalse(set(env) & set(forbidden), env)
            self.assertEqual(env['HOME'], str(self.root))
            self.assertEqual(env['PATH'], f'{Path(sys.executable).parent}:{Path(sys.executable).parent}:/usr/bin:/bin')
            for key in ('VQRO_GATE_SLOT_DIR', 'VQRO_GATE_SLOT_HELD', 'VQRO_GATE_EXCLUSIVE'):
                self.assertEqual(env[key], self.env[key])

    def test_receipt_names_caller_attested_checkout_and_hashes_exact_artifacts(self):
        target = self.root/'build'
        release = target/'release'
        (release/'deps').mkdir(parents=True)
        binary, scale = release/'vqro', release/'deps/scale-fixture'
        binary.write_bytes(b'fake vqro artifact')
        scale.write_bytes(b'fake scale test artifact')
        scale.chmod(0o700)
        (release/'deps/scale-fixture.d').write_text('not an executable artifact')
        stale = release/'deps/scale-stale'
        stale.write_text('unselected stale executable')
        stale.chmod(0o700)
        (self.root/'scale-artifact.json').write_text(json.dumps(dict(kind='vqro.scale-test-artifact', path=str(scale))))
        result = self.receipt(['PASS'], provenance=(ROOT, target, 'a'*40))
        self.assertEqual(result.returncode, 0, result.stderr)
        attestation = json.loads(self.latest.read_text())['build_provenance']
        self.assertEqual(attestation['assurance'], 'caller-attested, not revision-bound')
        self.assertEqual(attestation['checkout'], str(ROOT.resolve()))
        self.assertEqual(attestation['checkout_commit'], 'a'*40)
        self.assertEqual(len(attestation['scale_test_artifacts']), 1)
        for row, path in [(attestation['release_vqro'], binary), (attestation['scale_test_artifacts'][0], scale)]:
            self.assertEqual(Path(row['path']).resolve(), path.resolve())
            self.assertEqual(row['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(row['mtime_unix_ns'], path.stat().st_mtime_ns)

    def registered_steps(self, mode):
        registration = SOURCE[SOURCE.index('BEFORE=$(snapshot'):SOURCE.index('\nrun_steps\nsleep 2')]
        cleanup = SOURCE[SOURCE.index('LEFT=${LEFT% }'):SOURCE.index('\nrm -rf "$RUN"')]
        steps = self.root / (mode + '-cleanup.tsv')
        steps.write_text('')
        body = '\n'.join(['set -u', f'MODE={mode}', 'RUN=fixture', 'TARGET=fixture', 'LOGS=fixture',
                          'CARGO=()', 'CLEAN=()', 'snapshot() { :; }',
                          'step() { printf "STEP:%s\\n" "$1"; }', registration,
                          'LEFT=; CGROUP=fixture', 'STEPS=' + shlex.quote(str(steps)),
                          'suspend_finish() { printf "0\\n"; }', cleanup])
        result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [line.removeprefix('STEP:') for line in result.stdout.splitlines() if line.startswith('STEP:')]
        self.assertEqual(len(names), len(set(names)), 'no duplicate gate registrations')
        return set(names) | {row.split('\t')[0] for row in steps.read_text().splitlines()}

    def test_exact_full_nightly_and_quick_sets_preserve_every_pre_d31_full_step(self):
        # Frozen from b1401364 registration, not derived from the new partition: deleting
        # a step from BOTH modes must fail. Also execute the actual final cleanup classification.
        before = set('''licenses vendor-libghostty manifest-deps build-zero-warnings cargo-test
            python-unittest windows-check opentui-model opt-in:tmux opt-in:tmux_timeout
            opt-in:tmux_provider opt-in:herdr_provider opt-in:provider_wire opt-in:provider_errors
            opt-in:undo_attribution opt-in:core_storm opt-in:fd_lifecycle opt-in:accept_limits
            opt-in:operational_crash history-budget libghostty-release-safe e2e-testing-unit
            e2e-testing-integration e2e-testing-perf e2e-testing-finish-gate e2e-upgrade e2e-providers
            e2e-rex e2e-coordination-review e2e-tui-providers e2e-tui-paste-dropdown e2e-tui-sidebar-tree
            e2e-tui-pick-search e2e-tui-keys e2e-tui-pane-basics e2e-same-setup e2e-workspace-tabs
            e2e-tui-workspaces e2e-herdr-drift e2e-scale-herdr e2e-text-client e2e-opentui
            e2e-close-confirm-tui e2e-close-confirm-opentui e2e-tui-smoke e2e-pi-provider
            e2e-pi-rust-default e2e-pi-account-auto e2e-pi-account-auto-unknown-queue e2e-agents-ui e2e-codex-launcher e2e-claude-launcher
            e2e-claude-restart e2e-agent-stop e2e-agent-origin e2e-claude-hook pi-bridge-memory
            e2e-sidebar-scale e2e-tui-scale-budgets e2e-item-streams scale-harness no-leftover-processes'''.split())
        static_added = {'undefined-names'}
        quick = set('''licenses vendor-libghostty manifest-deps build-zero-warnings cargo-test
            python-unittest windows-check opentui-model no-leftover-processes'''.split()) | static_added
        moved = set('''e2e-testing-unit e2e-testing-integration e2e-testing-perf e2e-testing-finish-gate
            scale-harness e2e-tui-scale-budgets e2e-scale-herdr history-budget
            opt-in:core_storm opt-in:fd_lifecycle e2e-close-confirm-opentui'''.split())
        full, nightly = self.registered_steps('full'), self.registered_steps('nightly')
        self.assertEqual(self.registered_steps('quick'), quick)
        self.assertEqual(full, (before - moved) | static_added)
        added = {'e2e-upgrade-opentui-matrix'}
        self.assertEqual(nightly, quick | moved | added)
        self.assertEqual(full | nightly, before | added | static_added)
        self.assertEqual(full & nightly, quick)

    def test_upgrade_full_matrix_is_nightly_only_with_private_build_environment_and_distinct_receipt(self):
        registration = SOURCE[SOURCE.index('BEFORE=$(snapshot'):SOURCE.index('\nrun_steps\nsleep 2')]
        for mode in ('quick', 'full', 'nightly', 'timing'):
            with self.subTest(mode=mode):
                body = '\n'.join(['set -u', f'MODE={mode}', 'RUN=fixture',
                    'TARGET="target with spaces"; LOGS="logs with spaces"',
                    'VQRO_UPGRADE_BASE="base pin"; VQRO_UPGRADE_OPENTUI_MODULES="modules with spaces"',
                    'VQRO_UPGRADE_SCRATCH="scratch with spaces"',
                    'CARGO=(env -i HOME=fixture PATH=/fixture "CARGO_TARGET_DIR=$TARGET")',
                    'CLEAN=()', 'snapshot() { :; }',
                    'step() { printf "%s\\t" "$@"; printf "\\n"; }', registration])
                result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                rows = [line.rstrip('\t').split('\t') for line in result.stdout.splitlines()
                        if line.startswith('e2e-upgrade\t') or line.startswith('e2e-upgrade-opentui-matrix\t')]
                if mode in ('quick', 'timing'):
                    self.assertEqual(rows, [])
                    continue
                name = 'e2e-upgrade-opentui-matrix' if mode == 'nightly' else 'e2e-upgrade'
                receipt = 'upgrade-opentui-matrix-receipt.json' if mode == 'nightly' else 'upgrade-receipt.json'
                expected = [name, 'env', '-i', 'HOME=fixture', 'PATH=/fixture',
                    'CARGO_TARGET_DIR=target with spaces', 'VQRO_UPGRADE_BASE=base pin',
                    'VQRO_UPGRADE_OPENTUI_MODULES=modules with spaces',
                    'VQRO_UPGRADE_SCRATCH=scratch with spaces', 'python3', 'tests/e2e_upgrade.py',
                    '--target', 'target with spaces', '--receipt', 'logs with spaces/' + receipt]
                if mode == 'nightly':
                    expected.extend(['--opentui-matrix', 'full'])
                self.assertEqual(rows, [expected])

    def test_upgrade_full_matrix_uses_existing_linux_skip_classification(self):
        body = 'CHECK_SYSTEM=Darwin\n' + shell_function('platform_skip_reason') + '\n' + \
               'platform_skip_reason e2e-upgrade-opentui-matrix'
        result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'harness requires Linux /proc and/or pinned /usr/bin/tmux')

    def test_nightly_cli_is_accepted_without_changing_invalid_mode_rejection(self):
        validation = SOURCE[SOURCE.index('MODE=${1:-quick}'):SOURCE.index('# Full gates share')]
        for mode, expected in [('nightly', 0), ('not-a-mode', 2)]:
            with self.subTest(mode=mode):
                result = subprocess.run([BASH, '-c', validation, 'check-fixture', mode],
                                        env=self.env, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_nightly_receipt_has_its_own_kind_not_release_acceptance(self):
        for mode in ('quick', 'full', 'nightly', 'timing'):
            with self.subTest(mode=mode):
                result = self.receipt(['PASS'], stamp='kind-' + mode, mode=mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = json.loads(self.latest.read_text())
                expected = 'vqro.nightly-check-receipt' if mode == 'nightly' else 'vqro.check-receipt'
                self.assertEqual(receipt['kind'], expected)
                self.assertEqual(receipt['mode'], mode)
                self.assertEqual(receipt['result'], 'pass')

    def test_nightly_registers_all_testing_contracts_with_selected_target(self):
        registration = SOURCE[SOURCE.index('BEFORE=$(snapshot'):SOURCE.index('\nrun_steps\nsleep 2')]
        expected = ['e2e-testing-unit', 'e2e-testing-integration', 'e2e-testing-perf', 'e2e-testing-finish-gate']
        for mode in ('quick', 'full', 'nightly', 'timing'):
            body = '\n'.join(['set -u', f'MODE={mode}', 'RUN=fixture', 'TARGET="target with spaces"', 'LOGS=fixture',
                              'CARGO=()', 'CLEAN=()', 'snapshot() { :; }',
                              'step() { printf "%s\\t" "$@"; printf "\\n"; }', registration])
            result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [line.rstrip('\t').split('\t') for line in result.stdout.splitlines() if line.startswith('e2e-testing-')]
            self.assertEqual([row[0] for row in rows], expected if mode == 'nightly' else [])
            for row in rows:
                self.assertEqual(row[1:3], ['CARGO_TARGET_DIR=target with spaces', 'python3'])
                self.assertEqual(row[3], 'tests/' + row[0].replace('-', '_') + '.py')

    def test_testing_contracts_are_serial_and_exit_77_is_skip_not_pass(self):
        body = shell_function('sensitive') + '\n' + '\n'.join(
            f'if sensitive {name}; then echo serial:{name}; else echo independent:{name}; fi'
            for name in ('e2e-testing-unit', 'e2e-testing-integration', 'e2e-testing-perf', 'e2e-testing-finish-gate'))
        result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['serial:e2e-testing-unit', 'serial:e2e-testing-integration',
                                                    'serial:e2e-testing-perf', 'serial:e2e-testing-finish-gate'])
        result, receipt, _ = self.gate("step build-zero-warnings true\nstep e2e-testing-perf bash -c 'exit 77'")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt['steps'][-1]['result'], 'skip')
        self.assertEqual(receipt['skipped'], ['e2e-testing-perf'])

    def test_durability_phase_census_keeps_small_backend_suites_independent(self):
        names = DURABILITY_SUITES + ('e2e-same-setup', 'e2e-providers', 'e2e-agent-stop', 'python-unittest')
        body = shell_function('sensitive') + '\n' + '\n'.join(
            f'if sensitive {name}; then echo serial:{name}; else echo independent:{name}; fi' for name in names)
        result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [('serial:' if name in DURABILITY_SUITES else 'independent:') + name for name in names])

    def test_testing_contract_platform_skips_are_explicit_and_unverified(self):
        names = ('e2e-testing-unit', 'e2e-testing-integration', 'e2e-testing-perf', 'e2e-testing-finish-gate')
        commands = 'CHECK_SYSTEM=Darwin\nstep build-zero-warnings true\n' + '\n'.join(f'step {name} false' for name in names)
        result, receipt, _ = self.gate(commands)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt['skipped'], list(names))
        self.assertTrue(all(step['result'] == 'skip' for step in receipt['steps'][1:]))

    def test_timing_mode_registers_only_the_three_budget_probes(self):
        registration = SOURCE[SOURCE.index('BEFORE=$(snapshot'):SOURCE.index('\nrun_steps\nsleep 2')]
        body = '\n'.join(['set -u', 'MODE=timing', 'RUN=fixture', 'TARGET=fixture', 'LOGS=fixture',
                          'CARGO=()', 'CLEAN=()', 'snapshot() { :; }',
                          'step() { printf "%s\\n" "$1"; }', registration])
        result = subprocess.run([BASH, '-c', body], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([line for line in result.stdout.splitlines() if not line.startswith('vqro check')],
                         ['pi-bridge-memory', 'e2e-tui-scale-budgets', 'scale-harness'])

    def test_only_timing_budget_breaches_are_unverified_under_observed_contention(self):
        # The private step must stay alive until the REAL sampler has retained a
        # snapshot. A short sleep alone races interpreter startup/descheduling.
        repo = self.root/'observed-sampler'
        (repo/'scripts').mkdir(parents=True)
        (repo/'scripts/suspend_clock.py').write_text((ROOT/'scripts/suspend_clock.py').read_text())
        (repo/'scripts/timing_contention.py').write_text(f'''from pathlib import Path
import runpy,sys
module=runpy.run_path({str(ROOT/'scripts/timing_contention.py')!r})
wait=module['select'].select
def observed_wait(read,write,error,timeout=None):
    if timeout is not None and timeout > 0:
        output=Path(sys.argv[sys.argv.index('--output')+1])
        (output.parent/'sample-retained').write_text('observed')
    return wait(read,write,error,timeout)
module['select'].select=observed_wait
raise SystemExit(module['main']())
''')
        workload = '''import pathlib,sys,time
ready=pathlib.Path(sys.argv[1]); end=time.monotonic()+10
while not ready.exists():
    if time.monotonic() >= end: raise RuntimeError('sampler did not retain a snapshot')
    time.sleep(.002)
start=time.monotonic(); time.sleep(.03)
sys.exit(78 if time.monotonic()-start > .001 else 0)
'''
        stub = shlex.quote(sys.executable) + ' -c ' + shlex.quote(workload) + ' "$LOGS/sample-retained"'
        with (self.root/'slots/quick-slot-1.lock').open('w') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            for mode, exclusive, expected in [('full', False, 'skip'), ('timing', False, 'FAIL'), ('full', True, 'FAIL')]:
                with self.subTest(mode=mode, exclusive=exclusive):
                    self.env['VQRO_GATE_EXCLUSIVE'] = str(int(exclusive))
                    prefix = '' if mode == 'timing' else 'step build-zero-warnings true\n'
                    result, receipt, _ = self.gate(f'REPO={shlex.quote(str(repo))}\n' + prefix + 'step scale-harness ' + stub, mode=mode)
                    step = receipt['steps'][-1]
                    self.assertEqual(step['result'], expected, result.stdout + result.stderr)
                    self.assertEqual(step['command_exit_code'], 78, 'retain suite exit before timing grading')
                    self.assertEqual(result.returncode, 0 if expected == 'skip' else 1)
                    self.assertEqual(step['contention']['status'], 'available')
                    self.assertIn('other_gate_slot_held', step['contention']['reasons'])
                    self.assertTrue(all(row['other_slots'] == ['quick-slot-1.lock']
                                        for row in step['contention']['samples']))
                    if expected == 'skip': self.assertEqual(step['reason'], 'unverified (contended)')
            # A host suspend must supersede the ordinary unverified/77 timing
            # grade without losing either the suite's 78 or the grader's 77.
            self.env['VQRO_GATE_EXCLUSIVE'] = '0'
            end = {'status': 'available', 'boottime_seconds': 112., 'monotonic_seconds': 90., 'success': 1}
            result, receipt, _ = self.gate(f'REPO={shlex.quote(str(repo))}\nstep build-zero-warnings true\nstep scale-harness ' + stub,
                clocks={'scale-harness:end': end, 'gate:end': end})
            self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
            step = receipt['steps'][-1]
            self.assertEqual(step['result'], 'INVALID')
            self.assertEqual(step['command_exit_code'], 78)
            self.assertEqual(step['graded_exit_code'], 77)
            self.assertEqual(step['reason'], 'kernel suspend request recorded (success)')
            self.assertEqual(receipt['skipped'], [])
            self.assertEqual(receipt['failed'], [])

    def test_timing_passes_and_correctness_failures_are_not_downgraded(self):
        with (self.root/'slots/quick-slot-1.lock').open('w') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            for mode in ('full', 'timing'):
                for code, expected in [(0, 'PASS'), (1, 'FAIL')]:
                    with self.subTest(mode=mode, code=code):
                        prefix = '' if mode == 'timing' else 'step build-zero-warnings true\n'
                        command = "step scale-harness /bin/bash -c 'sleep .03; exit " + str(code) + "'"
                        result, receipt, _ = self.gate(prefix + command, mode=mode)
                        self.assertEqual(receipt['steps'][-1]['result'], expected, result.stderr)
                        self.assertEqual(result.returncode, int(code != 0))

    def test_missing_sampler_facts_never_pass_a_budget_breach(self):
        self.env.pop('VQRO_GATE_SLOT_DIR')
        for mode, expected in [('full', 'skip'), ('timing', 'FAIL')]:
            prefix = '' if mode == 'timing' else 'step build-zero-warnings true\n'
            result, receipt, _ = self.gate(prefix + "step scale-harness /bin/bash -c 'sleep .03; exit 78'", mode=mode)
            step = receipt['steps'][-1]
            self.assertEqual(step['result'], expected, result.stderr)
            self.assertEqual(step['contention']['status'], 'unavailable')
            self.assertNotEqual(step['result'], 'PASS')

    def test_failed_build_with_no_binary_does_not_start_dependents(self):
        for mode in ('quick', 'full', 'nightly'):
            with self.subTest(mode=mode):
                result, receipt, logs = self.gate('''
step licenses true
step build-zero-warnings test -x "$LOGS/missing-binary"
step e2e-dependent touch "$LOGS/dependent-ran"
step cargo-test touch "$LOGS/sensitive-ran"
''', mode=mode)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(receipt['result'], 'fail')
                self.assertIn('build-zero-warnings', receipt['failed'])
                self.assertFalse((logs/'dependent-ran').exists(), 'missing build must stop dependent commands')
                self.assertFalse((logs/'sensitive-ran').exists(), 'missing build must stop timing probes too')
                self.assertEqual([s['name'] for s in receipt['steps']],
                                 ['licenses', 'build-zero-warnings', 'e2e-dependent', 'cargo-test'])
                for name in ('e2e-dependent', 'cargo-test'):
                    self.assertIn(name, receipt['failed'])
                    self.assertEqual((logs/f'{name}.log').read_text(), 'not run: build failed\n')

    def test_missing_build_registration_fails_the_outer_gate_with_an_ordered_census(self):
        cases = [
            ('step licenses touch "$LOGS/license-ran"\nstep dependent touch "$LOGS/dependent-ran"',
             ['licenses', 'dependent']),
            ('step licenses touch "$LOGS/license-ran"\nstep renamed-build touch "$LOGS/build-ran"\nstep dependent touch "$LOGS/dependent-ran"',
             ['licenses', 'renamed-build', 'dependent']),
            ('', ['build-zero-warnings']),
        ]
        for mode in ('quick', 'full', 'nightly'):
            for commands, expected in cases:
                with self.subTest(mode=mode, registered=expected):
                    result, receipt, logs = self.gate(commands, mode=mode)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual(receipt['result'], 'fail')
                    self.assertEqual(receipt['failed'], expected)
                    self.assertEqual([s['name'] for s in receipt['steps']], expected)
                    self.assertEqual(receipt['skipped'], [])
                    self.assertFalse(list(logs.glob('*-ran')), 'invalid registration must not run any command')
                    self.assertNotIn('PASS: 0/0', result.stdout)
                    for step in receipt['steps']:
                        self.assertEqual(step['result'], 'FAIL')
                        self.assertIn('not registered', Path(step['log']).read_text())

    def test_skipped_build_does_not_qualify_dependent_steps(self):
        result, receipt, logs = self.gate('''
step build-zero-warnings /bin/bash -c 'exit 77'
step dependent touch "$LOGS/dependent-ran"
''')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(receipt['skipped'], ['build-zero-warnings'])
        self.assertEqual(receipt['failed'], ['dependent'])
        self.assertFalse((logs/'dependent-ran').exists())

    def test_missing_build_result_fails_closed_with_the_full_census(self):
        publish = shell_function('run_step').replace('run_step()', 'publish()', 1)
        commands = publish + '''
run_step() {
    if [ "${STEP_NAMES[$1]}" = "$BUILD_STEP" ]; then return; fi
    publish "$@"
}
step licenses true
step build-zero-warnings true
step dependent touch "$LOGS/dependent-ran"
'''
        result, receipt, logs = self.gate(commands)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(receipt['failed'], ['build-zero-warnings', 'dependent'])
        self.assertFalse((logs/'dependent-ran').exists())
        self.assertIn('build stopped before recording its result', (logs/'build-zero-warnings.log').read_text())

    def test_failing_command_fails_the_gate_and_receipt(self):
        result, receipt, logs = self.gate('''
step build-zero-warnings true
step broken /bin/bash -c 'echo fixture-failure; exit 7'
step healthy true
step cargo-test true
''')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(receipt['result'], 'fail')
        self.assertEqual(receipt['failed'], ['broken'])
        self.assertIn('fixture-failure', (logs/'broken.log').read_text())
        self.assertEqual([s['name'] for s in receipt['steps']],
                         ['build-zero-warnings', 'broken', 'healthy', 'cargo-test'])

    def test_exit_77_through_the_scheduler_is_not_counted_as_passed(self):
        result, receipt, _ = self.gate('''
step build-zero-warnings true
step optional /bin/bash -c 'exit 77'
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt['skipped'], ['optional'])
        self.assertEqual(receipt['steps'][1]['result'], 'skip')
        self.assertIn('PASS: 1/2, 1 skipped', result.stdout)
        self.assertIn('SKIP', result.stdout)

    def test_worker_killed_before_result_is_a_named_failure_not_a_missing_row(self):
        # This command only kills its own private run_step parent, never the test runner or a real service.
        result, receipt, logs = self.gate('''
step build-zero-warnings true
step crashed /bin/bash -c 'kill -KILL "$PPID"'
step healthy true
step cargo-test true
''')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(receipt['failed'], ['crashed'])
        self.assertEqual([s['name'] for s in receipt['steps']],
                         ['build-zero-warnings', 'crashed', 'healthy', 'cargo-test'])
        self.assertIn('worker stopped before recording its result', (logs/'crashed.log').read_text())

    def test_zero_warning_build_rejects_warnings_and_compiler_errors(self):
        for output, code, expected in (('', 0, 'pass'), ('warning: fixture', 0, 'fail'), ('', 9, 'fail')):
            with self.subTest(output=output, code=code):
                # Checkout provenance has its own actual-build controls; isolate compiler grading here.
                commands = ('TARGET=$LOGS/target\nCARGO=(guarded_cargo)\n'
                            'guarded_cargo() { if [ "$1" = "$VQRO_PYTHON" ]; then return 0; fi; "$@"; }\n'
                            "cargo() { printf '%s\\n' " + shlex.quote(output) +
                            f'; return {code}; }}\nstep build-zero-warnings no_warnings\n')
                result, receipt, _ = self.gate(commands)
                self.assertEqual(receipt['result'], expected, result.stderr)
                self.assertEqual(result.returncode, 0 if expected == 'pass' else 1)

    def test_leftover_classification_is_fail_only_when_scoped_and_never_kills_unscoped(self):
        classification = SOURCE[SOURCE.index('LEFT=${LEFT% }'):SOURCE.index('\nrm -rf "$RUN"')]
        for scoped, leaked, expected in ((False, False, 'UNSCOPED'), (False, True, 'UNSCOPED'),
                                         (True, False, 'PASS'), (True, True, 'FAIL')):
            with self.subTest(scoped=scoped, leaked=leaked):
                # Fixture PID is the owned shell itself, not a leak. Intercept kill: no real signal is sent.
                cleanup = '\n'.join(['CGROUP=' + ('fixture' if scoped else ''),
                                     'LEFT=' + ('$$' if leaked else ''), 'SCOPE=fixture',
                                     'suspend_sample no-leftover-processes start > "$LOGS/no-leftover-processes-clock-start.json"',
                                     'kill() { printf "%s\\n" "$*" >> "$LOGS/kill-calls"; }', classification])
                result, receipt, logs = self.gate('step build-zero-warnings true', cleanup=cleanup)
                self.assertEqual(receipt['steps'][-1]['result'], expected, result.stderr)
                self.assertEqual(result.returncode, 1 if expected == 'FAIL' else 0)
                self.assertEqual((logs/'kill-calls').exists(), scoped and leaked)
                if scoped and leaked:
                    self.assertEqual((logs/'kill-calls').read_text().strip(), '-9 ' + receipt['leftover_pids'][0])
                if not scoped:
                    self.assertNotEqual(receipt['steps'][-1]['result'], 'PASS', 'UNSCOPED is not verified clean')

    def test_concurrency_bound_and_drained_serial_phase(self):
        worker = self.root/'worker.py'
        worker.write_text('''import fcntl, json, pathlib, sys, time
root, kind = pathlib.Path(sys.argv[1]), sys.argv[2]
def update(start):
    with (root/'work.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root/'work.json'
        data = json.loads(path.read_text()) if path.exists() else dict(active=0, peak=0, done=0, sensitive=[])
        if kind == 'sensitive' and start:
            assert data['active'] == 0 and data['done'] == 6, data
            data['sensitive'].append(sys.argv[3])
        data['active'] += 1 if start else -1
        data['peak'] = max(data['peak'], data['active'])
        if kind != 'sensitive' and not start: data['done'] += 1
        path.write_text(json.dumps(data))
update(True)
time.sleep(.05)  # Workload overlap, not a wall-time assertion: only counts/order are checked.
update(False)
''')
        for mode in ('quick', 'full'):
            with self.subTest(mode=mode):
                command = shlex.quote(sys.executable) + ' ' + shlex.quote(str(worker)) + ' "$LOGS" '
                steps = ['step build-zero-warnings true']
                steps.extend(f'step worker-{i} {command}work' for i in range(6))
                serial_names = ('cargo-test', 'history-budget') + DURABILITY_SUITES
                sensitive = [f'step {name} {command}sensitive {name}' for name in serial_names]
                if mode == 'full': steps[2:2] = sensitive  # Registration order must not choose phase order.
                else: steps.extend(sensitive)
                result, receipt, logs = self.gate('\n'.join(steps), mode=mode, jobs=2)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(receipt['failed'], [])
                data = json.loads((logs/'work.json').read_text())
                self.assertLessEqual(data['peak'], 2 if mode == 'full' else 1)
                self.assertEqual(data['done'], 6)
                self.assertEqual(data['sensitive'], list(serial_names))
                self.assertEqual(data['active'], 0)

    def scheduled(self, names, mode="full"):
        """Run check.sh's own run_steps over fake steps: the build step marks the binaries ready, the others say
        whether they ran before or after it."""
        body = "\n".join(["set -u", f"MODE={mode}", "CHECK_JOBS=6", "LOGS=$1",
                          "STEP_NAMES=(" + " ".join(names) + ")", "show_ready(){ :; }",
                          'run_step(){ local i=$1 name=${STEP_NAMES[$1]}',
                          '  if [ "$name" = build-zero-warnings ]; then sleep 0.2; touch "$LOGS/built"; echo "BUILT"; '
                          '  elif [ -f "$LOGS/built" ]; then echo "AFTER $name"; else echo "BEFORE $name"; fi',
                          '  printf "%s\\tPASS\\t0\\t-\\n" "$name" > "$LOGS/step-$i.tsv"; }',
                          SOURCE[SOURCE.index("BUILD_STEP="):SOURCE.index("\n", SOURCE.index("BUILD_STEP="))],
                          shell_function("sensitive"), shell_function("run_steps"), "run_steps"])
        logs = Path(tempfile.mkdtemp(dir=self.root))
        r = subprocess.run([BASH, "-c", body, "sched", str(logs)], capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout.split("\n")

    def test_the_build_runs_before_every_concurrent_step_wherever_steps_are_inserted(self):
        # Steps registered before the build (licenses, vendor checks, ...) run serially with it; every later step,
        # concurrent or serial, sees the built binaries, whatever position the build has.
        for names in (["licenses", "manifest-deps", "build-zero-warnings", "e2e-a", "e2e-b", "cargo-test"],
                      ["licenses", "vendor-libghostty", "manifest-deps", "new-check", "build-zero-warnings", "e2e-a", "cargo-test"]):
            for mode in ("full", "quick", "nightly"):
                rc, out = self.scheduled(names, mode)
                self.assertEqual(rc, 0, out)
                after = names[names.index("build-zero-warnings") + 1:]
                self.assertEqual(sorted(l for l in out if l.startswith("AFTER")), sorted(f"AFTER {n}" for n in after), (names, mode, out))
        rc, out = self.scheduled(["licenses", "e2e-a"])
        self.assertNotEqual(rc, 0, "a gate without the build step refuses to run")

    def test_exit_77_is_skip_not_pass_or_failure_in_the_table(self):
        body = f"set -u\nSKIP_EXIT=77\nLOGS={shlex.quote(str(self.root))}\nSTEPS=$LOGS/steps.tsv\n: > \"$STEPS\"\n"
        body += f'REPO={shlex.quote(str(ROOT))}\nMODE=quick\n'
        body += SCHEDULER
        body += "step passed bash -c 'exit 0'\nstep skipped bash -c 'exit 77'\nstep failed bash -c 'exit 7'\n"
        body += 'for i in 0 1 2; do run_step "$i"; show_ready; done\n'
        result = subprocess.run([BASH, "-c", body], text=True, capture_output=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [line.split("\t") for line in self.steps.read_text().splitlines()]
        self.assertEqual([r[1] for r in rows], ["PASS", "SKIP", "FAIL"])
        self.assertIn("SKIP", result.stdout)

    def test_skip_is_non_failing_explicit_and_not_counted_as_passed(self):
        result = self.receipt(["PASS"] * 39 + ["SKIP", "SKIP"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS: 39/41, 2 skipped", result.stdout)
        receipt = json.loads(self.latest.read_text())
        self.assertEqual(receipt["result"], "pass")
        self.assertEqual(receipt["failed"], [])
        self.assertEqual(receipt["skipped"], ["step-39", "step-40"])
        self.assertEqual(receipt["steps"][-1]["result"], "skip")
        archive = self.root / "check-receipt-fixture-20261120-000000-1.json"
        self.assertEqual(archive.read_bytes(), self.latest.read_bytes())
        self.assertEqual(archive.stat().st_mode & 0o777, 0o400, "do not widen a restrictive umask")

    def test_real_failure_still_fails_beside_a_skip(self):
        result = self.receipt(["PASS", "SKIP", "FAIL"])
        self.assertEqual(result.returncode, 1)
        receipt = json.loads(self.latest.read_text())
        self.assertEqual(receipt["result"], "fail")
        self.assertEqual(receipt["failed"], ["step-2"])
        self.assertEqual(receipt["skipped"], ["step-1"])
        self.assertIn("FAIL: 1/3, 1 skipped", result.stdout)

    def test_verdict_fail_outranks_unrelated_invalid_and_preserves_evidence(self):
        for resample in (False, True):
            with self.subTest(receipt_end_sample=resample):
                provenance = ()
                if resample:
                    checkout = self.root/'verdict-checkout'
                    (checkout/'scripts').mkdir(parents=True)
                    end = clock_fixture({'status': 'available', 'boottime_seconds': 107.,
                                         'monotonic_seconds': 90., 'success': 1})
                    (checkout/'scripts/suspend_clock.py').write_text(
                        'import runpy\nclock=runpy.run_path(' + repr(str(ROOT/'scripts/suspend_clock.py')) + ')\n'
                        'compare=clock["compare"]\ndef sample(system): return ' + repr(end) + '\n')
                    (self.root/'gate-clock-start.json').write_text(json.dumps(clock_fixture()))
                    provenance = (checkout, self.root/'target', 'fixture', 'suspend-required', 'Linux')
                result = self.receipt(['PASS', 'FAIL', 'INVALID'], stamp=f'verdict-{resample}',
                                      provenance=provenance)
                receipt = json.loads(self.latest.read_text())
                self.assertEqual(receipt['failed'], ['step-1'])
                self.assertEqual(receipt['invalid'], ['step-2'])
                self.assertEqual(receipt['skipped'], [])
                self.assertEqual([step['result'] for step in receipt['steps']], ['PASS', 'FAIL', 'INVALID'])
                self.assertIn('invalid_reason', receipt)
                if resample:
                    self.assertTrue(receipt['suspend']['invalid'])
                    self.assertTrue(receipt['suspend']['event_recorded'])
                    self.assertEqual(receipt['suspend']['gap_seconds'], 7.)
                self.assertEqual(receipt['result'], 'fail')
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('FAIL: 1/3, 0 skipped', result.stdout)

    def test_verdict_invalid_only_remains_invalid(self):
        result = self.receipt(['PASS', 'INVALID'])
        receipt = json.loads(self.latest.read_text())
        self.assertEqual(receipt['result'], 'invalid')
        self.assertEqual(receipt['failed'], [])
        self.assertEqual(receipt['invalid'], ['step-1'])
        self.assertEqual(result.returncode, 79, result.stdout + result.stderr)
        self.assertIn('INVALID: 1/2, 0 skipped', result.stdout)

    def test_verdict_pass_only_remains_pass(self):
        result = self.receipt(['PASS'])
        receipt = json.loads(self.latest.read_text())
        self.assertEqual(receipt['result'], 'pass')
        self.assertEqual(receipt['failed'], [])
        self.assertEqual(receipt['invalid'], [])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS: 1/1, 0 skipped', result.stdout)

    def test_latest_updates_but_each_archive_is_preserved_and_exclusive(self):
        self.assertEqual(self.receipt(["PASS"]).returncode, 0)
        first = self.root / "check-receipt-fixture-20261120-000000-1.json"
        original = first.read_bytes()
        second = self.receipt(["SKIP"], stamp="20261120-000000-2")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.read_bytes(), original)
        self.assertNotEqual(self.latest.read_bytes(), original)
        latest = self.latest.read_bytes()
        collision = self.receipt(["FAIL"], stamp="20261120-000000-1")
        self.assertNotEqual(collision.returncode, 0)
        self.assertIn("FileExistsError", collision.stderr)
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(self.latest.read_bytes(), latest, "collision must not replace latest evidence")
        self.assertEqual(len(list(self.root.glob("check-receipt-fixture-*.json"))), 2)

    def test_same_second_runs_have_distinct_stamps(self):
        assignment = next(line for line in SOURCE.splitlines() if line.startswith("STAMP="))
        body = "date() { printf fixed; }\n" + assignment + '\nprintf "%s\\n" "$STAMP"\n'
        stamps = [subprocess.check_output([BASH, "-c", body], env=self.env, text=True).strip() for _ in range(2)]
        self.assertNotEqual(*stamps)

    def test_custom_latest_receipt_gets_an_immutable_sibling(self):
        folder = self.root / "custom"
        folder.mkdir()
        latest = folder / "accepted.json"
        result = self.receipt(["PASS"], latest=latest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((folder / "check-receipt-fixture-20261120-000000-1.json").read_bytes(), latest.read_bytes())

    def test_absent_bun_skips_but_a_present_failing_bun_does_not(self):
        missing = 'command() { return 1; }\nSKIP_EXIT=77\n' + MODEL + "\nopentui_model\n"
        result = subprocess.run([BASH, "-c", missing], text=True, capture_output=True, env=self.env, cwd=ROOT)
        self.assertEqual(result.returncode, 77)
        self.assertIn("SKIP", result.stdout)
        bun = self.root / "bun"
        bun.write_text("#!/bin/sh\nexit 9\n")
        bun.chmod(0o755)
        present = f"command() {{ printf '%s\\n' {shlex.quote(str(bun))}; }}\nSKIP_EXIT=77\n" + MODEL + "\nopentui_model\n"
        result = subprocess.run([BASH, "-c", present], text=True, capture_output=True, env=self.env, cwd=ROOT)
        self.assertEqual(result.returncode, 9, "a genuine model-test failure must not become SKIP")

    def test_opentui_missing_dependencies_exit_77_before_starting_anything(self):
        staged = self.root / "tests/e2e_opentui.py"
        staged.parent.mkdir()
        staged.write_text((ROOT / "tests/e2e_opentui.py").read_text())
        (staged.parent / "opentui_runtime.py").write_text((ROOT / "tests/opentui_runtime.py").read_text())
        (staged.parent / "ui_process_cleanup.py").write_text((ROOT / "tests/ui_process_cleanup.py").read_text())
        result = subprocess.run([sys.executable, str(staged), str(self.root / "no-binaries")],
                                text=True, capture_output=True, env=self.env)
        self.assertEqual(result.returncode, 77, result.stderr)
        self.assertIn("SKIP OpenTUI", result.stdout)
        self.assertFalse((self.root / "no-binaries").exists())

    def test_opentui_required_by_the_full_gate_fails_instead_of_skipping(self):
        staged = self.root / "req/tests/e2e_opentui.py"
        staged.parent.mkdir(parents=True)
        staged.write_text((ROOT / "tests/e2e_opentui.py").read_text())
        (staged.parent / "opentui_runtime.py").write_text((ROOT / "tests/opentui_runtime.py").read_text())
        (staged.parent / "ui_process_cleanup.py").write_text((ROOT / "tests/ui_process_cleanup.py").read_text())
        result = subprocess.run([sys.executable, str(staged), str(self.root / "no-binaries"), "--require-opentui",
                                 "--modules", str(self.root / "absent-modules")],
                                text=True, capture_output=True, env=self.env)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("FAIL OpenTUI", result.stdout)
        self.assertFalse((self.root / "no-binaries").exists())

    def test_full_gate_passes_the_modules_and_requires_opentui(self):
        script = (ROOT / "scripts/check.sh").read_text()
        line = next(l for l in script.splitlines() if "tests/e2e_opentui.py" in l)
        self.assertIn("--require-opentui", line)
        self.assertIn("VQRO_UPGRADE_OPENTUI_MODULES", script.split("tests/e2e_opentui.py", 1)[1].splitlines()[1])


if __name__ == "__main__":
    unittest.main()
