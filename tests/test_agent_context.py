"""Read-only public context command; no live endpoint, environment identity or runtime."""
import copy
import json
from pathlib import Path
import re
import unittest
from unittest import mock

import test_agents
import agent_context


class ContextTests(unittest.TestCase):
    setUp = test_agents.AgentV0Tests.setUp
    command = test_agents.AgentV0Tests.command

    def query(self, **args):
        snapshot = {'epoch': 'core-e1', 'seq': 42, 'entries': copy.deepcopy(self.core.entries),
                    'resources': copy.deepcopy(list(self.core.resources.values()))}
        with mock.patch.object(self.core, 'call', return_value=snapshot) as calls:
            result = self.command('context', **args)
        self.assertEqual(calls.call_args_list, [mock.call('workspace.snapshot', {})])
        return result

    def test_notice_binding_uses_protected_resolver_without_promoting_generic_associations(self):
        self.core.caller_record = dict(author='client:test',actor='p:parent',principal='p:parent',initiator='p:parent')
        observed = {'state':'bound','source':'protected_launch_receipt','parent':{'id':'r2'},'pin':{'session':'s2'}}
        with mock.patch.object(self.core, 'invoke', return_value=observed) as invoke:
            result = self.query()
        self.assertEqual(result['binding'], 'unknown')
        self.assertEqual(result['notice_binding'], observed)
        invoke.assert_called_once_with('coordination.notice.parent', {})

    def test_notice_binding_preserves_protected_parent_hold_reason(self):
        observed = {'state':'held','reason':'exact restart-continuity hold',
                    'parent':{'id':'r2'},'pin':{'session':'s2'}}
        with mock.patch.object(self.core, 'invoke', return_value=observed):
            result = self.query()
        self.assertEqual(result['notice_binding'], observed)

    def bind(self, principal='p:worker'):
        self.core.caller_record = dict(author='client:boot:7', actor=principal, principal=principal, initiator=principal)
        self.core.resources['r2']['data']['agent'].update(principal=principal, session={'id': 's1'})
        self.core.resources['r2']['incarnation'] = 'inc1'

    def test_checked_example_lists_all_views_and_layout_occurrences_without_mutation(self):
        self.bind()
        self.core.entries.update({
            'view/alias': {'version': 1, 'value': {'resource': 'r2'}},
            'layout/a': {'version': 3, 'value': {'tabs': [{'node': {'view': 'agents-r2'}}, {'node': {'view': 'alias'}}]}},
            'layout/b': {'version': 4, 'value': {'children': [{'view': 'alias'}, {'view': 'alias'}]}},
        })
        recipe = (Path(__file__).resolve().parents[1] / 'docs/recipes/agent-identity-inbox.md').read_text()
        args = json.loads(re.search(r"vqro run agents.context '([^']+)'", recipe).group(1))
        before = copy.deepcopy((self.core.entries, self.core.resources, self.core.live, self.core.transactions))
        result = self.query(**args)
        self.assertEqual(result['identity']['actual_author'], 'client:boot:7')
        self.assertEqual(result['binding'], 'unique')
        row, = result['resources']
        self.assertEqual((row['resource'], row['session']['id'], row['incarnation']), ('r2', 's1', 'inc1'))
        self.assertEqual([v['view'] for v in row['views']], ['agents-r2', 'alias'])
        alias = row['views'][1]
        self.assertEqual([p['path'] for p in alias['locations']], [['tabs', 1, 'node'], ['children', 0], ['children', 1]])
        self.assertEqual(alias['location'], 'ambiguous')
        self.assertEqual(result['observation']['epoch'], 'core-e1')
        self.assertIsNone(row['binding_age_ms'])
        self.assertEqual(before, (self.core.entries, self.core.resources, self.core.live, self.core.transactions))

    def test_shared_principal_returns_every_candidate_not_first_and_never_filters_by_env_session(self):
        self.bind()
        self.core.resources['r3'] = copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r3']['id'] = 'r3'
        self.core.resources['r3']['data']['agent']['session']['id'] = 's2'
        with mock.patch.dict('os.environ', {'PI_SESSION_ID': 's1', 'VQRO_PRINCIPAL': 'owner'}):
            result = self.query(context={'resource': 'r2', 'view': 'agents-r2'})
        self.assertEqual(result['binding'], 'ambiguous')
        self.assertEqual([r['resource'] for r in result['resources']], ['r2', 'r3'])

    def test_unknown_unbound_and_owner_do_not_turn_placement_into_identity(self):
        for principal in ('undeclared', 'p:unbound', 'owner'):
            self.core.caller_record = dict(principal=principal, actor=principal, initiator=principal)
            result = self.query(context={'resource': 'r2'})
            self.assertEqual(result['binding'], 'unknown')
            self.assertEqual(result['resources'], [])
            self.assertEqual(result['qualification'], 'unknown')

    def test_owner_binding_and_delegated_identity_remain_unqualified(self):
        for principal, actor in (('owner', 'owner'), ('p:worker', 'delegate')):
            self.bind(principal)
            self.core.caller_record['actor'] = actor
            result = self.query()
            self.assertEqual(result['binding'], 'unique')
            self.assertEqual(result['qualification'], 'unknown')

    def test_callback_identity_not_extension_hello_or_body_identity(self):
        self.bind()
        self.core.info = dict(actual_author='ext:agents', principal='extension:agents')
        self.core.resources['r2']['principal'] = 'p:other'  # top-level fact takes precedence
        result = self.query(principal='p:other', identity={'principal': 'owner'})
        self.assertEqual(result['identity']['principal'], 'p:worker')
        self.assertEqual(result['identity']['actual_author'], 'client:boot:7')
        self.assertEqual(result['binding'], 'unknown')

    def test_admitted_leaf_extras_and_malformed_subtrees_do_not_abort_query(self):
        self.bind()
        self.core.entries['layout/leaf'] = {'version': 1, 'value': {'view': 'agents-r2', 'children': None, 'tabs': None}}
        self.core.entries['layout/partial'] = {'version': 2, 'value': {'children': [None, {'view': 'agents-r2'}], 'tabs': [None, {'node': False}]}}
        result = self.query()
        row, = result['resources']
        self.assertEqual(row['views'][0]['locations'][0]['layout'], 'layout/leaf')
        self.assertEqual(row['views'][0]['location'], 'ambiguous')
        self.assertGreater(result['observation']['layout_parts_unknown'], 0)

    def test_count_caps_keep_true_ambiguity_and_exact_omitted_counts(self):
        self.bind()
        self.core.resources['r3'] = copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r3']['id'] = 'r3'
        self.core.entries['view/alias'] = {'version': 1, 'value': {'resource': 'r2'}}
        self.core.entries['layout/many'] = {'version': 1, 'value': {'children': [{'view': 'agents-r2'}] * 4}}
        with mock.patch.multiple(agent_context, MAX_RESOURCES=1, MAX_VIEWS=1, MAX_LOCATIONS=1):
            result = self.query()
        self.assertEqual(result['binding'], 'ambiguous')
        self.assertEqual(result['resources_more'], 1)
        self.assertEqual(result['truncated'], 'truncated: 1 more resources')
        row, = result['resources']
        self.assertEqual(row['views_more'], 1)
        view, = row['views']
        self.assertEqual(view['locations_more'], 3)
        self.assertEqual(view['location'], 'ambiguous')
        self.assertEqual(row['location'], 'ambiguous')

    def test_byte_cap_and_session_projection_do_not_copy_unbounded_native_facts(self):
        self.bind()
        self.core.resources['r2']['data']['agent']['session']['native'] = 'x' * 100_000
        self.core.entries['layout/many'] = {'version': 1, 'value': {'children': [{'view': 'agents-r2'}] * 100}}
        with mock.patch.object(agent_context, 'MAX_RESULT_BYTES', 2048):
            result = self.query()
        self.assertLessEqual(len(json.dumps(result).encode()), 2048)
        row, = result['resources']
        self.assertEqual(row['session'], {'id': 's1'})
        view, = row['views']
        self.assertGreater(view['locations_more'], 0)
        self.assertEqual(view['location'], 'ambiguous')
        self.core.resources['r2']['data']['agent']['session']['id'] = 'x' * 1000
        self.assertIsNone(self.query()['resources'][0]['session'])

    def test_missing_locations_and_session_stay_unknown(self):
        self.bind()
        self.core.entries = {}
        self.core.resources['r2']['data']['agent'].pop('session')
        row, = self.query()['resources']
        self.assertEqual(row['location'], 'unknown')
        self.assertEqual(row['views'], [])
        self.assertIsNone(row['session'])


if __name__ == '__main__':
    unittest.main()
