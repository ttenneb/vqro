"""Admission is not delivery: exact receipt evidence after the one public send."""
from collections import Counter
from threading import Condition
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pi_provider_e2e import E2E


class DeliveryEvidence(unittest.TestCase):
    def setUp(self):
        self.test = E2E.__new__(E2E)
        self.test.log = []
        self.observer = SimpleNamespace(cv=Condition(), counts=Counter())

    def test_recorded_reply_waits_for_exact_later_evidence_including_racing_event(self):
        def lookup(*args, **kwargs):
            if self.test.invoke.call_count == 1:
                self.observer.counts['agent-r2'] += 1  # event races this read-only lookup's reply
                return {'data': {'delivery': 'd1', 'stage': 'recorded'}}
            return {'data': {'delivery': 'd1', 'stage': 'admitted'}}
        self.test.invoke = Mock(side_effect=lookup)
        receipt = self.test.wait_delivery_receipt(self.observer, 'r2', 'd1')
        self.assertEqual(receipt['stage'], 'admitted')
        self.assertEqual(self.test.invoke.call_count, 2)
        for call in self.test.invoke.call_args_list:
            self.assertEqual(call.args, ('r2', 'receipt', {'v': 0, 'delivery': 'd1'}))
            self.assertEqual(call.kwargs, {'outcome': 'observed'})

    def test_recorded_without_later_event_is_not_delivery(self):
        self.test.invoke = Mock(return_value={'data': {'delivery': 'd1', 'stage': 'recorded'}})
        with patch.object(self.observer.cv, 'wait_for', return_value=False), self.assertRaises(AssertionError):
            self.test.wait_delivery_receipt(self.observer, 'r2', 'd1')
        self.assertEqual(self.test.log, [])

    def test_continuous_unrelated_events_cannot_extend_the_observation_deadline(self):
        def lookup(*args, **kwargs):
            self.observer.counts['other-view'] += 1
            return {'data': {'delivery': 'd1', 'stage': 'recorded'}}
        self.test.invoke = Mock(side_effect=lookup)
        with patch('pi_provider_e2e.time.monotonic', side_effect=[0, 16]), self.assertRaises(AssertionError):
            self.test.wait_delivery_receipt(self.observer, 'r2', 'd1')
        self.assertEqual(self.test.invoke.call_count, 1)

    def test_other_delivery_cannot_satisfy_the_probe(self):
        self.test.invoke = Mock(return_value={'data': {'delivery': 'other', 'stage': 'inserted'}})
        with self.assertRaises(AssertionError):
            self.test.wait_delivery_receipt(self.observer, 'r2', 'd1')
        self.assertEqual(self.test.log, [])

    def test_queued_is_only_an_explicit_intermediate_boundary_witness(self):
        self.test.invoke = Mock(return_value={'data': {'delivery': 'd1', 'stage': 'queued'}})
        with patch.object(self.observer.cv, 'wait_for', return_value=False), self.assertRaises(AssertionError):
            self.test.wait_delivery_receipt(self.observer, 'r2', 'd1')
        receipt = self.test.wait_delivery_receipt(self.observer, 'r2', 'd1', ('queued', 'admitted', 'inserted'))
        self.assertEqual(receipt['stage'], 'queued')

    def test_other_operations_still_require_their_original_accepted_outcome(self):
        self.test.call = Mock(return_value={'outcome': 'dispatched'})
        with self.assertRaises(AssertionError):
            self.test.invoke('r2', 'abort')


if __name__ == '__main__':
    unittest.main()
