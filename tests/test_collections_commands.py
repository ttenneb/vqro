"""Collections command/occurrence policy: in-memory transactions, no workers or processes."""
import copy
import unittest

from test_stack_policy import PolicyCore, agent
from agent_collections import Collections
from collections_state import MEMBERS
from vqro_ext import VqroError
from vqro_empty_tabs import EMPTY_PANEL, EMPTY_VIEW


class HistoryCore(PolicyCore):
    def __init__(self):
        super().__init__()
        self.transactions = []

    def call(self, method, params=None):
        if method != 'workspace.apply':
            return super().call(method, params)
        before = copy.deepcopy(self.entries)
        result = super().call(method, params)
        self.transactions.append((before, copy.deepcopy(params['ops'])))
        return result

    def undo(self):
        before, ops = self.transactions[-1]
        inverse = []
        for op in ops:
            key = op['key']
            old = before.get(key)
            inverse.append(dict(op='set', key=key, value=old['value'], expect=self.version(key)) if old
                           else dict(op='delete', key=key, expect=self.version(key)))
        self.apply(inverse, 'Undo')


class CollectionCommands(unittest.TestCase):
    def setUp(self):
        self.core = HistoryCore()
        self.service = Collections(self.core)
        self.core.resources = {rid: agent(rid, 'p:' + rid) for rid in ('a', 'b')}
        self.core.apply([
            {'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel', 'resource': 'a', 'title': 'A'}},
            {'op': 'set', 'key': 'view/b', 'value': {'kind': 'panel', 'resource': 'b', 'title': 'B'}},
            {'op': 'set', 'key': 'view/' + EMPTY_VIEW, 'value': dict(EMPTY_PANEL, owner='tabs')},
            {'op': 'set', 'key': 'layout/main', 'value': {'tabs': [{'title': 'A', 'node': {'view': 'a'}}], 'active': 0}},
            {'op': 'set', 'key': 'workspace/active', 'value': {'layout': 'main'}},
        ], 'fixture')

    def values(self):
        return {key: copy.deepcopy(row['value']) for key, row in self.core.entries.items()}

    def create(self, **args):
        return self.service.create(dict(layout='main', title='Workers', agents=['a', 'b'], **args))

    def stack(self):
        return self.core.value('layout/main')['tabs'][-1]['node']

    def target(self, index=0):
        stack = self.stack()
        return {'layout': 'main', 'expect_layout': self.core.version('layout/main'),
                'stack_id': stack['id'], 'entry_id': stack['tabs'][index]['id']}

    def confirmation(self, index=0):
        opened = self.service.remove(self.target(index))
        items = self.core.live[opened['client']['popup']['view']]['items']
        selectable = [row for row in items if row.get('command')]
        self.assertEqual(selectable[0]['text'], 'Cancel')
        self.assertFalse(items[0]['focusable'])
        self.assertIn('programs keep running', items[0]['text'].lower())
        self.assertNotIn('occurrence', str(items).lower())
        return selectable[-1]['args'], selectable[0]['args']

    def assert_no_execution(self):
        self.assertFalse(any(method in ('resource.spawn', 'resource.invoke', 'resource.kill') for method, _ in self.core.calls))

    def test_create_one_atomic_transaction_preserves_selection_and_exact_undo(self):
        before, resources = self.values(), copy.deepcopy(self.core.resources)
        result = self.create()
        self.assertEqual(len(self.core.transactions), 1)
        stack = self.stack()
        self.assertEqual(stack['id'], result['stack_id'])
        self.assertEqual(stack['title'], 'Workers')
        self.assertEqual([child['node']['view'] for child in stack['tabs']], ['a', 'b'])
        self.assertTrue(all(child['expanded'] is False for child in stack['tabs']))
        self.assertEqual(self.core.value('layout/main')['active'], 0)
        self.assertEqual(self.core.value('workspace/active'), before['workspace/active'])
        self.assertNotIn('client', result)
        self.assertEqual(self.core.resources, resources)
        self.assert_no_execution()
        self.core.undo()
        self.assertEqual(self.values(), before)

    def test_same_title_repeat_refuses_with_structured_next_without_write(self):
        self.create()
        before, count = self.values(), len(self.core.transactions)
        with self.assertRaises(VqroError) as caught:
            self.create()
        self.assertEqual(caught.exception.kind, 'conflict')
        self.assertIn('text', caught.exception.data['next'])
        self.assertEqual(caught.exception.data['outcome'], 'rejected')
        self.assertEqual(caught.exception.data['layout'], 'main')
        self.assertEqual(caught.exception.data['stack_id'], self.stack()['id'])
        self.assertEqual(self.values(), before)
        self.assertEqual(len(self.core.transactions), count)

    def test_unknown_duplicate_ended_and_stale_agents_refuse_atomically(self):
        cases = [(['unknown'], None), (['a', 'a'], None), (['a'], 'finished'), (['a'], 'stale'), (['a'], 'lifecycle')]
        for agents, state in cases:
            with self.subTest(agents=agents, state=state):
                saved = copy.deepcopy(self.core.resources)
                if state == 'finished': self.core.resources['a']['state'] = 'finished'
                if state == 'stale': self.core.resources['a']['stale'] = True
                if state == 'lifecycle': self.core.resources['a']['data']['agent']['lifecycle'] = 'ended'
                before = self.values()
                with self.assertRaises(VqroError) as caught:
                    self.service.create({'layout': 'main', 'title': 'W', 'agents': agents})
                self.assertIn('next', caught.exception.data)
                self.assertEqual(self.values(), before)
                self.core.resources = saved
        self.assertFalse(self.core.transactions)
        self.assert_no_execution()

    def test_missing_or_ambiguous_existing_view_refuses(self):
        self.core.apply([{'op': 'delete', 'key': 'view/b'}], 'missing')
        with self.assertRaises(VqroError): self.create()
        self.core.apply([{'op': 'set', 'key': 'view/alias-a', 'value': {'kind': 'panel', 'resource': 'a'}}], 'alias')
        with self.assertRaises(VqroError): self.service.create({'layout': 'main', 'title': 'W', 'agents': ['a']})
        self.assertFalse(self.core.transactions)

    def test_title_bounds_and_missing_layout_have_next(self):
        for title in ('', 'bad\nline', 'é' * 65):
            with self.subTest(title=title):
                with self.assertRaises(VqroError) as caught:
                    self.service.create({'layout': 'main', 'title': title, 'agents': ['a']})
                self.assertIn('next', caught.exception.data)
        with self.assertRaises(VqroError):
            self.service.create({'layout': 'missing', 'title': 'W', 'agents': ['a']})
        self.assertFalse(self.core.transactions)

    def test_rename_one_transaction_and_undo_and_noop(self):
        created = self.create()
        before = self.values()
        result = self.service.rename({'stack_id': created['stack_id'], 'title': 'Review'})
        self.assertEqual(self.stack()['title'], 'Review')
        self.assertEqual(self.core.value('layout/main')['tabs'][1]['title'], 'Review')
        self.assertNotIn('client', result)
        self.assertEqual(len(self.core.transactions), 2)
        self.core.undo()
        self.assertEqual(self.values(), before)
        count = len(self.core.transactions)
        self.assertEqual(self.service.rename({'stack_id': created['stack_id'], 'title': 'Workers'})['state'], 'unchanged')
        self.assertEqual(len(self.core.transactions), count)
        self.assert_no_execution()

    def test_rename_preserves_a_custom_containing_tab_and_undo(self):
        created = self.create()
        layout = copy.deepcopy(self.core.value('layout/main'))
        layout['tabs'][1]['title'] = 'My custom tab'
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': layout}], 'custom tab title')
        before, count = self.values(), len(self.core.transactions)
        self.service.rename({'stack_id': created['stack_id'], 'title': 'Review'})
        self.assertEqual(self.stack()['title'], 'Review')
        self.assertEqual(self.core.value('layout/main')['tabs'][1]['title'], 'My custom tab')
        self.assertEqual(len(self.core.transactions), count + 1)
        self.core.undo()
        self.assertEqual(self.values(), before)
        self.assert_no_execution()

    def test_rename_a_root_stack_without_a_containing_tab(self):
        created = self.create()
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': copy.deepcopy(self.stack())}], 'root Stack')
        before = self.values()
        self.service.rename({'stack_id': created['stack_id'], 'title': 'Review'})
        self.assertEqual(self.core.value('layout/main')['title'], 'Review')
        self.core.undo()
        self.assertEqual(self.values(), before)
        self.assert_no_execution()

    def test_rename_stale_or_ambiguous_refuses(self):
        created = self.create()
        with self.assertRaises(VqroError):
            self.service.rename({'stack_id': created['stack_id'], 'title': 'Review', 'expect_layout': 0})
        self.core.apply([{'op': 'set', 'key': 'layout/other', 'value': copy.deepcopy(self.core.value('layout/main'))}], 'copy')
        with self.assertRaises(VqroError):
            self.service.rename({'stack_id': created['stack_id'], 'title': 'Review'})

    def test_live_remove_cancel_then_remove_only_and_undo(self):
        self.create()
        resources = copy.deepcopy(self.core.resources)
        confirm, cancel = self.confirmation()
        before = self.values()
        self.service.remove(cancel)
        self.assertEqual(self.values(), before)
        result = self.service.remove(confirm)
        self.assertEqual(result['removed_entry'], confirm['entry_id'])
        self.assertEqual([child['node']['view'] for child in self.stack()['tabs']], ['b'])
        for key, value in before.items():
            if not key.startswith('layout/'):
                self.assertEqual(self.core.value(key), value)
        self.assertEqual(self.core.resources, resources)
        self.assert_no_execution()
        self.core.undo()
        self.assertEqual(self.values(), before)

    def test_remove_confirmation_rebound_or_layout_changed_refuses(self):
        self.create()
        confirm, _ = self.confirmation()
        self.core.apply([{'op': 'set', 'key': 'view/a', 'value': dict(self.core.value('view/a'), title='Changed')}], 'rebind')
        with self.assertRaises(VqroError): self.service.remove(confirm)
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': copy.deepcopy(self.core.value('layout/main'))}], 'changed')
        with self.assertRaises(VqroError): self.service.remove(confirm)

    def test_last_remove_uses_only_existing_owned_placeholder_and_undo(self):
        self.service.create({'layout': 'main', 'title': 'W', 'agents': ['a']})
        confirm, _ = self.confirmation()
        before = self.values()
        self.service.remove(confirm)
        child = self.stack()['tabs'][0]
        self.assertEqual(child['node'], {'view': EMPTY_VIEW})
        self.assertIn('id', child)
        self.assertEqual(self.stack()['active'], 0)
        self.assert_no_execution()
        self.core.undo()
        self.assertEqual(self.values(), before)

    def test_last_remove_refuses_modified_placeholder_without_layout_write(self):
        self.service.create({'layout': 'main', 'title': 'W', 'agents': ['a']})
        self.core.apply([{'op': 'set', 'key': 'view/' + EMPTY_VIEW, 'value': dict(EMPTY_PANEL, owner='someone-else')}], 'foreign')
        confirm, _ = self.confirmation()
        before = self.values()
        with self.assertRaises(VqroError): self.service.remove(confirm)
        self.assertEqual(self.values(), before)

    def test_remove_stale_annotation_and_resource_identity_refuse(self):
        self.create()
        confirm, _ = self.confirmation()
        key = MEMBERS + confirm['entry_id']
        self.core.apply([{'op': 'set', 'key': key, 'value': dict(self.core.value(key), work='changed')}], 'annotation changed')
        with self.assertRaises(VqroError): self.service.remove(confirm)
        confirm, _ = self.confirmation()
        self.core.resources['a']['incarnation'] = 'replacement'
        with self.assertRaises(VqroError): self.service.remove(confirm)
        self.assertEqual(len(self.stack()['tabs']), 2)
        self.assert_no_execution()

    def test_live_running_and_idle_both_confirm_without_native_effect(self):
        self.create()
        for state in ('running', 'idle'):
            with self.subTest(state=state):
                self.core.resources['a']['data']['agent']['state'] = state
                self.core.resources['a']['data']['agent']['lifecycle'] = 'live'
                confirm, cancel = self.confirmation()
                self.assertTrue(confirm['confirm'])
                self.service.remove(cancel)
                self.assertEqual(len(self.stack()['tabs']), 2)
        self.assert_no_execution()

    def test_create_binding_race_refuses_instead_of_overwriting_new_view(self):
        original = self.service.bound_view
        raced = []
        before_layout = copy.deepcopy(self.core.value('layout/main'))
        def binding(*args, **kwargs):
            if not raced:
                self.core.apply([{'op': 'set', 'key': 'view/a',
                                  'value': {'kind': 'panel', 'resource': 'b', 'title': 'Rebound'}}], 'race')
                raced.append(True)
            return original(*args, **kwargs)
        self.service.bound_view = binding
        with self.assertRaises(VqroError): self.create()
        self.assertEqual(self.core.value('view/a')['resource'], 'b')
        self.assertEqual(self.core.value('layout/main'), before_layout)
        self.assertFalse(self.core.transactions)
        self.assert_no_execution()

    def test_create_layout_race_is_one_cas_refusal(self):
        original = self.core.call
        changed = dict(copy.deepcopy(self.core.value('layout/main')), future='concurrent')
        def call(method, params=None):
            if method == 'workspace.apply':
                self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': changed}], 'race')
            return original(method, params)
        self.core.call = call
        with self.assertRaises(VqroError): self.create()
        self.assertEqual(self.core.value('layout/main'), changed)
        self.assertFalse(self.core.transactions)
        self.assert_no_execution()

    def test_metadata_declares_only_requested_script_commands(self):
        for name in ('create', 'rename'):
            declaration = self.core.command_metadata['collections.' + name]
            self.assertEqual(declaration['execution'], {'script': True})
            for field in ('description', 'args_schema', 'examples', 'careful'):
                self.assertTrue(declaration[field])

    def test_no_ordinary_group_refuses_without_wrapping_or_focus(self):
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': {'view': 'a'}}], 'leaf')
        before = self.values()
        with self.assertRaises(VqroError) as caught: self.create()
        self.assertIn('layout main', caught.exception.data['next']['text'])
        self.assertIn('Tabs menu', caught.exception.data['next']['text'])
        self.assertEqual(self.values(), before)
        self.assertFalse(self.core.transactions)

    def test_unauthenticated_create_and_rename_refuse(self):
        created = self.create()
        before = self.values()
        self.core.who = None
        with self.assertRaises(VqroError): self.service.create({'layout': 'main', 'title': 'Other', 'agents': ['a']})
        with self.assertRaises(VqroError): self.service.rename({'stack_id': created['stack_id'], 'title': 'Other'})
        self.assertEqual(self.values(), before)

    def test_ended_remove_needs_no_confirmation(self):
        self.create()
        self.core.resources['a']['state'] = 'finished'
        result = self.service.remove(self.target())
        self.assertEqual(result['state'], 'removed')
        self.assert_no_execution()


if __name__ == '__main__':
    unittest.main()
