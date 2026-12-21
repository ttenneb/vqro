"""Existing original hand-back keeps writer holds, but never launches a duplicate."""
import copy
import unittest
from test_restore_elsewhere_retry import ExplicitRetry
from test_agent_restore_handback import OriginalReconnect
from agent_restore import PREFIX, elsewhere_refusal
from vqro_ext import VqroError


class OriginalHold(ExplicitRetry):
    def reconnect_bound(self):
        row = copy.deepcopy(self.other); row['id'] = self.record['resource']
        row['data']['agent']['epoch'] = 'original-epoch'
        self.ext.resources[row['id']] = row
        value = dict(self.ext.value('view/' + self.view), resource=row['id'], publication_paused=False, agent_binding=True)
        self.ext.apply([{'op': 'set', 'key': 'view/' + self.view, 'value': value}], 'fake confirmed original bind')
        return row

    def test_original_waits_for_other_end_then_admits_without_native_rpc(self):
        self.reconnect_bound()
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native); self.assertFalse(self.admitted)
        self.ended()
        self.policy.unpause({'view': self.view})
        self.assertFalse(self.native); self.assertEqual(len(self.admitted), 1)
        self.assertEqual(self.attempts.get(self.view)['state'], 'unpaused')
        self.assertEqual(self.attempts.get(self.view)['resource'], self.record['resource'])

    def test_unknown_journal_ack_cannot_admit_original(self):
        self.reconnect_bound(); self.ended()
        put = self.attempts.put
        def lost(key, value):
            if key == self.view and value.get('confirmed_existing'):
                put(key, value); raise VqroError('lost ACK', 'indeterminate')
            return put(key, value)
        self.attempts.put = lost
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native); self.assertFalse(self.admitted)

    def test_new_writer_in_original_preparation_window_is_retained(self):
        self.reconnect_bound(); self.ended()
        put = self.attempts.put
        def joining(key, value):
            result = put(key, value)
            if value.get('confirmed_existing'):
                self.ext.resources['another'] = copy.deepcopy(self.other)
                self.ext.resources['another'].update(id='another', state='live')
                self.ext.resources['another']['data']['agent']['lifecycle'] = 'live'
            return result
        self.attempts.put = joining
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertFalse(self.native); self.assertFalse(self.admitted)
        self.assertIn('another', self.attempts.get(self.view)['targets'])

    def test_normal_new_observation_tracks_session_and_retires_old_hold_in_same_pass(self):
        original = self.reconnect_bound()
        original['data']['agent']['session']['id'] = 'new-session'
        self.policy.reconcile()
        self.assertEqual(self.ext.value(PREFIX + self.view)['session']['id'], 'new-session')
        self.assertEqual(self.attempts.get(self.view)['state'], 'resumed')
        self.assertNotIn('refusal', self.attempts.get(self.view))
        self.assertFalse(self.native); self.assertFalse(self.admitted)

    def test_live_original_keeps_author_and_popup_has_existing_controls(self):
        self.reconnect_bound(); self.policy.render_elsewhere(self.view, self.record)
        binding = self.ext.value('view/' + self.view)
        self.assertFalse(binding['publication_paused'])
        self.assertTrue(any('also open in' in item.get('text', '') for item in binding.get('agent_notice', [])))
        result = self.policy.elsewhere_action({'view': self.view, 'action': 'show'})
        self.assertIn('popup', result['client'])
        self.assertEqual(self.ext.value('view/' + result['client']['popup']['view'])['kind'], 'panel')
        self.assertEqual(self.ext.value('view/' + self.view)['resource'], self.record['resource'])
        self.assertFalse(self.native); self.assertFalse(self.admitted)

    def test_original_new_session_does_not_inherit_old_hold_or_native_certificate(self):
        original = self.reconnect_bound()
        original['data']['agent']['session']['id'] = 'new-session'
        rec = dict(self.record, session=copy.deepcopy(original['data']['agent']['session']))
        self.ext.apply([{'op': 'set', 'key': PREFIX + self.view, 'value': rec}], 'normal new-session observation')
        self.policy.reconcile()
        marker = self.attempts.get(self.view)
        self.assertEqual(marker['state'], 'resumed'); self.assertEqual(marker['session'], 'new-session')
        self.assertNotIn('refusal', marker); self.assertNotIn('retry_token', marker)
        self.assertFalse(self.native); self.assertFalse(self.admitted)
        self.policy.unpause({'view': self.view})
        self.assertFalse(self.native); self.assertEqual(len(self.admitted), 1)


class PresentationHold(unittest.TestCase):
    def test_protected_no_effect_hold_allows_real_presentation_handback_with_note(self):
        fixture = OriginalReconnect(); fixture.setUp()
        call = fixture.ext.call
        def snapshot(name, args=None):
            if name == 'workspace.snapshot':
                return {'epoch': fixture.ext.epoch, 'seq': 1, 'entries': copy.deepcopy(fixture.ext.entries),
                        'resources': copy.deepcopy(list(fixture.ext.resources.values())), 'providers': {}}
            return call(name, args or {})
        fixture.ext.call = snapshot
        other = copy.deepcopy(fixture.agent); other['id'] = 'other'
        fixture.ext.resources['other'] = other
        claim = {'epoch': fixture.ext.epoch, 'state': 'claimed', 'source': fixture.record['resource']}
        fixture.attempts.put(fixture.view, claim)
        refusal = elsewhere_refusal(fixture.record, [other])
        self.assertTrue(fixture.policy.record_elsewhere(fixture.view, fixture.record,
            fixture.ext.version(PREFIX + fixture.view), claim, refusal))
        marker = fixture.attempts.get(fixture.view)
        self.assertEqual(marker['state'], 'blocked_elsewhere')
        fixture.reconnect(); fixture.calls.clear(); fixture.policy.reconcile()
        binding = fixture.ext.value('view/' + fixture.view)
        self.assertFalse(binding['publication_paused']); self.assertEqual(binding['resource'], fixture.record['resource'])
        self.assertTrue(any('also open in' in item.get('text', '') for item in binding['agent_notice']))
        self.assertTrue(any(item.get('args', {}).get('action') == 'show' for item in binding['agent_notice']))
        self.assertEqual([name for name, _ in fixture.calls], ['agents.bind'])
        self.assertEqual(fixture.attempts.get(fixture.view)['state'], 'blocked_elsewhere')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([*(OriginalHold(name) for name in OriginalHold.__dict__ if name.startswith('test_')),
                              PresentationHold('test_protected_no_effect_hold_allows_real_presentation_handback_with_note')])
