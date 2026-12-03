"""Stdlib suspend-clock controls: no real suspend, backend or timer sleeps."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

CLOCK = runpy.run_path(str(Path(__file__).resolve().parents[1]/'scripts/suspend_clock.py'))


def pair(boot, mono):
    return {'status': 'available', 'boottime_seconds': boot, 'monotonic_seconds': mono, 'uncertainty_seconds': 0.}


class SuspendClock(unittest.TestCase):
    def test_elapsed_time_is_not_suspend_and_tolerance_is_strict(self):
        compare = CLOCK['compare']
        start = pair(100., 90.)
        self.assertFalse(compare(start, pair(10100., 10090.))['suspended'])
        self.assertFalse(compare(start, pair(101., 90.))['suspended'])
        self.assertTrue(compare(start, pair(101.01, 90.))['suspended'])
        self.assertFalse(compare(start, pair(99.999, 90.))['suspended'])

    def test_non_linux_does_not_attempt_a_clock_read(self):
        with patch.object(CLOCK['time'], 'clock_gettime', side_effect=AssertionError('must not probe'), create=True):
            sample = CLOCK['sample']('Darwin')
        self.assertEqual(sample['status'], 'unavailable')
        result = CLOCK['compare'](sample, sample, 77, 77)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(result['gap_seconds'])
        self.assertFalse(result['suspended'])
        self.assertEqual(result['command_exit_code'], 77)

    @unittest.skipUnless(hasattr(CLOCK['time'], 'CLOCK_BOOTTIME'), 'Linux BOOTTIME not available')
    def test_linux_uses_the_two_required_clock_ids(self):
        time = CLOCK['time']
        with patch.object(time, 'clock_gettime', side_effect=[100., 123., 100.]) as read:
            result = CLOCK['sample']('Linux')
        self.assertEqual(result['boottime_seconds'], 123.)
        self.assertEqual(result['monotonic_seconds'], 100.)
        self.assertEqual(result['uncertainty_seconds'], 0.)
        self.assertEqual(result['attempts'], 1)
        self.assertEqual([call.args[0] for call in read.call_args_list],
                         [time.CLOCK_MONOTONIC, time.CLOCK_BOOTTIME, time.CLOCK_MONOTONIC])

    @unittest.skipUnless(hasattr(CLOCK['time'], 'CLOCK_BOOTTIME'), 'Linux BOOTTIME not available')
    def test_delay_at_start_does_not_invent_suspend(self):
        time = CLOCK['time']
        now, delay = [100.], [2.]
        def read(clock):
            value = now[0]
            if clock == time.CLOCK_BOOTTIME:
                now[0] += delay[0]
                delay[0] = 0.
            return value
        with patch.object(time, 'clock_gettime', side_effect=read):
            start = CLOCK['sample']('Linux')
            now[0] = 200.
            end = CLOCK['sample']('Linux')
        result = CLOCK['compare'](start, end)
        self.assertFalse(result['suspended'], result)
        self.assertEqual(result['status'], 'available')

    @unittest.skipUnless(hasattr(CLOCK['time'], 'CLOCK_BOOTTIME'), 'Linux BOOTTIME not available')
    def test_delay_at_end_does_not_hide_a_real_gap(self):
        time = CLOCK['time']
        now, offset, delay = [100.], [0.], [0.]
        def read(clock):
            value = now[0] + (offset[0] if clock == time.CLOCK_BOOTTIME else 0.)
            if clock == time.CLOCK_BOOTTIME:
                now[0] += delay[0]
                delay[0] = 0.
            return value
        with patch.object(time, 'clock_gettime', side_effect=read):
            start = CLOCK['sample']('Linux')
            now[0], offset[0], delay[0] = 200., 5., 6.
            end = CLOCK['sample']('Linux')
        result = CLOCK['compare'](start, end)
        self.assertTrue(result['suspended'] or result['status'] == 'uncertain', result)

    @unittest.skipUnless(hasattr(CLOCK['time'], 'CLOCK_BOOTTIME'), 'Linux BOOTTIME not available')
    def test_repeated_unbounded_read_delays_are_explicitly_uncertain(self):
        time = CLOCK['time']
        now = [100.]
        def read(clock):
            value = now[0]
            if clock == time.CLOCK_BOOTTIME: now[0] += 4.
            return value
        with patch.object(time, 'clock_gettime', side_effect=read) as reads:
            sample = CLOCK['sample']('Linux')
        self.assertEqual(sample['status'], 'uncertain', sample)
        self.assertEqual(sample['attempts'], 5)
        self.assertEqual(reads.call_count, 15)
        self.assertEqual(sample['uncertainty_seconds'], 2.)
        result = CLOCK['compare'](pair(100., 100.), sample)
        self.assertTrue(result['invalid'])
        self.assertFalse(result['suspended'])
        self.assertEqual(result['reason'], 'suspend check uncertain')

    def test_threshold_straddling_uncertainty_is_not_a_silent_pass(self):
        start, end = pair(100., 100.), pair(201.005, 200.)
        start['uncertainty_seconds'] = end['uncertainty_seconds'] = .009
        result = CLOCK['compare'](start, end)
        self.assertEqual(result['status'], 'uncertain')
        self.assertTrue(result['invalid'])
        self.assertFalse(result['suspended'])
        self.assertLess(result['gap_lower_bound_seconds'], 1.)
        self.assertGreater(result['gap_upper_bound_seconds'], 1.)

    def test_observation_error_is_not_reported_as_no_suspend(self):
        result = CLOCK['compare'](pair(100., 90.), {'status': 'error', 'reason': 'read failed'})
        self.assertEqual(result['status'], 'error')
        self.assertTrue(result['invalid'])
        self.assertFalse(result['suspended'], 'do not invent a host suspend when evidence failed')


if __name__ == '__main__':
    unittest.main()
