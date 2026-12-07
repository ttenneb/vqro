"""Development-only e2e oracle controls; not part of installed performance-policy tests."""
import copy
import unittest
from unittest.mock import Mock

import e2e_testing_perf as contract
from test_testing_perf import measured, perf, shared


class SlowControlOracleTests(unittest.TestCase):
    """Test the independent e2e oracle using real ranking, deterministic samples."""
    ident = "compare/interaction/ctl-inspect/timing/1/reply"

    def receipt(self, noise=False):
        limits = copy.deepcopy(perf.DEFAULTS)
        limits['noise_ms'] = 150
        baseline = {'rows': [measured('interaction/ctl-inspect/timing/1/reply', [1, 2, 1, 2, 1]),
                             measured('startup/core', [250, 260, 270, 280, 350])]}
        candidate = {'rows': [measured('interaction/ctl-inspect/timing/1/reply', [201, 202, 203, 204, 205]),
                              measured('startup/core', [300, 900, 900, 900, 4600] if noise else [270]*5)]}
        for section in (baseline, candidate):
            perf.absolute_rows(section['rows'], limits, 10)
        return self.rank({'rows': perf.evaluate(baseline, candidate, limits, 10),
                          'baseline': baseline, 'candidate': candidate})

    def rank(self, receipt):
        receipt['verdict'] = perf.verdict(receipt['rows'])
        receipt['counts'] = {status: sum(row.get('status') == status for row in receipt['rows'])
                             for status in perf.STATUSES}
        return receipt

    def check(self, receipt, code=None):
        checks = contract.Checks()
        process = Mock(returncode=shared.EXIT_CODES[receipt['verdict']] if code is None else code)
        contract.assert_slow_warning(checks, process, receipt)
        return [row for row in checks.results if not row['ok']]

    def test_warning_is_accepted_in_quiet_and_unrelated_noise_runs(self):
        for noise, verdict in ((False, 'pass'), (True, 'unverified')):
            receipt = self.receipt(noise)
            self.assertEqual(receipt['verdict'], verdict)
            self.assertEqual(next(row for row in receipt['rows'] if row['id'] == self.ident)['status'], 'warn')
            self.assertFalse(self.check(receipt))

    def test_unrelated_warning_is_still_warning_only(self):
        receipt = self.receipt(True)
        receipt['rows'].append(shared.row('compare', 'idle/events', 'warn', 'over configured/default ceiling'))
        self.rank(receipt)
        self.assertFalse(self.check(receipt))

    def test_injected_row_must_warn_and_report_relative_slowdown(self):
        for status in ('pass', 'fail', 'unverified'):
            receipt = self.receipt(True)
            target = next(row for row in receipt['rows'] if row['id'] == self.ident)
            target['status'] = status
            target['evidence'] = "can't tell (noise): spreads overlap"
            self.assertTrue(self.check(self.rank(receipt)))
        receipt = self.receipt()
        next(row for row in receipt['rows'] if row['id'] == self.ident)['evidence'] = 'absolute ceiling only'
        self.assertTrue(self.check(receipt))
        receipt = self.receipt()
        receipt['rows'] = [row for row in receipt['rows'] if row['id'] != self.ident]
        self.assertTrue(self.check(self.rank(receipt)))
        receipt = self.receipt()
        target = next(row for row in receipt['rows'] if row['id'] == self.ident)
        receipt['rows'].append(copy.deepcopy(target))
        self.assertTrue(self.check(self.rank(receipt)))

    def test_bad_status_anywhere_or_non_noise_unverified_is_rejected_and_named(self):
        for section in ('rows', 'baseline', 'candidate'):
            for status in ('fail', 'error', 'skip', 'unknown', None, 'unverified'):
                receipt = self.receipt()
                item = shared.row('measure', 'unrelated', 'pass', 'measurement unavailable')
                item['status'] = status
                rows = receipt['rows'] if section == 'rows' else receipt[section]['rows']
                rows.append(item)
                failures = self.check(self.rank(receipt))
                self.assertTrue(any('measure/unrelated' in row['check'] for row in failures), failures)
        for evidence in ('unavailable', None, 123):
            receipt = self.receipt(True)
            noise = next(row for row in receipt['rows'] if row['status'] == 'unverified')
            noise['evidence'] = evidence
            self.assertTrue(self.check(receipt))
        receipt = self.receipt(True)
        noise = next(row for row in receipt['rows'] if row['status'] == 'unverified')
        noise['id'] = ''
        self.assertTrue(self.check(receipt))

    def test_quiet_verdict_and_exit_remain_pass_and_noise_remains_unverified(self):
        quiet = self.receipt()
        quiet['verdict'] = 'unverified'
        self.assertTrue(self.check(quiet))
        noisy = self.receipt(True)
        noisy['verdict'] = 'pass'
        self.assertTrue(self.check(noisy))
        for code in (1, 2, 77):
            self.assertTrue(self.check(self.receipt(), code=code))
        for code in (0, 1, 2):
            self.assertTrue(self.check(self.receipt(True), code=code))


if __name__ == '__main__':
    unittest.main()
