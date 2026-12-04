"""An explicit owner click can retry only a proved pre-dispatch refusal; no automatic/native replay."""
import copy
import unittest
from test_restore_elsewhere_actions import ElsewhereActions
from test_restore_elsewhere import live
from agent_restore import PREFIX
from vqro_ext import VqroError


class ExplicitRetry(ElsewhereActions):
    def setUp(self):
        super().setUp()
        self.block()
        self.native, self.admitted = [], []
        self.policy.rekey_memberships = lambda: None
        self.policy.coordination_ready = lambda: True
        self.policy.unpause_restored = lambda args: self.admitted.append(copy.deepcopy(args)) or {'state': 'unpaused'}
        self.policy.restore_view = self.resume

    def resume(self, view, rec, version, binding, plan, reserved, selected=False, retry_token=None):
        self.assertTrue(selected)
        self.assertTrue(retry_token)
        self.native.append((view, copy.deepcopy(rec), retry_token))
        updated = dict(rec, resource='new', host='new-host')
        self.ext.apply([{'op': 'set', 'key': PREFIX + view, 'expect': version, 'value': updated}], 'fake exact native confirmation')
        self.attempts.put(view, {'epoch': self.ext.epoch, 'source': rec['resource'], 'resource': 'new',
                                 'state': 'resumed', 'session': rec['session']['id']})

    def ended(self):
        self.other['state'] = 'finished'

    def test_one_owner_click_retries_once_then_existing_fenced_unpause(self):
        self.ended()
        result = self.policy.unpause({'view': self.view})
        self.assertEqual(result['state'], 'unpaused')
        self.assertEqual(len(self.native), 1)
        self.assertEqual(len(self.admitted), 1)
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)
        self.assertEqual(len(self.admitted), 2)

    def test_accepted_stop_live_unavailable_or_missing_is_not_end_proof(self):
        for state in ('live', 'unavailable', 'missing'):
            with self.subTest(state=state):
                self.setUp()
                if state == 'unavailable': self.other['available'] = False
                if state == 'missing': self.ext.resources.pop('other')
                with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                self.assertFalse(self.native)
                self.assertFalse(self.admitted)

    def test_disappeared_agent_can_use_known_owned_host_positive_end(self):
        self.ext.resources.pop('other')
        self.ext.resources['host-other']['state'] = 'finished'
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)
        self.assertEqual(len(self.admitted), 1)

    def test_remote_host_not_owning_lifecycle_never_proves_native_end(self):
        marker = self.attempts.get(self.view)
        marker['targets']['other']['owns_lifecycle'] = False
        self.attempts.put(self.view, marker)
        self.ext.resources.pop('other'); self.ext.resources['host-other']['state'] = 'finished'
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)

    def test_remote_endpoint_finished_is_not_native_end_without_reported_lifecycle_end(self):
        marker = self.attempts.get(self.view)
        marker['targets']['other']['owns_lifecycle'] = False
        self.attempts.put(self.view, marker)
        self.other['state'] = 'finished'
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)
        self.other['data']['agent']['lifecycle'] = 'ended'
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)
        self.assertEqual(len(self.admitted), 1)

    def test_unknown_native_outcome_is_not_retried_on_new_click_or_new_epoch(self):
        self.ended()
        def unknown(view, rec, version, binding, plan, reserved, selected=False, retry_token=None):
            self.native.append(view)
            marker = self.attempts.get(view)
            self.attempts.put(view, dict(marker, state='retry_dispatched', retry_token=retry_token))
        self.policy.restore_view = unknown
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)
        self.assertFalse(self.admitted)
        self.ext.epoch = 'next-core'
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)

    def test_new_live_writer_or_changed_record_prevents_retry(self):
        self.ended(); self.ext.resources['another'] = live('another')
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.ext.resources.pop('another')
        self.ext.apply([{'op': 'set', 'key': PREFIX + self.view,
                         'value': dict(self.record, cwd='/changed')}], 'human changed record')
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)

    def test_newly_seen_writer_is_remembered_until_positive_end_not_disappearance(self):
        self.ended()
        another = live('another')
        self.ext.resources['another'] = another
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertIn('another', self.attempts.get(self.view)['refusal']['resources'])
        self.ext.resources.pop('another')
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)
        another['state'] = 'finished'; self.ext.resources['another'] = another
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)
        self.assertEqual(len(self.admitted), 1)

    def test_unready_coordination_never_starts_native_resume(self):
        self.ended(); self.policy.coordination_ready = lambda: False
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)
        self.assertFalse(self.admitted)

    def test_unknown_ready_write_does_not_dispatch_but_fresh_next_click_can(self):
        self.ended()
        put = self.attempts.put_many
        def lost(values):
            put(values)
            raise VqroError('metadata committed; ACK lost', 'indeterminate')
        self.attempts.put_many = lost
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)
        self.attempts.put_many = put
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)
        self.assertEqual(len(self.admitted), 1)

    def test_final_ready_read_epoch_record_or_claim_change_stays_before_native_dispatch(self):
        for mutation in ('epoch', 'record', 'claim'):
            with self.subTest(mutation=mutation):
                self.setUp(); self.ended()
                refresh = self.attempts.refresh
                changed = [False]
                def late(key):
                    value = refresh(key)
                    if key == self.view and (value or {}).get('state') == 'retry_ready' and not changed[0]:
                        changed[0] = True
                        if mutation == 'epoch': self.ext.epoch = 'new-core'
                        if mutation == 'record':
                            self.ext.apply([{'op': 'set', 'key': PREFIX+self.view,
                                'value': dict(self.record, title='newer at final read')}], 'human changed record')
                        if mutation == 'claim': self.attempts.put(self.view, dict(value, state='unknown'))
                    return refresh(key)
                self.attempts.refresh = late
                with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                self.assertFalse(self.native)
                self.assertFalse(self.admitted)

    def test_identity_only_observer_cannot_use_retry_to_gain_unpause_authority(self):
        from identity_restore import marked_record
        self.ended()
        # Any integration marker chooses negative authority, including an unknown version.
        record = dict(self.record, integration={'v': 999})
        self.assertTrue(marked_record(record))
        self.ext.apply([{'op': 'set', 'key': PREFIX+self.view, 'value': record}], 'identity-only record')
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)
        self.assertFalse(self.admitted)

    def test_epoch_change_at_ready_ack_never_dispatches_or_admits(self):
        self.ended()
        put = self.attempts.put_many
        def changed(values):
            put(values)
            self.ext.epoch = 'new-core'
        self.attempts.put_many = changed
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)
        self.assertFalse(self.admitted)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ExplicitRetry(name) for name in ExplicitRetry.__dict__ if name.startswith('test_'))


if __name__ == '__main__': unittest.main()
