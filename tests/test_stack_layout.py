"""Stack is an ordered layout container, not an ordinary tab launch/close target."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_workspace_tabs import Core, load
from vqro_ext import VqroError, first_tabs, views_in
from vqro_placement import prepare


def fixture_core():
    core = Core()
    core.apply([{'op': 'set', 'key': 'view/' + view, 'value': {'kind': 'panel'}} for view in ('a', 'b')], 'views')
    return core


def stack():
    return {'presentation': 'stack', 'id': 's', 'title': 'Stack', 'active': 0, 'tabs': [
        {'id': 'a', 'title': 'A', 'expanded': False, 'node': {'view': 'a'}},
        {'id': 'b', 'title': 'B', 'expanded': True, 'node': {'view': 'b'}}]}


class StackLayoutTests(unittest.TestCase):
    def test_first_tabs_skips_stack_but_finds_real_group_below_it(self):
        root = stack()
        self.assertIsNone(first_tabs(root))
        group = {'tabs': [{'title': 'nested', 'node': {'view': 'c'}}]}
        root['tabs'][1]['node'] = group
        self.assertIs(first_tabs(root), group)

    def test_all_references_include_collapsed_and_nested_children(self):
        self.assertEqual(views_in(stack()), ['a', 'b'])

    def test_legacy_tab_placement_refuses_stack_before_any_effect(self):
        core = fixture_core()
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': stack()}], 'fixture')
        with self.assertRaises(VqroError):
            prepare(core, {'placement': {'where': 'tab', 'layout': 'main', 'path': [], 'expect': 1}})
        self.assertFalse(core.calls)

    def test_legacy_tab_close_and_move_cannot_target_stack(self):
        core = fixture_core()
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': stack()}], 'fixture')
        tabs = load(core, 'tabs')['tabs']
        args = {'context': {'layout': 'main', 'layout_version': 1, 'tab_path': [], 'tab_index': 0}}
        before = copy.deepcopy(core.entries)
        with self.assertRaises(VqroError):
            tabs['tab_target'](args)
        self.assertEqual(core.entries, before)

    def test_group_picker_walks_through_stack_without_offering_it(self):
        core = Core()
        tabs = load(core, 'tabs')['tabs']
        root = stack()
        root['tabs'][0]['node'] = {'tabs': [{'title': 'nested', 'node': {'view': 'a'}}]}
        self.assertEqual([path for path, _ in tabs['group_paths'](root)], [[0]])

    def test_legacy_pane_close_under_stack_refuses_without_spawn_or_stop(self):
        core = fixture_core()
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': stack()}], 'fixture')
        panes = load(core, 'panes')['panes']
        before = copy.deepcopy(core.entries)
        with self.assertRaises(VqroError):
            panes['target']({'context': {'layout': 'main', 'layout_version': 1, 'path': [0], 'view': 'a'}})
        self.assertEqual(core.entries, before)
        self.assertFalse(core.calls)

    def test_explicit_occurrence_context_allows_safe_pane_edits_but_not_membership_close(self):
        core = fixture_core()
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': stack()}], 'fixture')
        panes = load(core, 'panes')['panes']
        args = {'context': {'layout': 'main', 'layout_version': 1, 'path': [0], 'view': 'a',
                            'stack_id': 's', 'stack_entry_id': 'a'}}
        self.assertEqual(panes['target'](args)[0]['view'], 'a')
        with self.assertRaises(VqroError):
            panes['close'](args)
        self.assertFalse(core.calls)

    def test_close_ended_and_runtime_annotations_do_not_rewrite_stack_membership(self):
        core = fixture_core()
        for view in ('a', 'b'):
            core.entries['view/' + view]['value']['resource'] = view
            core.resources[view] = {'id': view, 'kind': 'terminal', 'state': 'finished'}
        tabs = load(core, 'tabs')['tabs']
        root = stack()
        before = copy.deepcopy(root)
        tabs['prune_ended'](root, tabs['Shell']())
        tabs['mark_ended'](root)
        self.assertEqual(root, before)
        self.assertFalse(core.calls)

    def test_move_cannot_use_a_stack_as_destination_tab_group(self):
        core = fixture_core()
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': {'tabs': [
            {'title': 'source', 'node': {'view': 'a'}}]}},
            {'op': 'set', 'key': 'layout/other', 'value': stack()}], 'fixture')
        tabs = load(core, 'tabs')['tabs']
        args = {'context': {'layout': 'main', 'layout_version': 1, 'tab_path': [], 'tab_index': 0},
                'destination': 'other', 'destination_version': 1, 'destination_path': []}
        before = copy.deepcopy(core.entries)
        with self.assertRaises(VqroError):
            tabs['move_to_group'](args)
        self.assertEqual(core.entries, before)
        self.assertFalse(core.calls)

    def test_workspace_add_tab_wraps_stack_instead_of_appending_an_invalid_child(self):
        core = fixture_core()
        root = stack()
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
        workspaces = load(core, 'workspaces')['workspaces']
        ops = workspaces['add_tab']('main', {'id': 'new', 'kind': 'terminal', 'argv': ['sh']})
        result = next(op['value'] for op in ops if op['key'] == 'layout/main')
        self.assertEqual(result['tabs'][0]['node'], root)
        self.assertEqual(result['tabs'][1]['node'], {'view': 'term-new'})

    def test_workspace_frame_does_not_clone_stack_identity_into_another_layout(self):
        core = fixture_core()
        workspaces = load(core, 'workspaces')['workspaces']
        tabs = {'tabs': [{'title': 'main', 'node': {'view': 'a'}}]}
        root = {'split': 'h', 'children': [stack(), copy.deepcopy(tabs)]}
        self.assertEqual(workspaces['frame'](root, tabs), tabs)

    def test_sidebar_group_discovery_skips_stack_but_keeps_nested_group_path(self):
        from test_sidebar_tree import load as load_sidebar
        sidebar, _ = load_sidebar()
        root = stack()
        self.assertIsNone(sidebar['first_tabs_path'](root))
        root['tabs'][0]['node'] = {'tabs': [{'title': 'nested', 'node': {'view': 'a'}}]}
        self.assertEqual(sidebar['first_tabs_path'](root)[0], [0])

    def test_scratch_does_not_claim_or_clean_user_stack(self):
        import vqro_scratch
        core = fixture_core()
        root = stack()
        self.assertFalse(vqro_scratch.empty(core, root))
        result = vqro_scratch.shell_tree(core, root, {'title': 'new', 'node': {'view': 'new'}})
        self.assertEqual(result['tabs'][0]['node'], root)

    def test_rearrangement_cannot_move_whole_stack_from_a_child_pane_label(self):
        core = fixture_core()
        root = {'split': 'h', 'children': [{'view': 'b'}, stack()], 'sizes': [1, 1]}
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
        panes = load(core, 'panes')['panes']
        args = {'context': {'layout': 'main', 'layout_version': 1, 'path': [1, 0], 'view': 'a',
                            'stack_id': 's', 'stack_entry_id': 'a'}}
        with self.assertRaises(VqroError):
            panes['swap'](args)
        self.assertEqual(core.value('layout/main'), root)

    def test_explicit_pane_rearrangement_stays_inside_entry_subtree(self):
        core = fixture_core()
        root = stack()
        root['tabs'][0]['node'] = {'split': 'h', 'children': [{'view': 'a'}, {'view': 'b'}], 'sizes': [1, 1]}
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
        panes = load(core, 'panes')['panes']
        args = {'context': {'layout': 'main', 'layout_version': 1, 'path': [0, 0], 'view': 'a',
                            'stack_id': 's', 'stack_entry_id': 'a'}}
        panes['swap'](args)
        result = core.value('layout/main')
        self.assertEqual(result['tabs'][0]['node']['children'], [{'view': 'b'}, {'view': 'a'}])
        self.assertEqual(result['tabs'][1], root['tabs'][1])
        self.assertEqual(result['id'], root['id'])

    def test_legacy_and_child_resize_cannot_reach_above_stack_boundary(self):
        core = fixture_core()
        root = {'split': 'h', 'children': [{'view': 'b'}, stack()], 'sizes': [1, 1]}
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
        panes = load(core, 'panes')['panes']
        for context in ({}, {'stack_id': 's', 'stack_entry_id': 'a'}):
            with self.assertRaises(VqroError):
                panes['resize']({'dir': 'right', 'context': dict(context, layout='main', path=[1, 0], view='a')})
        self.assertEqual(core.value('layout/main'), root)

    def test_legacy_pane_kill_context_under_stack_is_refused_before_effect(self):
        core = fixture_core()
        core.resources['a'] = {'id': 'a', 'kind': 'terminal', 'state': 'live'}
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': stack()}], 'fixture')
        panes = load(core, 'panes')['panes']
        with self.assertRaises(VqroError):
            panes['kill']({'context': {'layout': 'main', 'path': [0], 'view': 'a', 'kind': 'terminal', 'resource': 'a'}})
        self.assertFalse(core.calls)
        self.assertEqual(core.resources['a']['state'], 'live')

    def test_tabs_show_refuses_ambiguous_repeated_view_before_writing(self):
        core = fixture_core()
        a, b = stack(), stack()
        a['id'], b['id'] = 'A', 'B'
        root = {'split': 'h', 'children': [a, b]}
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
        tabs = load(core, 'tabs')['tabs']
        before = copy.deepcopy(core.entries)
        with self.assertRaises(VqroError):
            tabs['show']('a', 'A', args={'context': {'layout': 'main'}})
        self.assertEqual(core.entries, before)
        self.assertFalse(core.calls)

    def test_tabs_show_returns_the_exact_occurrence_selector(self):
        core = fixture_core()
        a, b = stack(), stack()
        a['id'], b['id'] = 'A', 'B'
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': {'split': 'h', 'children': [a, b]}}], 'fixture')
        tabs = load(core, 'tabs')['tabs']
        selector = {'entries': [{'stack_id': 'B', 'stack_entry_id': 'a'}], 'view': 'a'}
        result = tabs['show']('a', 'A', args={'context': {'layout': 'main', 'occurrence': selector}})
        self.assertEqual(result['client']['focus'], {'view': 'a', 'occurrence': selector})
        self.assertEqual(result['client']['reveal'], {'occurrence': selector})

    def test_public_terminal_view_show_keeps_noncanonical_view_and_occurrence(self):
        for explicit in (False, True):
            core = fixture_core()
            core.entries['view/a']['value'] = {'kind': 'terminal', 'resource': 'r1'}
            core.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'state': 'live', 'available': True}
            root = stack()
            core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
            tabs = load(core, 'tabs')['tabs']
            selector = {'entries': [{'stack_id': 's', 'stack_entry_id': 'a'}], 'view': 'a'}
            args = {'view': 'a', 'context': {'layout': 'main'}}
            if explicit:
                args['occurrence'] = selector
            else:
                args['context']['occurrence'] = selector
            result = tabs['show_cmd'](args)
            self.assertEqual(result['client']['focus'], {'view': 'a', 'occurrence': selector})
            self.assertEqual(result['client']['reveal'], {'occurrence': selector})
            self.assertEqual(core.value('layout/main'), root)
            self.assertIsNone(core.value('view/term-r1'))
            self.assertEqual(core.value('view/a'), {'kind': 'terminal', 'resource': 'r1'})
            self.assertFalse(core.calls)

    def test_public_pane_extraction_recomputes_destination_selector(self):
        from vqro_ext import select_occurrence
        for command in ('break_out', 'move'):
            core = fixture_core()
            core.apply([{'op': 'set', 'key': 'view/c', 'value': {'kind': 'panel'}}], 'fixture')
            container = {'presentation': 'stack', 'id': 's', 'title': 'Stack', 'tabs': [
                {'id': 'e', 'title': 'Entry', 'future': 'keep', 'node': {
                    'split': 'h', 'children': [{'view': 'a'}, {'view': 'b'}]}}]}
            root = {'tabs': [{'title': 'Stack tab', 'node': container}, {'title': 'Other', 'node': {'view': 'c'}}]}
            core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
            panes = load(core, 'panes')['panes']
            old = {'entries': [{'stack_id': 's', 'stack_entry_id': 'e'}], 'view': 'a'}
            context = {'layout': 'main', 'layout_version': 1, 'path': [0, 0, 0], 'view': 'a',
                       'tab_path': [], 'tab_index': 0, 'stack_id': 's', 'stack_entry_id': 'e', 'occurrence': old}
            result = panes[command]({'context': context, 'to': 2})
            focus = result['client']['focus']
            self.assertEqual(focus['occurrence'], {'entries': [], 'view': 'a'})
            selected = select_occurrence(core.value('layout/main'), 'a', focus['occurrence'])
            self.assertIsNotNone(selected)
            with self.assertRaises(VqroError):
                select_occurrence(core.value('layout/main'), 'a', old)
            self.assertEqual(core.value('layout/main')['tabs'][0]['node']['tabs'][0]['future'], 'keep')
            self.assertFalse(core.calls)

    def test_ambiguous_pane_extraction_refuses_before_mutation(self):
        for command in ('break_out', 'move'):
            core = fixture_core()
            container = {'presentation': 'stack', 'id': 's', 'title': 'Stack', 'tabs': [
                {'id': 'e', 'title': 'Entry', 'node': {'split': 'h', 'children': [{'view': 'a'}, {'view': 'b'}]}}]}
            root = {'tabs': [{'title': 'Stack tab', 'node': container}, {'title': 'Existing A', 'node': {'view': 'a'}}]}
            core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
            panes = load(core, 'panes')['panes']
            context = {'layout': 'main', 'layout_version': 1, 'path': [0, 0, 0], 'view': 'a',
                       'tab_path': [], 'tab_index': 0, 'stack_id': 's', 'stack_entry_id': 'e',
                       'occurrence': {'entries': [{'stack_id': 's', 'stack_entry_id': 'e'}], 'view': 'a'}}
            before = copy.deepcopy(core.entries)
            with self.assertRaises(VqroError):
                panes[command]({'context': context, 'to': 2})
            self.assertEqual(core.entries, before)
            self.assertFalse(core.calls)

    def test_public_move_on_root_stack_refuses_normally_without_tab_context(self):
        for split_child in (False, True):
            core = fixture_core()
            root = stack()
            if split_child:
                root['tabs'][0]['node'] = {'split': 'h', 'children': [{'view': 'a'}, {'view': 'b'}]}
            core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'fixture')
            panes = load(core, 'panes')['panes']
            args = {'context': {'layout': 'main', 'layout_version': 1, 'path': [0, 0] if split_child else [0],
                                'view': 'a', 'stack_id': 's', 'stack_entry_id': 'a'}}
            with self.assertRaises(VqroError):
                panes['move'](args)
            self.assertEqual(core.value('layout/main'), root)
            self.assertFalse(core.calls)

    def test_public_tab_close_and_move_refuse_stack_without_effects(self):
        core = fixture_core()
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': stack()},
                    {'op': 'set', 'key': 'layout/other', 'value': {'tabs': [{'title': 'Other', 'node': {'view': 'b'}}]}}], 'fixture')
        tabs = load(core, 'tabs')['tabs']
        context = {'layout': 'main', 'layout_version': 1, 'tab_path': [], 'tab_index': 0}
        before = copy.deepcopy(core.entries)
        with self.assertRaises(VqroError):
            tabs['close_tab']({'context': context})
        with self.assertRaises(VqroError):
            tabs['move_to_group']({'context': context, 'destination': 'other', 'destination_version': 1, 'destination_path': []})
        self.assertEqual(core.entries, before)
        self.assertFalse(core.calls)

    def test_restore_locations_retain_collapsed_occurrence_context(self):
        from agent_restore import elsewhere_locations
        core = fixture_core()
        core.entries['view/a']['value']['resource'] = 'resource'
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': stack()}], 'fixture')
        locations = elsewhere_locations(core.entries, 'resource')
        self.assertEqual(len(locations), 1)
        context = locations[0]['context']
        self.assertEqual((context['path'], context['stack_path'], context['stack_id'], context['stack_entry_id']),
                         ([0], [], 's', 'a'))
