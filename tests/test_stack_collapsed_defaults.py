"""Collapsed-default policy over public in-memory primitives; no processes, sockets or threads."""
import copy
import unittest
from unittest import mock

from test_workspace_tabs import Core
import test_stack_groups as groups
import test_stack_policy as policy
import agent_collections as collections
from collections_state import entry, restore_membership_ops, walk
from vqro_placement import place


NOTE = 'collections: collapse children by default (undo restores)'


def stack(sid, *children):
    return {'presentation': 'stack', 'id': sid, 'title': sid, 'tabs': list(children)}


def child(cid, *, expanded=True):
    return {'id': cid, 'title': cid, 'expanded': expanded, 'size': {'cells': 28},
            'min_rows': 6, 'future': {'keep': 1}, 'node': {'view': cid}}


class CollapsedDefaults(unittest.TestCase):
    def migration(self):
        fn = getattr(collections, 'migrate_collapsed_defaults', None)
        self.assertTrue(callable(fn), 'collections must provide its one-time shared-default migration')
        return fn

    def test_entry_factory_collapses_but_retains_declared_body_request(self):
        value = entry(Core(), 'p', 'Panel')
        self.assertIs(value['expanded'], False)
        self.assertEqual(value['size'], {'cells': 14})
        self.assertEqual(value['min_rows'], 6)

    def test_actual_launch_placement_only_collapses_the_new_child(self):
        core = Core()
        original = stack('s', child('old'))
        core.apply([{'op': 'set', 'key': 'view/old', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'layout/main', 'value': original}], 'fixture')
        result = place(core, 'new', 'New', {'kind': 'panel'}, {'placement': {
            'where': 'stack', 'layout': 'main', 'path': [], 'stack_id': 's', 'expect': 1}})
        rows = core.value('layout/main')['tabs']
        self.assertEqual(rows[0], original['tabs'][0], 'existing choice is not reset')
        self.assertIs(rows[1]['expanded'], False)
        self.assertEqual(rows[1]['size'], {'cells': 14})
        self.assertEqual(result['client'], {}, 'placement does not implicitly reveal/expand')

    def test_explicit_add_existing_starts_collapsed(self):
        core = policy.PolicyCore()
        service = collections.Collections(core)
        core.apply([{'op': 'set', 'key': 'view/p', 'value': {'kind': 'panel', 'title': 'Panel'}},
                    {'op': 'set', 'key': 'layout/main', 'value': stack('s')}], 'fixture')
        service.add_existing({'view': 'p', 'context': {
            'layout': 'main', 'layout_version': core.version('layout/main'), 'stack_id': 's'}})
        row = core.value('layout/main')['tabs'][0]
        self.assertIs(row['expanded'], False)
        self.assertEqual(row['min_rows'], 6)

    def test_observed_helpers_child_starts_collapsed(self):
        case = policy.StackPolicyTests()
        case.setUp()
        case.observe()
        self.assertIs(case.stack()['tabs'][0]['expanded'], False)

    def test_conversion_collapses_new_children_without_losing_sizes_or_unknown_metadata(self):
        case = groups.StackGroups()
        case.setUp()
        root = copy.deepcopy(case.original)
        root['tabs'][0].update(expanded=True, size={'cells': 28}, min_rows=6)
        case.set_root(root)
        case.invoke('tabs.convert_to_stack', case.context(tab_path=[]))
        rows = case.root()['tabs']
        self.assertTrue(all(row.get('expanded', True) is False for row in rows))
        self.assertEqual(rows[0]['size'], {'cells': 28})
        self.assertEqual(rows[0]['min_rows'], 6)
        self.assertEqual(rows[0]['future'], [1, 2])
        case.undo()
        self.assertEqual(case.root(), root)

    def test_move_into_stack_collapses_new_slot_and_preserves_body_request(self):
        case = groups.StackGroups()
        case.setUp()
        moving = dict(groups.tab('one'), id='same', expanded=True, size={'cells': 28}, min_rows=6, future=4)
        case.set_root({'split': 'h', 'children': [groups.stack('s', moving),
                       groups.stack('d', dict(groups.tab('dest'), id='same'))]})
        before = copy.deepcopy(case.root())
        case.invoke('tabs.move_stack_child', case.context(stack_path=[0], stack_id='s', stack_entry_id='same'),
                    destination='main', destination_version=case.core.version('layout/main'),
                    destination_path=[1], destination_stack_id='d')
        row = case.root()['children'][1]['tabs'][-1]
        self.assertIs(row['expanded'], False)
        self.assertNotEqual(row['id'], 'same')
        self.assertEqual((row['size'], row['min_rows'], row['future']), ({'cells': 28}, 6, 4))
        case.undo()
        self.assertEqual(case.root(), before)
        case.no_effects()

    def set_saved_choice(self, case, sid, choice):
        root = copy.deepcopy(case.core.value('layout/main'))
        node = next(node for node, _ in walk(root) if node.get('id') == sid)
        node['tabs'][0]['expanded'] = choice
        case.core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'explicit saved choice')

    def test_archive_moves_child_into_a_new_collapsed_slot(self):
        case = policy.StackPolicyTests()
        case.setUp()
        case.observe()
        self.set_saved_choice(case, case.stack()['id'], True)
        case.service.archive(case.target(confirm=True))
        archived = case.stack()['tabs'][0]
        self.assertIs(archived['expanded'], False)
        row = archived['node']['tabs'][0]
        self.assertIs(row['expanded'], False)
        self.assertEqual((row['size'], row['min_rows']), ({'cells': 14}, 6))

    def test_unarchive_moves_child_into_a_new_collapsed_slot(self):
        case = policy.StackPolicyTests()
        case.setUp()
        case.observe()
        case.service.archive(case.target(confirm=True))
        archived = case.stack()['tabs'][0]['node']
        cid, sid = archived['tabs'][0]['id'], archived['id']
        self.set_saved_choice(case, sid, True)
        case.service.unarchive({'context': {'layout': 'main',
            'layout_version': case.core.version('layout/main'), 'stack_id': sid, 'stack_entry_id': cid}})
        row = case.stack()['tabs'][0]
        self.assertEqual(row['id'], cid)
        self.assertIs(row['expanded'], False)
        self.assertEqual((row['size'], row['min_rows']), ({'cells': 14}, 6))

    def test_restore_membership_does_not_recreate_entry_or_change_either_saved_choice(self):
        for choice in (False, True):
            with self.subTest(choice=choice):
                case = policy.StackPolicyTests()
                case.setUp()
                case.observe()
                sid = case.stack()['id']
                root = copy.deepcopy(case.core.value('layout/main'))
                saved = next(node for node, _ in walk(root) if node.get('id') == sid)
                saved['tabs'][0]['expanded'] = choice
                case.core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'user choice')
                original = case.core.value('doc/agent-restore/views/agents-child')
                resource = policy.agent('child-restored', 'p:restored', 'child-session')
                case.core.resources[resource['id']] = resource
                restored = dict(original, resource=resource['id'], host=resource['host'], principal='p:restored')
                ops = restore_membership_ops(case.core, 'agents-child', original, restored, resource=resource)
                self.assertTrue(ops, 'exercise the real membership rebind hook')
                self.assertFalse(any(op['key'].startswith('layout/') for op in ops))
                case.core.apply(ops, 'native rebind annotation')
                self.assertEqual(case.core.value('layout/main'), root)

    def test_migration_one_transaction_per_layout_and_undo_never_rearms_it(self):
        migrate = self.migration()
        core = groups.MoveCore()
        a, b = child('a'), child('b')
        del b['expanded']
        nested = {'id': 'nested-slot', 'title': 'Nested', 'expanded': True,
                  'node': stack('inner', child('c'))}
        roots = {'main': stack('outer', a, b, nested), 'other': stack('other', child('c')),
                 'plain': {'view': 'a'}}
        core.apply([*[{'op': 'set', 'key': 'view/' + v, 'value': {'kind': 'panel'}} for v in ('a', 'b', 'c')],
                    *[{'op': 'set', 'key': 'layout/' + name, 'value': root} for name, root in roots.items()]], 'fixture')
        core.transactions.clear()
        migrate(core)
        self.assertEqual(len(core.transactions), 4, 'marker/plan, one transaction per changed layout, plan closure')
        marker_ops = core.transactions[0][1]
        self.assertEqual({op['key'] for op in marker_ops}, {collections.COLLAPSED_MIGRATION, collections.COLLAPSED_PLAN})
        marker = collections.COLLAPSED_MIGRATION
        self.assertEqual(core.value(marker), {'version': 1})
        self.assertEqual(core.value(collections.COLLAPSED_PLAN)['status'], 'done')
        self.assertEqual([note for _, _, note in core.transactions[1:-1]], [NOTE, NOTE])
        self.assertTrue(all(len(ops) == 1 and ops[0]['key'].startswith('layout/')
                            for _, ops, _ in core.transactions[1:-1]), 'layout Undo still has no journal keys')
        for name in ('main', 'other'):
            expected = copy.deepcopy(roots[name])
            for node, _ in walk(expected):
                if node.get('presentation') == 'stack':
                    for row in node['tabs']:
                        row['expanded'] = False
            self.assertEqual(core.value('layout/' + name), expected)
        self.assertEqual(core.value('layout/plain'), roots['plain'])
        migrate(core)
        self.assertEqual(len(core.transactions), 4, 'second startup is a no-op')
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': roots['main'],
                     'expect': core.version('layout/main')}], 'Undo migration')
        migrate(core)
        self.assertEqual(len(core.transactions), 5)
        self.assertEqual(core.value('layout/main'), roots['main'])
        self.assertEqual(core.value(marker), {'version': 1})
        self.assertFalse(any(method.startswith('resource.') for method, _ in core.calls))

    def test_fresh_install_only_marks_migration_and_later_choices_survive_startup(self):
        migrate = self.migration()
        core = groups.MoveCore()
        migrate(core)
        self.assertEqual(len(core.transactions), 2)
        self.assertEqual(core.value(collections.COLLAPSED_PLAN)['status'], 'done')
        self.assertFalse(any(op['key'].startswith('layout/') for _, ops, _ in core.transactions for op in ops))
        root = stack('s', child('a'))
        core.apply([{'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'layout/main', 'value': root}], 'later explicit choice')
        migrate(core)
        self.assertEqual(len(core.transactions), 3)
        self.assertEqual(core.value('layout/main'), root)

    def test_header_menu_contributes_generic_window_local_bulk_actions(self):
        core = policy.PolicyCore()
        with mock.patch.object(collections, 'Extension', return_value=core):
            collections.main()
        for action, label in [('expand_all', 'Expand all'), ('collapse_all', 'Collapse all')]:
            row = core.value('menu/collections.' + action.replace('_', '-'))
            self.assertIsInstance(row, dict)
            self.assertEqual(row['label'], label)
            self.assertEqual(row['where'], 'stack')
            self.assertEqual(row['command'], 'client.stack')
            self.assertEqual(row['args'], {'action': action})
            # The standard Stack menu context supplies the exact stack_id to client.stack.


if __name__ == '__main__':
    unittest.main()
