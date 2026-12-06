"""Synthetic observations only: no real kernel files, suspends, or timer sleeps."""
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

CLOCK = runpy.run_path(str(Path(__file__).resolve().parents[1]/'scripts/suspend_clock.py'))
BOOT = '12345678-1234-1234-1234-123456789abc'


def counters(success=0, fail=0, boot=BOOT, **phases):
    return {'status': 'available', 'boot_id_before': boot, 'boot_id_after': boot,
            'monotonic_before_ns': 0, 'monotonic_after_ns': 0,
            'values': dict(success=success, fail=fail, **phases)}


def pair(boot=100_000_000_000, mono=90_000_000_000, success=0, fail=0, width=0, **phases):
    return {'system': 'Linux', 'source': 'synthetic-fixture', 'status': 'available', 'boottime_ns': boot,
            'boottime_seconds': boot/1e9, 'monotonic_seconds': (2*mono+width)/2e9,
            'uncertainty_seconds': width/2e9,
            'monotonic_before_ns': mono, 'monotonic_after_ns': mono + width,
            'counter_samples': [counters(success, fail, **phases), counters(success, fail, **phases)]}


class SuspendClock(unittest.TestCase):
    def setUp(self):
        # Synthetic Linux clock controls also run on Python builds without these APIs.
        clock_id = patch.object(CLOCK['time'], 'CLOCK_MONOTONIC',
                                getattr(CLOCK['time'], 'CLOCK_MONOTONIC', 1), create=True)
        clock_id.start()
        self.addCleanup(clock_id.stop)

    def compare(self, start, end):
        return CLOCK['compare'](start, end, 7, 7)

    def test_recorded_success_zero_tiny_and_historical_gaps(self):
        for gap in (0, 1, 917_536_129, 995_104_126):
            with self.subTest(gap=gap):
                result = self.compare(pair(), pair(boot=100_000_000_000+gap, success=1))
                self.assertTrue(result.get('invalid', False), result)
                self.assertTrue(result['event_recorded'])
                self.assertEqual(result['reason'], 'kernel suspend request recorded (success)')
                self.assertNotIn('hardware sleep', result['reason'])
                self.assertEqual(result['counters']['deltas']['success'], 1)
                self.assertEqual(result['command_exit_code'], 7)

    def test_failed_request_is_not_a_success_or_hardware_sleep(self):
        result = self.compare(pair(), pair(fail=1))
        self.assertTrue(result['invalid'])
        self.assertEqual(result['reason'], 'kernel suspend request recorded (failure)')
        self.assertEqual(result['counters']['deltas'], {'success': 0, 'fail': 1})

    def test_phase_delta_without_completion_is_retained(self):
        result = self.compare(pair(failed_freeze=0), pair(failed_freeze=1))
        self.assertTrue(result['event_recorded'])
        self.assertTrue(result['counters']['boundary_ambiguous'])
        self.assertIn('failed phase', result['reason'])
        self.assertEqual(result['counters']['deltas']['fail'], 0)
        self.assertEqual(result['counters']['phase_deltas'], {'failed_freeze': 1})

    def test_stable_counters_zero_inside_measured_interval_passes(self):
        for gap in (0, 2, -2):
            result = self.compare(pair(width=100), pair(boot=100_000_001_000+gap, mono=90_000_001_000, width=100))
            self.assertFalse(result['invalid'], result)
            self.assertFalse(result['event_recorded'])
            self.assertEqual(result['status'], 'available')
        result = self.compare(pair(), pair(boot=10_100_000_000_000, mono=10_090_000_000_000))
        self.assertFalse(result['invalid'], result)

    def test_precise_positive_and_negative_gap_is_uncertain_not_success(self):
        for gap in (917_536_129, 995_104_126, -100_000):
            result = self.compare(pair(), pair(boot=100_000_000_000+gap))
            self.assertTrue(result['invalid'])
            self.assertEqual(result['clock']['status'], 'uncertain')
            self.assertFalse(result['event_recorded'])
            self.assertEqual(result['reason'], 'suspend check uncertain')

    def test_exact_nanoseconds_at_large_uptime_and_quantization_boundary(self):
        base = 2**60
        for gap, invalid in ((4, False), (5, True), (-4, False), (-5, True)):
            result = self.compare(pair(boot=base, mono=base), pair(boot=base+gap, mono=base))
            self.assertEqual(result['invalid'], invalid, result)
            self.assertEqual(result['clock']['gap_twice_ns'], 2*gap)

    def test_counter_missing_reset_partial_and_boot_identity_fail_closed(self):
        mutations = []
        absent = pair(); absent.pop('counter_samples'); mutations.append(absent)
        reset = pair(); reset['counter_samples'][-1]['values']['success'] = -1; mutations.append(reset)
        partial = pair(); partial['counter_samples'][-1]['values'].pop('fail'); mutations.append(partial)
        unreadable = pair(); unreadable['counter_samples'][-1] = {'status': 'unavailable', 'reason': 'denied'}; mutations.append(unreadable)
        for boot in ('', 'bad', None, '87654321-1234-1234-1234-123456789abc'):
            changed = pair(); changed['counter_samples'][-1]['boot_id_after'] = boot; mutations.append(changed)
        for end in mutations:
            with self.subTest(end=end):
                result = self.compare(pair(), end)
                self.assertTrue(result['invalid'], result)
                self.assertEqual(result['reason'], 'suspend check uncertain')
        result = self.compare(pair(success=2), pair(success=1))
        self.assertTrue(result['invalid'])
        for missing in ('', None, 'malformed'):
            start, end = pair(), pair()
            for row in start['counter_samples']+end['counter_samples']:
                row['boot_id_before'] = row['boot_id_after'] = missing
            self.assertTrue(self.compare(start, end)['invalid'])

    def test_malformed_sequences_counter_order_and_phase_values_fail_closed(self):
        for rows in (None, [], [counters()], [None, counters()], [counters()]*12):
            end = pair(); end['counter_samples'] = rows
            self.assertTrue(self.compare(pair(), end)['invalid'])
        for field, value in (('monotonic_before_ns', -1), ('monotonic_after_ns', float('nan'))):
            end = pair(); end['counter_samples'][0][field] = value
            self.assertTrue(self.compare(pair(), end)['invalid'])
        for field in ('success', 'fail', 'failed_freeze'):
            for value in (True, 2**32, -1, 1.5):
                start = pair(); start['counter_samples'][0]['values'][field] = value
                self.assertTrue(self.compare(start, pair())['invalid'])
        end = pair(); end['system'] = 'Darwin'
        self.assertTrue(self.compare(pair(), end)['invalid'])

    def test_partial_intermediate_read_does_not_erase_prior_field_observation(self):
        for field in ('success', 'fail', 'failed_freeze'):
            start, end = pair(failed_freeze=0), pair(failed_freeze=1)
            if field != 'failed_freeze':
                end['counter_samples'][-1]['values'][field] = 1
            start['counter_samples'][-1]['values'].pop(field)
            end['counter_samples'][0]['values'].pop(field)
            result = self.compare(start, end)
            self.assertTrue(result['event_recorded'], (field, result))
            self.assertTrue(result['invalid'])
            if field == 'failed_freeze':
                self.assertIn('failed phase', result['reason'])
            else:
                self.assertEqual(result['counters']['status'], 'uncertain')
                self.assertEqual(result['counters']['deltas'][field], 1)

    def test_optional_diagnostics_absent_do_not_disable_core_evidence(self):
        result = self.compare(pair(), pair(success=1))
        self.assertTrue(result['event_recorded'])
        self.assertFalse(self.compare(pair(), pair())['invalid'])

    def test_clock_capability_and_errors_do_not_hide_counter_event(self):
        for status in ('unavailable', 'error', 'uncertain'):
            end = pair(success=1)
            end.update(status=status, reason='synthetic missing clock')
            end.pop('boottime_ns')
            result = self.compare(pair(), end)
            self.assertTrue(result['event_recorded'])
            self.assertTrue(result['invalid'])
            self.assertEqual(result['reason'], 'kernel suspend request recorded (success)')
            self.assertIsNone(result['gap_seconds'])
        end = pair(); end.update(status='unavailable')
        self.assertTrue(self.compare(pair(), end)['invalid'])

    def test_invalid_integer_order_and_wide_clock_bracket(self):
        for field, value in (('boottime_ns', float('nan')), ('boottime_ns', True),
                             ('monotonic_after_ns', 1), ('monotonic_before_ns', -1)):
            end = pair(); end[field] = value
            self.assertTrue(self.compare(pair(), end)['invalid'])
        end = pair(width=40_000_000)
        result = self.compare(pair(), end)
        self.assertTrue(result['invalid'])
        self.assertEqual(result['clock']['status'], 'uncertain')
        end = pair(mono=1)
        self.assertTrue(self.compare(pair(), end)['invalid'])

    def test_non_linux_poisoned_files_and_clocks_never_called(self):
        with patch.object(Path, 'open', side_effect=AssertionError('Linux read')), \
             patch.object(CLOCK['time'], 'clock_gettime_ns', side_effect=AssertionError('Linux clock'), create=True), \
             patch.object(CLOCK['time'], 'monotonic_ns', side_effect=AssertionError('clock')):
            for system in ('Darwin', 'Windows'):
                sample = CLOCK['sample'](system)
                result = self.compare(sample, sample)
                self.assertEqual(result['status'], 'unavailable')
                self.assertFalse(result['invalid'])
                self.assertEqual(result['coverage'], 'unavailable')

    def test_linux_sample_uses_exact_clock_ids_and_outer_counter_reads(self):
        globals_ = CLOCK['sample'].__globals__
        order = []
        def counter():
            order.append('counter')
            return counters()
        def clock(clock_id):
            order.append(clock_id)
            return 100 if clock_id == 1 else 110
        with patch.dict(globals_, {'read_counters': counter}), \
             patch.object(CLOCK['time'], 'CLOCK_MONOTONIC', 1, create=True), \
             patch.object(CLOCK['time'], 'CLOCK_BOOTTIME', 7, create=True), \
             patch.object(CLOCK['time'], 'clock_gettime_ns', side_effect=clock, create=True):
            observed = CLOCK['sample']('Linux')
        self.assertEqual(order, ['counter', 1, 7, 1, 'counter'])
        self.assertEqual(observed['status'], 'available')
        self.assertEqual(observed['source'], 'linux-kernel-read-only')
        self.assertEqual(observed['boottime_ns'], 110)

    def test_missing_boottime_does_not_skip_linux_counter_reads(self):
        globals_ = CLOCK['sample'].__globals__
        with patch.dict(globals_, {'read_counters': lambda: counters(success=1)}), \
             patch.object(CLOCK['time'], 'CLOCK_BOOTTIME', None, create=True):
            end = CLOCK['sample']('Linux')
        result = self.compare(pair(), end)
        self.assertTrue(result['event_recorded'])
        self.assertEqual(result['clock']['status'], 'unavailable')

    def test_every_retry_boundary_retains_events_and_boot_anomalies(self):
        globals_ = CLOCK['sample'].__globals__
        # First four brackets too wide; fifth narrow. Every outer boundary matters.
        times = [n for i in range(4) for n in (100_000_000_000, 110_000_000_000, 100_040_000_000)]
        times += [101_000_000_000, 111_000_000_000, 101_000_000_000]
        for boundary in range(10):
            for anomaly in ('success', 'boot', 'reset', 'phase'):
                rows = [counters(failed_freeze=0) for _ in range(10)]
                if anomaly == 'success':
                    for row in rows[boundary:]: row['values']['success'] = 1
                elif anomaly == 'phase':
                    for row in rows[boundary:]: row['values']['failed_freeze'] = 1
                elif anomaly == 'boot': rows[boundary]['boot_id_after'] = 'bad'
                else: rows[boundary]['values']['fail'] = -1
                with self.subTest(boundary=boundary, anomaly=anomaly), \
                     patch.dict(globals_, {'read_counters': unittest.mock.Mock(side_effect=rows)}), \
                     patch.object(CLOCK['time'], 'CLOCK_BOOTTIME', 7, create=True), \
                     patch.object(CLOCK['time'], 'clock_gettime_ns', side_effect=times, create=True):
                    end = CLOCK['sample']('Linux')
                self.assertEqual(len(end['counter_samples']), 10)
                self.assertEqual(end['attempts'], 5)
                self.assertTrue(self.compare(pair(failed_freeze=0), end)['invalid'])

    def test_clock_retry_without_event_preserves_good_observation(self):
        globals_ = CLOCK['sample'].__globals__
        with patch.dict(globals_, {'read_counters': lambda: counters()}), \
             patch.object(CLOCK['time'], 'CLOCK_BOOTTIME', 7, create=True), \
             patch.object(CLOCK['time'], 'clock_gettime_ns', side_effect=[100, 110, 40_000_100, 50_000_100, 50_000_110, 50_000_100], create=True):
            end = CLOCK['sample']('Linux')
        self.assertEqual(end['attempts'], 2)
        self.assertEqual(len(end['counter_samples']), 4)
        self.assertFalse(self.compare(pair(boot=110, mono=100), end)['invalid'])

    def test_all_wide_attempts_and_clock_exception_retain_counter_event(self):
        globals_ = CLOCK['sample'].__globals__
        for reads in ([100, 110, 40_000_100]*5, OSError('synthetic clock failure')):
            with patch.dict(globals_, {'read_counters': lambda: counters(success=1)}), \
                 patch.object(CLOCK['time'], 'CLOCK_BOOTTIME', 7, create=True), \
                 patch.object(CLOCK['time'], 'clock_gettime_ns', side_effect=reads, create=True):
                end = CLOCK['sample']('Linux')
            self.assertTrue(self.compare(pair(), end)['event_recorded'])

    def test_reader_boot_swap_and_unreadable_core_preserve_evidence(self):
        globals_ = CLOCK['read_counters'].__globals__
        def read(path):
            if path.name == 'boot_id':
                return next(boots)
            if path.name == 'success': return '1'
            if path.name == 'fail': raise PermissionError('synthetic denied')
            raise FileNotFoundError('optional phase absent')
        boots = iter([BOOT, '87654321-1234-1234-1234-123456789abc'])
        with patch.dict(globals_, {'read_text': read}):
            row = CLOCK['read_counters']()
        self.assertEqual(row['status'], 'uncertain')
        self.assertEqual(row['values']['success'], 1)
        self.assertNotEqual(row['boot_id_before'], row['boot_id_after'])
        self.assertTrue(row['errors'])
        self.assertTrue(row['diagnostic_errors'])

    def test_bounded_kernel_file_parsing_and_boot_validation(self):
        with tempfile.TemporaryDirectory(prefix='suspend-counters-') as d:
            root = Path(d)
            for name, value in {'boot_id': BOOT, 'success': '2', 'fail': '0'}.items():
                (root/name).write_text(value+'\n')
            read = CLOCK['read_counters']
            result = read(root, root/'boot_id')
            self.assertEqual(result['status'], 'available')
            self.assertEqual(result['values'], {'success': 2, 'fail': 0})
            for name, value in [('success', '1'*1000), ('success', '-1'), ('success', 'true'),
                                ('boot_id', ''), ('boot_id', 'not-a-uuid')]:
                (root/name).write_text(value)
                self.assertNotEqual(read(root, root/'boot_id')['status'], 'available')
                (root/name).write_text('2' if name == 'success' else BOOT)
            (root/'fail').unlink()
            self.assertNotEqual(read(root, root/'boot_id')['status'], 'available')


if __name__ == '__main__':
    unittest.main()
