"""One occurrence ABI across SDK navigation, contexts, legacy fallback and actual bundled writers."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extensions'))
sys.path.insert(0, str(ROOT / 'tests'))
from vqro_ext import VqroError, layout_occurrences, select_occurrence, stack_menu_context
from test_workspace_tabs import Core, load


class StackFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = json.loads((ROOT / 'tests/fixtures/client/stack-occurrence.json').read_text())

    def test_one_row_heading_viewport_allocation_vectors(self):
        geometry = json.loads((ROOT / 'tests/fixtures/client/stack.json').read_text())
        self.assertEqual(geometry.get('heading_rows'), 1)
        cases = {case['name']: case for case in geometry['allocation']}
        for name in ('one-row-heading-collapsed', 'one-row-heading-weighted', 'one-row-heading-fixed-overflow'):
            case = cases[name]
            self.assertEqual(case['rows'], case['viewport_rows'] - geometry['heading_rows'])
            self.assertEqual(geometry['heading_rows'] + case['expected']['title_rows'][0], 1,
                             'first child title immediately follows the heading, with no blank row')
        self.assertEqual(cases['one-row-heading-weighted']['expected']['body_rows'], [7])
        self.assertEqual(cases['one-row-heading-fixed-overflow']['expected']['max_scroll'], 1)
        self.assertTrue(cases['one-row-heading-fixed-overflow']['expected']['overflow'])

    def test_repeated_nested_reordered_and_zoom_selectors(self):
        for case in self.f['cases'] + [self.f['nested'], self.f['duplicate_inside_entry']]:
            tree = copy.deepcopy(case.get('tree', self.f['tree']))
            if case.get('reorder'):
                tree['children'].reverse()
            with self.subTest(case=case.get('name', 'nested')):
                if 'expected' in case:
                    with self.assertRaises(VqroError):
                        select_occurrence(tree, case['view'], case.get('occurrence'))
                else:
                    selected = select_occurrence(tree, case['view'], case.get('occurrence'))
                    self.assertEqual(selected['path'], case['path'])
                    self.assertEqual(selected['occurrence'], case['occurrence'])

    def test_exact_leaf_and_menu_contexts(self):
        by_path = {tuple(c['path']): c for c in layout_occurrences(self.f['tree'])}
        for case in self.f['contexts']:
            self.assertEqual(dict(by_path[tuple(case['path'])], layout='main', layout_version=7), case['expected'])
        for case in self.f['menu_contexts']:
            expected = case['context']
            tree = self.f['nested']['tree'] if expected['layout'] == 'nested' else self.f['tree']
            actual = stack_menu_context(tree, expected['layout'], expected['layout_version'], expected['stack_path'], expected.get('stack_entry_id'))
            self.assertEqual(actual, expected)

    def test_legacy_fallback_uses_the_one_authoritative_tabs_list(self):
        for case in self.f['legacy_fallback']:
            tree = case['tree']
            self.assertEqual(len(tree['tabs']), case['expected_tab_count'])
            index = tree.get('active', 0)
            self.assertEqual(tree['tabs'][index]['node']['view'], case['expected_view'])
            self.assertEqual([index], case['expected_path'])

    def test_actual_editor_preserves_unknown_layout_and_tab_metadata(self):
        core = Core()
        core.apply([{'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'view/b', 'value': {'kind': 'panel'}}], 'fixture')
        tree = copy.deepcopy(self.f['legacy_fallback'][1]['tree'])
        tree['tabs'][0]['future'] = {'keep': True}
        core.apply([{'op': 'set', 'key': 'layout/main', 'value': tree}], 'fixture')
        tabs = load(core, 'tabs')['tabs']
        args = {'text': 'Renamed', 'context': {'layout': 'main', 'layout_version': 1, 'tab_path': [], 'tab_index': 0}}
        tabs['rename_tab'](args)
        result = core.value('layout/main')
        self.assertEqual(result['future'], tree['future'])
        self.assertEqual(result['presentation'], 'future')
        self.assertEqual(result['tabs'][0]['future'], {'keep': True})
        self.assertEqual(result['tabs'][0]['title'], 'Renamed')
        self.assertFalse(core.calls)

    def test_actual_multi_layout_editor_moves_stack_subtree_without_rebuilding_it(self):
        core = Core()
        stack = copy.deepcopy(self.f['tree']['children'][0])
        stack['future'] = {'keep': True}
        core.apply([{'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'view/b', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'layout/main', 'value': {'tabs': [{'title': 'Stack tab', 'node': stack}]}},
                    {'op': 'set', 'key': 'layout/other', 'value': {'tabs': [{'title': 'Other', 'node': {'view': 'b'}}]}}], 'fixture')
        tabs = load(core, 'tabs')['tabs']
        tabs['move_to_group']({'context': {'layout': 'main', 'layout_version': 1, 'tab_path': [], 'tab_index': 0},
                              'destination': 'other', 'destination_version': 1, 'destination_path': []})
        self.assertEqual(core.value('layout/other')['tabs'][1]['node'], stack)
        self.assertNotIn('A', [n.get('id') for n in [core.value('layout/main')]])
        self.assertFalse(any(name.startswith('resource.') for name, _ in core.calls))
