"""One native resume for every recorded view of that exact agent; public fake calls only."""
import copy
import unittest

import test_agent_restore as fixture
from vqro_ext import VqroError


class RestoreAliases(unittest.TestCase):
    setUp = fixture.Tests.setUp
    invoke = fixture.Tests.invoke
    done = fixture.Tests.done

    def aliases(self):
        self.ext.entries['view/zz-alias'] = copy.deepcopy(self.ext.entries['view/agents-r2'])
        self.ext.entries[fixture.PREFIX + 'zz-alias'] = copy.deepcopy(self.ext.entries[fixture.PREFIX + 'agents-r2'])
        self.ext.entries['layout/main'] = {'version': 1, 'value': {'tabs': [
            {'node': {'view': 'agents-r2'}}, {'node': {'view': 'zz-alias'}}]}}
        fixture.ended_source(self.ext)
        self.resumed = True
        self.done()

    def test_two_recorded_views_rebind_to_one_resumed_agent(self):
        self.aliases()
        layout = copy.deepcopy(self.ext.entries['layout/main'])
        self.policy.reconcile()
        for view in ('agents-r2', 'zz-alias'):
            self.assertEqual(self.ext.value('view/' + view)['resource'], 'r3')
            self.assertFalse(self.ext.value('view/' + view)['publication_paused'])
            self.assertEqual(self.ext.value(fixture.PREFIX + view)['resource'], 'r3')
            self.assertEqual(self.attempts.get(view)['state'], 'resumed')
        self.assertEqual(self.ext.entries['layout/main'], layout)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.pauses), 1)
        fixture.Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(self.launches), 1)

    def test_primary_testing_selection_follows_to_alias_with_absent_metadata(self):
        for alias_view in ('aa-alias', 'zz-alias'):
            with self.subTest(alias_view=alias_view):
                self.setUp()
                self.aliases()
                if alias_view != 'zz-alias':
                    for prefix in ('view/', fixture.PREFIX):
                        self.ext.entries[prefix + alias_view] = self.ext.entries.pop(prefix + 'zz-alias')
                primary = self.ext.value(fixture.PREFIX + 'agents-r2')
                primary.update(testing_enabled=True, configuration='pi')
                alias = self.ext.value(fixture.PREFIX + alias_view)
                alias.pop('testing_enabled', None)
                alias.pop('configuration', None)
                alias['adopted'] = True
                self.policy.reconcile()
                self.assertEqual(len(self.launches), 1)
                self.assertEqual(self.ext.value('view/' + alias_view)['resource'], 'r3')
                rebound = self.ext.value(fixture.PREFIX + alias_view)
                self.assertEqual(rebound, self.ext.value(fixture.PREFIX + 'agents-r2'))
                self.assertIs(rebound['testing_enabled'], True)

    def test_positive_conflicts_name_the_field_and_preserve_alias(self):
        for field in ('runtime', 'account'):
            with self.subTest(field=field):
                self.setUp()
                self.aliases()
                if field == 'runtime':
                    self.ext.value(fixture.PREFIX + 'zz-alias')['runtime'] = 'codex'
                else:
                    self.ext.value(fixture.PREFIX + 'zz-alias')['account'] = {'account': 'other', 'ref': {}, 'revision': 1}
                    self.ext.value(fixture.PREFIX + 'zz-alias')['account_unknown'] = False
                before = copy.deepcopy(self.ext.entries['view/zz-alias'])
                self.policy.reconcile()
                self.assertEqual(len(self.launches), 1)
                self.assertEqual(self.ext.entries['view/zz-alias'], before)
                self.assertTrue(any('zz-alias' in str(note) and 'conflicting ' + field in str(note)
                                    for note in self.ext.notices))

    def test_account_revision_and_absent_reference_fields_are_not_positive_conflicts(self):
        from agent_restore import conflicting_account
        canonical = {'account': {'account': 'same', 'ref': {'native_provider': 'one', 'login_ref': 'native'}, 'revision': 7}}
        partial = {'account': {'account': 'same', 'ref': {'native_provider': 'one'}, 'revision': 1}}
        self.assertFalse(conflicting_account(partial, canonical))
        self.assertFalse(conflicting_account({}, canonical))
        self.assertFalse(conflicting_account({'account': {'account': 'other'}, 'account_unknown': True}, canonical))
        self.assertTrue(conflicting_account({'account': None}, canonical))
        self.assertTrue(conflicting_account({'account': {'account': 'other'}}, canonical))
        self.assertTrue(conflicting_account({'account': {'account': 'same', 'ref': {'native_provider': 'two'}}}, canonical))

    def test_conflicting_runtime_cannot_split_an_uncertain_source_reservation(self):
        from agent_restore import restore_key
        self.aliases()
        alias = self.ext.value(fixture.PREFIX + 'zz-alias')
        alias['runtime'] = 'codex'
        self.assertEqual(restore_key(alias), restore_key(self.ext.value(fixture.PREFIX + 'agents-r2')))
        self.resumed = False  # no confirmed identity-map receipt is available to the second view
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        fixture.Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(self.launches), 1)

    def test_same_session_but_different_original_agent_is_not_an_alias(self):
        self.aliases()
        self.ext.entries[fixture.PREFIX + 'zz-alias']['value']['resource'] = 'different'
        self.ext.entries['view/zz-alias']['value']['resource'] = 'different'
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.value('view/zz-alias')['resource'], 'different')
        self.assertIn('reserved', self.attempts.get('zz-alias')['reason'])

    def test_newer_public_binding_is_never_overwritten_by_alias_restore(self):
        self.aliases()
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'pi.restore':
                self.ext.apply([{'op': 'set', 'key': 'view/zz-alias', 'value': {
                    'kind': 'panel', 'owner': 'agents', 'resource': 'human-selection', 'agent_binding': True}}], 'human bind')
            return result
        self.ext.invoke = invoke
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.value('view/zz-alias')['resource'], 'human-selection')

    def test_explicit_publication_hold_is_preserved_and_named(self):
        self.aliases()
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'pi.restore':
                original('agents.bind', {'view': 'zz-alias', 'resource': None})
            return result
        self.ext.invoke = invoke
        self.policy.reconcile()
        binding = self.ext.value('view/zz-alias')
        self.assertEqual(binding['resource'], 'r2')
        self.assertIs(binding['publication_paused'], True)
        self.assertEqual(len(self.launches), 1)
        self.assertIn('publication hold', self.attempts.get('zz-alias')['reason'])
        self.assertTrue(any('zz-alias' in str(notice) and 'publication hold' in str(notice)
                            for notice in self.ext.notices))

    def test_epoch_change_during_alias_bind_cannot_record_completion_in_new_epoch(self):
        self.aliases()
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'agents.bind' and args['view'] == 'zz-alias' and args.get('resource') == 'r3':
                self.ext.epoch = 'core-b'
            return result
        self.ext.invoke = invoke
        self.policy.reconcile()
        attempt = self.attempts.get('zz-alias')
        self.assertEqual((attempt['epoch'], attempt['state']), ('core-a', 'alias_binding'))
        self.assertEqual(len(self.launches), 1)

    def test_old_alias_handoff_does_not_block_a_later_boots_new_restore(self):
        self.aliases()
        original = self.ext.invoke
        def invoke(name, args):
            if name == 'agents.bind' and args['view'] == 'zz-alias' and args.get('resource') == 'r3':
                raise VqroError('fixture lost alias reply', 'timeout')
            return original(name, args)
        self.ext.invoke = invoke
        self.policy.reconcile()
        self.assertEqual(self.attempts.get('zz-alias')['state'], 'alias_binding')
        self.ext.epoch = 'core-b'
        self.ext.resources.pop('r3')
        self.done()
        def second_boot(name, args):
            if name == 'pi.restore':
                self.launches.append(args)
                self.ext.resources['r5'] = dict(copy.deepcopy(self.agent), id='r5', host='r6', available=True)
                return {'outcome': 'resumed', 'resource': 'r5', 'host': 'r6'}
            return original(name, args)
        self.ext.invoke = second_boot
        fixture.Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(self.launches), 2)
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r5')
        self.assertEqual(self.ext.value('view/zz-alias')['resource'], 'r5')

    def test_unknown_alias_bind_is_not_replayed_after_extension_restart(self):
        self.aliases()
        original = self.ext.invoke
        attempted = []
        def invoke(name, args):
            if name == 'agents.bind' and args['view'] == 'zz-alias' and args.get('resource') == 'r3':
                attempted.append(copy.deepcopy(args))
                raise VqroError('fixture lost alias bind reply', 'timeout')
            return original(name, args)
        self.ext.invoke = invoke
        self.policy.reconcile()
        self.assertEqual(len(attempted), 1)
        fixture.Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(attempted), 1)
        self.assertEqual(len(self.launches), 1)
        self.assertTrue(any('alias' in str(item).lower() and 'unconfirmed' in str(item).lower()
                            for item in self.ext.published + self.ext.notices))


if __name__ == '__main__':
    unittest.main()
