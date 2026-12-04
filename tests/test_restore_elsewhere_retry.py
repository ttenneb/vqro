"""An explicit owner click can retry only a proved pre-dispatch refusal; no automatic/native replay."""
import copy
import unittest
from test_restore_elsewhere_actions import ElsewhereActions
from test_restore_elsewhere import live
from agent_restore import PREFIX
from vqro_ext import VqroError


class ExplicitRetry(ElsewhereActions):
    def setUp(self, owned_host=False, declaration=...):
        super().setUp()
        if owned_host:
            self.configure_owned_host()
        if declaration is not Ellipsis:
            if declaration is None: self.other['data']['agent'].pop('host', None)
            else: self.other['data']['agent']['host'] = copy.deepcopy(declaration)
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
        self.other['data']['agent']['lifecycle'] = 'ended'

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

    def configure_owned_host(self):
        self.other['data']['agent']['host'] = {'id': 'native-host', 'provider': 'remote', 'instance': 'provider-instance',
            'incarnation': 'host-incarnation', 'kind': 'terminal', 'resource': 'host-other', 'owns_lifecycle': True}
        self.ext.resources['host-other'].update(provider='remote', instance='provider-instance',
            incarnation='host-incarnation', backend_ref='native-host')

    def declare_owned_host(self):
        self.setUp(owned_host=True)  # a new fixture declares/binds before its FIRST card capture

    def test_disappeared_agent_can_use_known_owned_host_positive_end(self):
        self.declare_owned_host()
        self.ext.resources.pop('other')
        self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'})
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1)
        self.assertEqual(len(self.admitted), 1)

    def test_end_from_different_host_incarnation_never_qualifies(self):
        self.declare_owned_host()
        self.ext.resources.pop('other')
        self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'}, incarnation='different')
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)
        self.assertFalse(self.admitted)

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

    def test_omitted_malformed_false_or_unbound_ownership_cannot_use_host_end(self):
        for declaration in (None, {}, {'owns_lifecycle': False}, {'owns_lifecycle': 'true'},
                            {'owns_lifecycle': True}, {'owns_lifecycle': True, 'resource': 'host-other',
                             'id': 'native-host', 'provider': 'remote', 'instance': 'wrong', 'incarnation': '', 'kind': 'terminal'}):
            with self.subTest(declaration=declaration):
                self.setUp(owned_host=True, declaration=declaration)
                self.ext.resources.pop('other')
                self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'})
                with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                self.assertFalse(self.native)
                self.assertFalse(self.admitted)

    def test_background_card_observation_remembers_writer_before_any_unpause(self):
        self.ext.resources['another'] = live('another')
        self.policy.reconcile()
        self.assertIn('another', self.attempts.get(self.view)['targets'])
        self.ext.resources.pop('another'); self.ended()
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)

    def test_inflight_card_observation_remembers_writer(self):
        self.policy.cards.add(self.view); self.policy.running = True
        self.ext.resources['another'] = live('another'); self.policy.reconcile()
        self.ext.resources.pop('another'); self.policy.running = False; self.ended()
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertIn('another', self.attempts.get(self.view)['targets'])
        self.assertFalse(self.native)

    def test_observed_ownership_downgrade_is_not_forgotten_when_endpoint_disappears(self):
        self.declare_owned_host()
        self.other['data']['agent']['host']['owns_lifecycle'] = False
        self.policy.reconcile()
        self.ext.resources.pop('other')
        self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'})
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native)

    def test_writer_custody_survives_unapplied_or_committed_unknown_journal_write(self):
        for committed in (False, True):
            with self.subTest(committed=committed):
                self.setUp(); self.ended(); self.ext.resources['another'] = live('another')
                put = self.attempts.put; put_many = self.attempts.put_many
                def uncertain_many(values):
                    if self.view in values and 'another' in values[self.view].get('targets', {}):
                        if committed: put_many(values)
                        raise VqroError('journal outcome unknown', 'indeterminate')
                    return put_many(values)
                def uncertain(key, value):
                    if key == self.view and 'another' in value.get('targets', {}):
                        if committed: put(key, value)
                        raise VqroError('journal outcome unknown', 'indeterminate')
                    return put(key, value)
                self.attempts.put = uncertain; self.attempts.put_many = uncertain_many
                with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                self.ext.resources.pop('another'); self.attempts.put = put; self.attempts.put_many = put_many
                with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                self.assertIn('another', self.attempts.get(self.view)['targets'])
                self.assertFalse(self.native)

    def test_unavailable_present_endpoint_omission_or_changed_host_scope_is_unknown(self):
        for key in (None, 'id', 'provider', 'instance', 'incarnation', 'resource', 'kind'):
            with self.subTest(changed=key):
                self.setUp(owned_host=True)
                self.other['available'] = False
                self.other['data']['agent']['lifecycle'] = 'disconnected'
                declaration = self.other['data']['agent']['host']
                declaration.pop('owns_lifecycle')
                if key is not None: declaration[key] = 'different-' + key
                self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'})
                with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                self.assertFalse(self.native); self.assertFalse(self.admitted)

    def test_unavailable_scope_change_remains_downgraded_after_endpoint_disappears(self):
        self.setUp(owned_host=True)
        self.other['available'] = False
        self.other['data']['agent']['host'].pop('owns_lifecycle')
        self.other['data']['agent']['host']['instance'] = 'different-instance'
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.ext.resources.pop('other')
        self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'})
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native); self.assertFalse(self.admitted)

    def test_unavailable_unchanged_explicit_owned_host_end_remains_positive(self):
        self.setUp(owned_host=True)
        self.other['available'] = False
        self.other['data']['agent']['lifecycle'] = 'disconnected'
        self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'})
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1); self.assertEqual(len(self.admitted), 1)

    def test_native_reported_end_still_qualifies_after_scope_downgrade(self):
        self.setUp(owned_host=True)
        self.other['available'] = False
        self.other['data']['agent']['host'].pop('owns_lifecycle')
        self.other['data']['agent']['host']['instance'] = 'different-instance'
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.ended()
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1); self.assertEqual(len(self.admitted), 1)

    def test_known_writer_is_revalidated_when_current_session_is_missing_or_different(self):
        for native in ({}, {'id': 'different-session'}):
            for owned, changed in ((False, False), (False, True), (True, False)):
                with self.subTest(session=native, owned=owned, changed=changed):
                    self.setUp(owned_host=True)
                    self.other['available'] = False
                    self.other['data']['agent'].update(session=copy.deepcopy(native), lifecycle='disconnected')
                    declaration = self.other['data']['agent']['host']
                    if not owned: declaration.pop('owns_lifecycle')
                    if changed: declaration['incarnation'] = 'different-incarnation'
                    self.ext.resources['host-other'].update(state='finished', exit={'reason': 'killed'})
                    with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                    self.assertFalse(self.native); self.assertFalse(self.admitted)
                    self.ext.resources.pop('other')
                    with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
                    self.assertFalse(self.native); self.assertFalse(self.admitted)

    def test_unrelated_unknown_session_never_invents_a_writer(self):
        self.ended()
        self.ext.resources['unrelated'] = {'id': 'unrelated', 'kind': 'agent', 'state': 'live', 'available': False,
            'data': {'agent': {'session': {}, 'host': {}, 'lifecycle': 'disconnected'}}}
        self.policy.unpause({'view': self.view})
        self.assertEqual(len(self.native), 1); self.assertEqual(len(self.admitted), 1)
        self.assertNotIn('unrelated', self.attempts.get(self.view).get('targets', {}))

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
        another['state'] = 'finished'; another['data']['agent']['lifecycle'] = 'ended'
        self.ext.resources['another'] = another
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
