"""Owned fake-native barriers: pause revokes admission, not an invoked effect."""
import threading
import unittest
from test_coordination_engine import open_gates
from unittest import mock
from test_coordination_service import StoreError
import test_requested_finish_permission as fixture


class RequestedFinishRaces(unittest.TestCase):
    def setUp(self):
        self.case = fixture.RequestedFinishPermission(); self.case.setUp()
        self.engine = self.case.engine
        registered = self.case.requested()
        self.sent = self.case.notice(registered)

    def test_pause_before_claim_does_not_submit(self):
        self.case.pause()
        self.assertIsNone(self.engine.claim_one('r1'))
        self.assertFalse(self.case.effects())

    def test_pause_after_claim_before_final_cut_prevents_submission(self):
        claim = self.engine.claim_one('r1')
        self.assertIsNotNone(claim)
        paused = self.case.pause()
        self.assertEqual(paused['outstanding_count'],1)  # claimed, not a cancellation acknowledgement
        self.engine.execute_claim(claim)
        self.assertFalse(self.case.effects())
        self.assertFalse(self.engine.launch_notices.requested_pairs)

    def test_uncertain_pause_also_revokes_without_replaying(self):
        with mock.patch.object(self.engine.store,'apply',side_effect=StoreError('durability_unconfirmed','owned injected pause uncertainty')):
            with self.assertRaises(StoreError): self.case.pause()
        self.assertFalse(self.engine.launch_notices.requested_pairs)
        self.assertIsNone(self.engine.claim_one('r1'))
        self.assertFalse(self.case.effects())

    def test_replaced_writer_step_persistence_fences_before_native(self):
        claim = self.engine.claim_one('r1')
        with mock.patch.object(self.engine.store,'apply',side_effect=StoreError('no_grant','owned injected replaced writer')):
            with self.assertRaises(StoreError): self.engine.execute_claim(claim)
        self.assertFalse(self.engine.launch_notices.requested_pairs)
        self.assertFalse(self.case.effects())

    def test_pause_after_native_entry_reports_outstanding_and_allows_later_ack(self):
        entered,release = threading.Event(),threading.Event()
        calls,errors = [],[]
        def native(target,operation,args,deadline_ms):
            calls.append((target,operation))
            entered.set()
            if not release.wait(2): raise AssertionError('owned native barrier not released')
            return {'outcome':'accepted','data':{'receipt':{'stage':'admitted'}}}
        self.engine.invoke = native
        def worker():
            try: self.engine.dispatch_one('r1')
            except BaseException as error: errors.append(error)
        thread = threading.Thread(target=worker)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            paused = self.case.pause()
            self.assertEqual(paused['outstanding_count'],1)
            self.assertEqual(len(calls),1)  # already invoked; pause cannot retract it
            self.assertFalse(self.engine.launch_notices.requested_pairs)
        finally:
            release.set(); thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors,errors)
        self.assertEqual(self.engine.get(self.sent['delivery'])['state'],'accepted')
        self.engine.dispatch_one('r1')
        self.assertEqual(len(calls),1)  # never replay the acknowledged effect
        self.assertFalse(open_gates(self.engine))


if __name__=='__main__': unittest.main()
