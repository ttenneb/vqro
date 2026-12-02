"""Pure plan/grading guards only: NO measurement, populated fixture or core launch."""
import ast
import copy
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
PROBES = ROOT / 'scripts/probes'
sys.path.insert(0, str(PROBES))
spec = importlib.util.spec_from_file_location('tasking_interference', PROBES / 'tasking_interference.py')
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


def synthetic_plan():
    plan = harness.template('a' * 40)
    plan.update(core_sha256='b' * 64, fixture_sha256='c' * 64)
    plan['approval'] = dict.fromkeys(plan['approval'], 'UNIT TEST ONLY, NOT CLEARANCE')
    plan['fixture'].update(minimum_serialized_bytes=1, task_ids=['a', 'b', 'c', 'd'])
    plan['budgets'] = {key: 100 for key in harness.BUDGETS}
    return plan


def synthetic_result(plan):
    traffic = plan['traffic']
    return {'suspend_check': {'valid': True}, 'loaded': True, 'errors': [], 'overload': 0, 'all_calls': [1], 'slow_calls': [], 'elapsed_s': 1,
      'environment': [{'phase': phase} for phase in ('before', 'during', 'after')],
      'latencies': {kind: [1] * (traffic['snapshot_cycles'] if kind == 'snapshot' else
          traffic['writers'] * traffic['writes_per_writer'] if kind == 'task' else traffic['control_ops'])
          for kind in ('task', 'layout', 'interrupt', 'answer', 'snapshot')},
      'operations': [str(n) for n in range(traffic['writers'] * traffic['writes_per_writer'])],
      'rss': [10, 10], 'high_water': [10, 10], 'cycle_rss': [10] * traffic['snapshot_cycles']}


class MeasurementPlanTests(unittest.TestCase):
    def test_template_has_missing_budgets_and_is_never_execution_clearance(self):
        plan = harness.template('a' * 40)
        harness.validate(plan, approved=False)
        self.assertTrue(all(value is None for value in plan['budgets'].values()))
        with self.assertRaises(ValueError):
            harness.validate(plan, approved=True)

    def test_every_numeric_budget_required_finite_and_not_boolean(self):
        for key in harness.BUDGETS:
            for invalid in (None, True, math.inf, -1):
                with self.subTest(key=key, invalid=invalid):
                    plan = synthetic_plan(); plan['budgets'][key] = invalid
                    with self.assertRaises(ValueError):
                        harness.validate(plan, approved=True)

    def test_declared_reservation_is_not_claimed_serialized_file_coverage(self):
        plan = synthetic_plan()
        plan['fixture']['minimum_serialized_bytes'] = None
        with self.assertRaisesRegex(ValueError, 'actual fixture bytes'):
            harness.validate(plan, approved=True)
        plan = synthetic_plan(); plan['fixture']['retained_tasks'] = 1024
        with self.assertRaisesRegex(ValueError, 'silently smaller'):
            harness.validate(plan, approved=True)

    def test_missing_or_duplicate_adoption_and_incomplete_controls_fail(self):
        plan = synthetic_plan()
        self.assertEqual(harness.grade(plan, synthetic_result(plan)), [])
        for key in ('operations', 'rss', 'high_water', 'cycle_rss'):
            result = synthetic_result(plan); result[key] = []
            self.assertTrue(harness.grade(plan, result))
        result = synthetic_result(plan); result['operations'][-1] = result['operations'][0]
        self.assertTrue(harness.grade(plan, result))
        result = synthetic_result(plan); result['latencies']['answer'].pop()
        self.assertTrue(harness.grade(plan, result))

    def test_unknown_outcomes_and_memory_growth_never_become_pass(self):
        plan = synthetic_plan()
        result = synthetic_result(plan); result['errors'] = ['adoption unknown; original op retained']
        self.assertTrue(harness.grade(plan, result))
        result = synthetic_result(plan); result['cycle_rss'] = [10, 20, 30, 40, 200]
        self.assertTrue(harness.grade(plan, result))

    def test_all_recorded_memory_contributes_to_peak(self):
        plan = synthetic_plan(); result = synthetic_result(plan)
        result['cycle_rss'] = [200] * plan['traffic']['snapshot_cycles']
        self.assertIn('peak RSS budget', harness.grade(plan, result))

    def test_all_measured_series_require_finite_nonnegative_numbers(self):
        plan = synthetic_plan()
        for kind in ('task', 'layout', 'interrupt', 'answer', 'snapshot', 'rss', 'high_water', 'cycle_rss'):
            for invalid in (math.nan, math.inf, -1, True, '1'):
                with self.subTest(kind=kind, invalid=invalid):
                    result = synthetic_result(plan)
                    target = result['latencies'] if kind in result['latencies'] else result
                    target[kind] = [invalid] * len(target[kind])
                    self.assertTrue(harness.grade(plan, result))

    def test_each_latency_series_requires_exact_declared_count(self):
        plan = synthetic_plan()
        for kind in ('task', 'layout', 'interrupt', 'answer', 'snapshot'):
            result = synthetic_result(plan); result['latencies'][kind] = [1]
            self.assertTrue(harness.grade(plan, result))

    def test_c1_header_revision_covers_every_entry_version(self):
        document = {'format': 1, 'domain': 'tasking', 'owner': 'tasking', 'max_bytes': 16777216,
                    'revision': 1, 'last': None, 'entries': {'operational/tasking/meta': {'version': 2, 'value': {}}}}
        with self.assertRaisesRegex(ValueError, 'domain revision'):
            harness.validate_c1(document, 100)
        document['revision'] = 2
        harness.validate_c1(document, 100)
        document['entries']['operational/tasking/meta']['version'] = True
        with self.assertRaises(ValueError):
            harness.validate_c1(document, 100)

    def test_window_requires_exact_read_only_native_preflight_receipt(self):
        plan = synthetic_plan()
        with self.assertRaises(ValueError):
            harness.verify_preflight(plan)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.json'
            record = {key: plan[key] for key in ('source', 'core_sha256', 'fixture_sha256')}
            record.update(kind='tasking.native-recovery-preflight', result='pass', read_only=True)
            path.write_text(json.dumps(record))
            plan['recovery_preflight'] = {'path': str(path), 'sha256': harness.sha(path)}
            harness.verify_preflight(plan)
            plan['fixture_sha256'] = 'd' * 64
            with self.assertRaisesRegex(ValueError, 'does not match'):
                harness.verify_preflight(plan)

    def test_suspend_boot_change_and_missing_clock_evidence_discard(self):
        start = {'boot_id': 'unit-boot', 'monotonic_before_ns': 100, 'monotonic_after_ns': 102,
                 'boottime_ns': 1000, 'realtime_ns': 10000}
        end = dict(start, monotonic_before_ns=200, monotonic_after_ns=202, boottime_ns=1100, realtime_ns=10100)
        self.assertTrue(harness.suspend_check(start, end)['valid'])
        self.assertTrue(harness.suspend_check(start, dict(end, realtime_ns=999999))['valid'])  # NTP is not suspend
        for changed in (dict(end, boottime_ns=1000000), dict(end, boot_id='other'), {'unavailable': 'PermissionError'}):
            with self.subTest(changed=changed):
                self.assertFalse(harness.suspend_check(start, changed)['valid'])
                result = synthetic_result(synthetic_plan())
                result['suspend_check'] = harness.suspend_check(start, changed)
                self.assertTrue(harness.grade(synthetic_plan(), result))

    def test_profile_clock_finish_marks_discard_without_replaying_anything(self):
        start = {'boot_id': 'unit-boot', 'monotonic_before_ns': 100, 'monotonic_after_ns': 102,
                 'boottime_ns': 1000, 'realtime_ns': 10000}
        result = {'clock_start': start}
        end = dict(start, monotonic_before_ns=200, monotonic_after_ns=202, boottime_ns=1000000)
        with patch.object(harness, 'clock_sample', return_value=end):
            harness.finish_clocks(result)
        self.assertTrue(result['discarded'])
        self.assertEqual(result['clock_end'], end)
        # The SAME check also covers suspend between two otherwise-valid profiles.
        self.assertFalse(harness.suspend_check(start, end)['valid'])

    def test_snapshot_cadence_and_duration_are_predeclared_bounded(self):
        plan = synthetic_plan()
        self.assertEqual(plan['traffic']['snapshot_interval_ms'], 16000)
        plan['traffic']['snapshot_interval_ms'] = 60000
        with self.assertRaisesRegex(ValueError, 'bounded run duration'):
            harness.validate(plan, approved=True)

    def test_commit_logs_are_evidence_not_invented_per_call_attribution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'core-unit.log').write_text('vqro: slow_commit total_ms=3200 temp_sync_ms=3000 dir_sync_ms=10 slow=temp_sync suppressed=2\n')
            result = {'slow_calls': [{'method': 'unit', 'elapsed_ms': 3200}]}
            harness.attach_commit_evidence(result, root)
            call = result['slow_calls'][0]
            self.assertTrue(call['fsync_observed'])
            self.assertEqual(call['slowest_commit_stages'], ['temp_sync'])
            self.assertFalse(call['task_code_proven'])
            self.assertIn('UNKNOWN', call['attribution'])
            (root / 'core-unit.log').unlink()
            harness.attach_commit_evidence(result, root)
            self.assertIsNone(call['fsync_observed'])
            self.assertFalse(call['task_code_proven'])
            self.assertEqual(call['commit_stage_evidence'], [])
            (root / 'core-unit.log').write_text('vqro: slow_commit total_ms=3200 slow=other\n')
            harness.attach_commit_evidence(result, root)
            self.assertIsNone(call['fsync_observed'])

    def test_paused_reader_call_contributes_to_max_and_diagnostic_handles(self):
        plan = synthetic_plan(); result = synthetic_result(plan)
        harness.record_call(result, 'operational.snapshot', 3001, 3000, kind='paused_reader_including_deliberate_pause')
        self.assertEqual(result['all_calls'][-1], 3001)
        self.assertEqual(result['slow_calls'][-1]['kind'], 'paused_reader_including_deliberate_pause')
        self.assertIn('per-call maximum budget', harness.grade(plan, result))

    def test_maximum_and_baseline_delta_are_not_hidden_by_p95(self):
        plan = synthetic_plan(); result = synthetic_result(plan)
        result['all_calls'] = [1] * 100 + [101]
        self.assertIn('per-call maximum budget', harness.grade(plan, result))
        before, after = synthetic_result(plan), synthetic_result(plan)
        after['latencies']['layout'] = [102] * len(after['latencies']['layout'])
        self.assertIn('layout loaded-minus-baseline p95 budget', harness.compare(plan, before, after))
        result = synthetic_result(plan); result['environment'].pop()
        self.assertTrue(harness.grade(plan, result))
        result = synthetic_result(plan); result['elapsed_s'] = 181
        self.assertTrue(harness.grade(plan, result))

    def test_psi_and_discard_reader_is_read_only_and_preserves_unavailable(self):
        class Virtual:
            def __init__(self, path): self.path = str(path)
            def __truediv__(self, name): return Virtual(self.path + '/' + str(name))
            def __str__(self): return self.path
            def glob(self, pattern):
                return [Virtual('/sys/block/test')] if self.path == '/sys/block' else []
            def read_text(self):
                if self.path.endswith('/inflight'): raise PermissionError('unavailable')
                return 'synthetic raw counters'
        with patch.object(harness, 'Path', Virtual):
            captured = harness.environment('during')
        self.assertEqual(captured['files']['/proc/pressure/io']['raw'], 'synthetic raw counters')
        self.assertIn('unavailable', captured['files']['/sys/block/test/inflight'])
        self.assertIn('not a zero-backlog claim', captured['discard_backlog'])

    def test_callback_setup_failures_are_recorded_without_profile_execution(self):
        tree = ast.parse(Path(harness.__file__).read_text())
        profile = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'profile')
        callbacks = {node.name: node for node in ast.walk(profile) if isinstance(node, ast.FunctionDef)}
        for name in ('writer', 'snapshots'):
            for error in (EOFError('unknown hello'), harness.Refusal({'data': {'kind': 'overloaded'}})):
                with self.subTest(callback=name, error=type(error).__name__):
                    result = {'errors': [], 'classified_overload': 0, 'overload_unknown': False}
                    namespace = {'client': Mock(side_effect=error),
                                 'fail': lambda scope, error: harness.record_error(result, scope, error)}
                    module = ast.fix_missing_locations(ast.Module(body=[copy.deepcopy(callbacks[name])], type_ignores=[]))
                    exec(compile(module, harness.__file__, 'exec'), namespace)
                    namespace[name](*([0] if name == 'writer' else []))
                    self.assertTrue(result['errors'])
                    self.assertEqual(result['overload_unknown'], isinstance(error, EOFError))
                    self.assertEqual(result['classified_overload'], 0 if isinstance(error, EOFError) else 1)

    def test_missing_enumerated_child_is_not_partial_memory_evidence(self):
        class Proc:
            def __init__(self, path): self.path = str(path)
            def __truediv__(self, name): return Proc(self.path + '/' + str(name))
            def glob(self, pattern): return [self / '111/children'] if self.path == '/proc/111/task' else []
            def read_text(self):
                if self.path.startswith('/proc/333/'):
                    raise FileNotFoundError('enumerated owned child missing')
                if self.path.endswith('/children'): return '333'
                if self.path.endswith('/status'): return 'VmHWM: 10 kB\n'
                if self.path.endswith('/stat'): return '111 (owned) ' + ' '.join(['S'] + ['0'] * 20 + ['10'])
                raise AssertionError(self.path)
        with patch.object(harness, 'Path', Proc), patch.object(harness.os, 'getpid', return_value=222), patch.object(harness.os, 'sysconf', return_value=4096):
            for high in (False, True):
                with self.subTest(high_water=high), self.assertRaises(ValueError):
                    harness.rss_family(111, high_water=high)

    def test_overload_observations_are_classified_or_explicitly_unknown(self):
        result = {'errors': [], 'classified_overload': 0, 'overload_unknown': False}
        harness.record_error(result, 'task', harness.Refusal({'data': {'kind': 'overloaded'}}))
        self.assertEqual(result['classified_overload'], 1)
        self.assertFalse(result['overload_unknown'])
        harness.record_error(result, 'snapshot', EOFError('outcome unknown'))
        self.assertTrue(result['overload_unknown'])
        self.assertEqual(result['classified_overload'], 1)
        plan = synthetic_plan(); measured = synthetic_result(plan); measured['overload'] = None
        self.assertIn('explicit overload count budget', harness.grade(plan, measured))

    def test_missing_approval_refuses_before_any_core_or_fixture_access(self):
        with patch.object(harness, 'PrivateCore', side_effect=AssertionError('must not launch')) as core:
            with self.assertRaises(ValueError):
                harness.execute(harness.template('a' * 40), Path('absent-core'), ROOT, Path('absent-fixture'), Path('absent-output'))
            core.assert_not_called()

    def test_cli_cannot_launch_without_explicit_approved_inputs(self):
        env = {'HOME': os.environ['HOME'], 'PATH': os.environ['PATH']}
        for args, code in (([], 2), (['--execute-approved'], 2), (['--preflight-only'], 2), (['--template'], 0)):
            result = subprocess.run([sys.executable, str(PROBES / 'tasking_interference.py'), *args], env=env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, code)
            if code == 0:
                self.assertIsNone(json.loads(result.stdout)['approval']['lead_clearance'])


if __name__ == '__main__':
    unittest.main()
