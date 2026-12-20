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
