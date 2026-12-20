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
        self.ext.resources.pop('r2')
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
