"""Owner reopens an orphan saved Pi: no file import, replay or invented receipt."""
import copy
import unittest

import test_agent_restore as fixture
from agent_restore import PREFIX, Restore
from vqro_ext import VqroError


class ReopenTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.Tests()
        self.base.setUp()
        self.ext, self.policy, self.attempts = self.base.ext, self.base.policy, self.base.attempts
        self.view = 'agents-r2'
        self.key = PREFIX + self.view
        self.record = copy.deepcopy(self.ext.value(self.key))
        self.record.update(provider='fake', principal='p:original', cwd='/work',
                           account=None, account_unknown=False, testing_enabled=True,
                           account_observation={'account': {}, 'credential': {}, 'login_ref': None})
        self.ext.entries[self.key] = {'version': 10025, 'value': copy.deepcopy(self.record)}
        self.ext.entries.pop('view/' + self.view)
        self.ext.entries['doc/settings/pi'] = {'version': 6824, 'value': {'runtimes': [
            {'name': 'Pi', 'argv': ['pi', '--mode', 'rpc']},
            {'name': 'Other', 'argv': ['pi', '--mode', 'rpc', '--thinking', 'high']}]}}
        self.ext.resources = {}
        self.ext.providers = {'fake': {'connected': True, 'synced': True,
                                      'capabilities': {'terminal.spawn': {'env': True}}}}
        original_apply = self.ext.apply
        def apply(ops, note, *, preconditions=None):
            for condition in preconditions or []:
                if self.ext.version(condition['key']) != condition['expect']:
                    raise VqroError('Read-only version fence changed', 'conflict')
            return original_apply(ops, note)
        self.ext.apply = apply
        self.base.resumed = True
        self.original_call = self.ext.call
        self.ext.call = self.call
        self.snapshots = 0

    def call(self, name, args):
        if name == 'workspace.snapshot':
            self.snapshots += 1
            return {'epoch': self.ext.epoch, 'seq': self.snapshots,
                    'entries': copy.deepcopy(self.ext.entries),
                    'resources': copy.deepcopy(list(self.ext.resources.values())),
                    'providers': copy.deepcopy(self.ext.providers)}
        return self.original_call(name, args)

    def prepare(self):
        reply = self.policy.reopen({'view': self.view, 'context': {'layout': 'main'}})
        panel = next(content for view, content in reversed(self.ext.published)
                     if view == reply['client']['popup']['view'])
        actions = [item for item in panel['items'] if item.get('command')]
        self.assertEqual(actions[0]['text'], 'Cancel')
        self.assertEqual(actions[1]['text'], 'Reopen in vqro')
        return reply, actions[1]['args']

    def test_prepare_is_effect_free_cancel_default_and_explicit_about_outside_writer(self):
        reply, _ = self.prepare()
        panel = self.ext.published[-1][1]
        self.assertIn('Quit any other Pi using this session first', str(panel))
        self.assertFalse(self.base.launches)
        self.assertFalse(self.attempts.rows)
        self.assertNotIn('view/' + self.view, self.ext.entries)
        self.assertEqual(self.ext.version(self.key), 10025)
        self.assertIn('client', reply)

    def test_confirmation_popups_are_distinct_so_previous_reopen_selection_is_not_default(self):
        first, _ = self.prepare()
        second, _ = self.prepare()
        self.assertNotEqual(first['client']['popup']['view'], second['client']['popup']['view'])

    def test_cancel_does_not_claim_or_spawn_and_cancelled_token_cannot_confirm(self):
        _, args = self.prepare()
        self.policy.reopen_cancel(args)
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.attempts.rows)
        self.assertFalse(self.base.launches)

    def test_only_owner_can_prepare_confirm_or_cancel(self):
        _, args = self.prepare()
        self.ext.actor = 'p:worker'
        for method, payload in ((self.policy.reopen, {'view': self.view}),
                                (self.policy.reopen_confirm, args),
                                (self.policy.reopen_cancel, args)):
            with self.assertRaises(VqroError):
                method(payload)
        self.assertFalse(self.base.launches)
        self.assertFalse(self.attempts.rows)

    def test_picker_lists_missing_saved_pi_without_native_effect(self):
        reply = self.policy.reopen({})
        panel = self.ext.published[-1][1]
        self.assertIn(self.view, str(panel))
        self.assertIn('popup', reply['client'])
        self.assertFalse(self.base.launches)

    def test_live_or_unavailable_matching_managed_agent_refuses(self):
        for available in (True, False):
            with self.subTest(available=available):
                row = copy.deepcopy(self.base.agent)
                row.update(id='r9', available=available)
                self.ext.resources['r9'] = row
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertFalse(self.base.launches)

    def test_same_file_different_uuid_is_still_a_managed_holder(self):
        row = copy.deepcopy(self.base.agent)
        row['id'] = 'r9'
        row['data']['agent']['session']['id'] = 'different'
        self.ext.resources['r9'] = row
        with self.assertRaises(VqroError):
            self.prepare()
        self.assertFalse(self.base.launches)

    def test_holder_appearing_after_confirmation_preview_refuses(self):
        _, args = self.prepare()
        self.ext.resources['r9'] = dict(copy.deepcopy(self.base.agent), id='r9')
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)

    def test_stale_record_version_even_equal_value_refuses(self):
        _, args = self.prepare()
        self.ext.entries[self.key]['version'] += 1
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertNotIn('view/' + self.view, self.ext.entries)

    def test_view_created_after_preview_is_preserved(self):
        _, args = self.prepare()
        current = {'kind': 'panel', 'owner': 'other', 'items': [{'text': 'new work'}]}
        self.ext.entries['view/' + self.view] = {'value': current, 'version': 7}
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertEqual(self.ext.value('view/' + self.view), current)
        self.assertFalse(self.base.launches)

    def test_epoch_change_invalidates_preview(self):
        _, args = self.prepare()
        self.ext.epoch = 'new-core'
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)

    def test_confirm_reuses_driver_preserves_config_testing_and_leaves_confirmed_unpause(self):
        _, args = self.prepare()
        self.policy.reopen_confirm(args)
        self.assertEqual(len(self.base.launches), 1)
        saved = self.ext.value(self.key)
        self.assertEqual(saved['configuration'], self.record['configuration'])
        self.assertIs(saved['testing_enabled'], True)
        self.assertEqual(saved['account_observation'], self.record['account_observation'])
        self.assertEqual(saved['principal'], 'p:original')
        self.assertEqual(saved['session']['id'], self.record['session']['id'])
        self.assertEqual(saved['resource'], 'r3')
        self.assertEqual(self.attempts.get(self.view)['state'], 'resumed')
        self.assertFalse(self.base.resumes)
        self.policy.unpause({'view': self.view})
        self.assertTrue(self.base.resumes)
        self.assertFalse(any(name == 'agent.send' for name, _ in self.base.invokes))

    def test_second_preview_cannot_replay_same_record_version(self):
        _, first = self.prepare()
        _, second = self.prepare()
        self.policy.reopen_confirm(first)
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(second)
        self.assertEqual(len(self.base.launches), 1)

    def test_unknown_protected_claim_ack_halts_before_native_and_survives_policy_restart(self):
        _, args = self.prepare()
        put = self.attempts.put
        def lost(key, value):
            put(key, value)
            raise VqroError('ACK lost', 'timeout')
        self.attempts.put = lost
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertFalse(self.base.launches)
        self.assertNotIn('view/' + self.view, self.ext.entries)
        self.attempts.put = put
        replacement = Restore(self.ext, self.attempts, asynchronous=False)
        with self.assertRaises(VqroError):
            replacement.reopen({'view': self.view})
        self.assertFalse(self.base.launches)

    def test_prior_attempt_never_cleared_or_upgraded_by_owner_confirmation(self):
        for state in ('unknown', 'retry_dispatched', 'superseded', 'resumed'):
            with self.subTest(state=state):
                prior = {'epoch': 'old-core', 'state': state, 'source': 'r2'}
                self.attempts.put(self.view, prior)
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertEqual(self.attempts.get(self.view), prior)
                self.assertFalse(self.base.launches)

    def test_unavailable_provider_and_unknown_account_do_not_admit(self):
        for field in ('provider', 'account'):
            with self.subTest(field=field):
                self.setUp()
                if field == 'provider':
                    self.ext.providers['fake']['synced'] = False
                else:
                    self.ext.entries[self.key]['value']['account_unknown'] = True
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertFalse(self.base.launches)

    def test_invalid_or_non_pi_descriptor_is_not_file_import(self):
        for field, value in (('runtime', 'codex'), ('configuration', None), ('principal', None)):
            with self.subTest(field=field):
                self.setUp()
                self.ext.entries[self.key]['value'][field] = value
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertFalse(self.base.launches)


if __name__ == '__main__':
    unittest.main()
