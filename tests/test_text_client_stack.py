"""Accessible Stack outline and compatible tabs, without a socket or native effects."""
import copy
import io
import json
from pathlib import Path
import unittest

from test_text_client_panels import client
import text


def stack_client():
    c = client({'items': [{'id': 'input', 'type': 'composer', 'command': 'fixture.send'}]})
    c.out, c.seen, c.focus_last = io.StringIO(), {}, None
    c.ws.entries['layout/main'] = {
        'presentation': 'stack', 'id': 'helpers', 'title': 'Helpers', 'active': 1,
        'tabs': [
            {'id': 'shell', 'title': 'Shell', 'node': {'view': 't'}},
            {'id': 'worker', 'title': 'Worker', 'expanded': True, 'node': {'view': 'p'}},
            {'id': 'settings', 'title': 'Collection settings', 'expanded': False,
             'node': {'view': 'settings'}},
        ]}
    c.ws.entries['view/t'] = {'kind': 'terminal', 'title': 'Shell'}
    c.ws.entries['view/settings'] = {'kind': 'panel', 'title': 'Settings', 'items': []}
    return c


class TextStack(unittest.TestCase):
    def test_named_outline_lists_every_child_not_only_fallback_active(self):
        c = stack_client()
        lines = '\n'.join(c.show())
        self.assertIn('stack Helpers (helpers)', lines)
        for title in ('Shell', 'Worker', 'Collection settings'):
            self.assertIn(title, lines)
        self.assertIn('collapsed', lines)
        self.assertEqual([leaf[0] for leaf in c.leaves()], ['t', 'p'])
        self.assertIn('layout_stack', text.FEATURES)

    def test_local_expand_collapse_and_title_focus_do_not_write_or_focus_composer(self):
        c = stack_client()
        original = copy.deepcopy(c.ws.entries)
        c.handle('stack focus helpers worker')
        self.assertEqual(c.ctx()['stack_entry_id'], 'worker')
        self.assertIsNone(c.shown)
        c.handle('stack collapse helpers worker')
        self.assertIn('worker', '\n'.join(c.show()))
        self.assertEqual(c.ctx()['stack_entry_id'], 'worker')
        self.assertEqual(c.ctx()['path'], [1])
        self.assertIsNone(c.shown)
        c.handle('stack expand helpers settings')
        self.assertEqual([leaf[0] for leaf in c.leaves()], ['t', 'settings'])
        self.assertEqual(c.ws.entries, original)
        other = stack_client()
        self.assertEqual([leaf[0] for leaf in other.leaves()], ['t', 'p'])

    def test_enter_focuses_same_body_and_collapse_invalidates_old_activation_rows(self):
        c = stack_client()
        c.handle('stack focus helpers worker')
        c.handle('stack enter helpers worker')
        c.handle('view')
        self.assertEqual(c.shown, 'p')
        self.assertTrue(c.listed)
        c.handle('stack collapse helpers worker')
        self.assertEqual(c.listed, [])
        self.assertIn('nothing listed', c.handle('do 1 accidental')[0])
        self.assertEqual(c.ctx()['stack_entry_id'], 'worker')

    def test_stack_navigation_and_missing_targets_never_guess(self):
        c = stack_client()
        c.handle('stack focus helpers shell')
        c.client_command('client.stack', {'action': 'next'}, c.ctx())
        self.assertEqual(c.ctx()['stack_entry_id'], 'worker')
        c.client_command('client.stack', {'action': 'prev'}, c.ctx())
        self.assertEqual(c.ctx()['stack_entry_id'], 'shell')
        before = c.ctx()
        self.assertIn('not found', ' '.join(c.handle('stack expand helpers missing')))
        self.assertEqual(c.ctx(), before)
        self.assertEqual(c.client_command('client.stack', {'action': 'future'}, {}), [])
        self.assertEqual(c.client_command('client.stack', {'action': 'focus'}, {}), [])  # text-only shorthand
        self.assertIn('Shell', '\n'.join(c.handle('stack choose helpers')))

    def test_stack_context_skips_stack_as_tab_group_and_uses_stable_occurrence(self):
        c = stack_client()
        root = c.ws.entries['layout/main']
        root['tabs'][1]['node'] = {'tabs': [{'title': 'Actual tab', 'node': {'view': 'p'}}]}
        c.handle('focus 2')
        ctx = c.ctx()
        self.assertEqual(ctx['stack_id'], 'helpers')
        self.assertEqual(ctx['stack_entry_id'], 'worker')
        self.assertEqual(ctx['stack_path'], [])
        self.assertEqual(ctx['tab_path'], [1])
        self.assertEqual(ctx['tab_index'], 0)
        self.assertEqual(ctx['occurrence'], {'entries': [{'stack_id': 'helpers', 'stack_entry_id': 'worker'}], 'view': 'p'})
        self.assertNotIn('tab_path', c.ctx(0))
        root['tabs'].insert(0, {'id': 'new', 'title': 'New', 'expanded': False, 'node': {'view': 'p'}})
        self.assertEqual(c.ctx(1)['occurrence'], ctx['occurrence'])

    def test_explicit_status_remains_textual_and_is_not_inferred_for_subtrees(self):
        c = stack_client()
        c.ws.entries['view/p']['title_right'] = '● needs answer'
        c.ws.entries['view/p']['title_right_style'] = 'warn'
        c.ws.entries['view/t']['resource'] = 'term'
        c.ws.resources['term'] = {'state': 'live', 'available': False}
        self.assertIn('● unavailable', '\n'.join(c.show()))
        self.assertIn('● needs answer', '\n'.join(c.show()))
        c.ws.entries['layout/main']['tabs'][1]['node'] = {'split': 'h', 'children': [{'view': 'p'}]}
        self.assertNotIn('● needs answer', '\n'.join(c.show()))

    def test_body_focus_survives_reorder_and_live_publication(self):
        c = stack_client()
        c.handle('focus 2')
        before = c.ctx()['occurrence']
        root = c.ws.entries['layout/main']
        root['tabs'].reverse()
        c.settle_window()
        self.assertEqual(c.ctx()['occurrence'], before)
        c.ws.live['p'] = {'items': [{'text': 'streaming output'}]}
        c.settle_window()
        self.assertEqual(c.ctx()['occurrence'], before)

    def test_exact_focus_selector_refuses_view_only_ambiguity(self):
        c = stack_client()
        c.ws.entries['layout/main']['tabs'][0]['node'] = {'view': 'p'}
        selector = {'entries': [{'stack_id': 'helpers', 'stack_entry_id': 'worker'}], 'view': 'p'}
        self.assertIn('ambiguous', ' '.join(c.client_command('client.focus', {'view': 'p'}, c.ctx())))
        c.client_command('client.focus', {'occurrence': selector}, c.ctx())
        self.assertEqual(c.ctx()['stack_entry_id'], 'worker')
        self.assertIsNone(c.shown)
        c.handle('stack collapse helpers worker')
        self.assertIn('not visible', ' '.join(c.client_command('client.focus', {'occurrence': selector}, c.ctx())))
        c.client_command('client.stack', {'action': 'reveal', 'occurrence': selector}, {})
        self.assertEqual(c.ctx()['stack_entry_id'], 'worker')

    def test_menu_surfaces_keep_structural_targets_and_exact_leaf_occurrences(self):
        c = stack_client()
        contexts = []
        c.ws.menu_entries = lambda where, ctx: contexts.append((where, ctx)) or []
        c.handle('focus 2')
        c.handle('menu stack')
        where, ctx = contexts[-1]
        self.assertEqual(where, 'stack')
        self.assertEqual(ctx['stack_path'], [])
        self.assertEqual(ctx['stack_id'], 'helpers')
        self.assertIsNone(ctx['occurrence'])
        self.assertNotIn('stack_entry_id', ctx)
        c.handle('menu stack_child')
        self.assertEqual(contexts[-1][1]['occurrence'], {'entries': [{'stack_id': 'helpers', 'stack_entry_id': 'worker'}], 'view': 'p'})
        c.ws.entries['layout/main']['tabs'][1]['node'] = {'split': 'h', 'children': [{'view': 'p'}, {'view': 'settings'}]}
        c.handle('stack focus helpers worker')
        c.handle('menu stack_child')
        ctx = contexts[-1][1]
        self.assertIsNone(ctx['occurrence'])
        self.assertEqual(ctx['stack_entry_id'], 'worker')
        self.assertEqual(ctx['path'], [1])

    def test_nested_selector_qualifies_container_local_entry_ids(self):
        c = stack_client()
        root = c.ws.entries['layout/main']
        root['tabs'][1]['node'] = {'presentation': 'stack', 'id': 'nested', 'title': 'Nested', 'tabs': [
            {'id': 'worker', 'title': 'Again', 'node': {'view': 'p'}}]}
        c.handle('focus 2')
        selector = {'entries': [{'stack_id': 'helpers', 'stack_entry_id': 'worker'},
                                {'stack_id': 'nested', 'stack_entry_id': 'worker'}], 'view': 'p'}
        self.assertEqual(c.ctx()['occurrence'], selector)
        c.handle('stack collapse helpers worker')
        c.client_command('client.stack', {'action': 'enter', 'occurrence': selector}, {})
        self.assertEqual(c.ctx()['occurrence'], selector)
        root['tabs'][1]['node']['tabs'][0]['node'] = {'split': 'h', 'children': [{'view': 'p'}, {'view': 'p'}]}
        self.assertIn('ambiguous', ' '.join(c.client_command('client.focus', {'occurrence': selector}, {})))

    def test_reveal_refuses_an_inactive_ordinary_tab_without_changing_it(self):
        c = stack_client()
        stack = c.ws.entries['layout/main']
        c.ws.entries['layout/main'] = {'tabs': [{'title': 'Other', 'node': {'view': 'settings'}},
                                               {'title': 'Stack', 'node': stack}], 'active': 0}
        before = copy.deepcopy(c.ws.entries)
        result = c.client_command('client.stack', {'action': 'reveal', 'stack_id': 'helpers', 'entry_id': 'worker'}, {})
        self.assertIn('not visible', ' '.join(result))
        self.assertEqual(c.ws.entries, before)
        self.assertFalse(getattr(c, 'stack_open', {}))

    def test_reply_focus_and_contributed_menu_actions_use_exact_targets(self):
        c = stack_client()
        c.ws.entries['layout/main']['tabs'][0]['node'] = {'view': 'p'}
        c.focus_body(0)
        class Wire:
            focus = {'view': 'p'}
            def call(self, *_):
                return {'client': {'focus': self.focus}}
        c.vqro = Wire()
        c.load_snapshot = lambda: None
        self.assertIn('ambiguous', ' '.join(c.invoke('fixture.focus', {}, c.ctx())))
        self.assertEqual(c.focus, 0)
        c.vqro.focus = {'occurrence': {'entries': [{'stack_id': 'helpers', 'stack_entry_id': 'worker'}], 'view': 'p'}}
        c.invoke('fixture.focus', {}, c.ctx())
        self.assertEqual(c.focus, 1)
        calls = []
        c.ws.menu_entries = lambda *_: [{'label': 'Convert', 'command': 'fixture.convert'}]
        c.invoke = lambda name, args, ctx: calls.append((name, ctx)) or []
        c.handle('menu stack 1')
        self.assertEqual(calls[0][0], 'fixture.convert')
        self.assertIsNone(calls[0][1]['occurrence'])
        self.assertNotIn('stack_entry_id', calls[0][1])

    def test_shared_two_window_fixture_has_independent_local_expansion(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/client/stack.json').read_text())['local_expansion']
        root = {'presentation': 'stack', 'id': 's', 'title': 'Shared', 'tabs': [dict(e, title=e['id'], node={'view': e['id']})
                                                                               for e in fixture['entries']]}
        saved = copy.deepcopy(root)
        for window in fixture['windows']:
            c = stack_client()
            c.ws.entries['layout/main'] = root
            for entry, expanded in window['overrides'].items():
                c.handle(f"stack {'expand' if expanded else 'collapse'} s {entry}")
            expected = [entry['id'] for entry, rows in zip(fixture['entries'], window['body_rows']) if rows]
            self.assertEqual([leaf[0] for leaf in c.leaves()], expected)
        self.assertEqual(root, saved)

    def test_repeated_view_occurrences_have_distinct_contexts(self):
        c = stack_client()
        root = c.ws.entries['layout/main']
        root['tabs'][0]['node'] = {'view': 'p'}
        self.assertNotEqual(c.ctx(0)['occurrence'], c.ctx(1)['occurrence'])

    def test_repeated_composer_controls_and_drafts_survive_hide_independently(self):
        c = stack_client()
        c.ws.entries['layout/main']['tabs'][0]['node'] = {'view': 'p'}
        c.handle('view 1')
        first = c.composer(c.listed[0])
        first['editor'].insert('first draft')
        c.handle('view 2')
        second = c.composer(c.listed[0])
        self.assertIsNot(first, second)
        self.assertEqual(second['editor'].string(), '')
        second['editor'].insert('second draft')
        c.handle('stack collapse helpers shell')
        self.assertEqual(c.reconcile_composers(), [])
        c.handle('stack expand helpers shell')
        c.handle('view 1')
        self.assertIs(c.composer(c.listed[0]), first)
        self.assertEqual(first['editor'].string(), 'first draft')

    def test_collapse_other_child_does_not_steal_body_focus(self):
        c = stack_client()
        c.handle('focus 2')
        before = c.ctx()['occurrence']
        c.handle('stack collapse helpers shell')
        self.assertEqual(c.ctx()['occurrence'], before)
        self.assertIsNone(getattr(c, 'stack_focus', None))

    def test_switching_layouts_hides_rather_than_retires_occurrence_drafts(self):
        c = stack_client()
        c.handle('view 2')
        state = c.composer(c.listed[0])
        state['editor'].insert('retained')
        c.ws.entries['layout/other'] = {'view': 'settings'}
        c.client_command('client.layout', {'layout': 'other'}, {})
        c.settle_window()
        self.assertEqual(c.reconcile_composers(), [])
        self.assertIn(state, c.composers.values())

    def test_shared_collapse_and_layout_switch_refuse_stale_rows(self):
        c = stack_client()
        c.handle('view 2')
        c.ws.entries['layout/main']['tabs'][1]['expanded'] = False
        c.settle_window()
        self.assertIn('hidden', c.handle('do 1 accidental')[0])
        c.ws.entries['layout/main']['tabs'][1]['expanded'] = True
        c.handle('view 2')
        c.ws.entries['layout/other'] = {'view': 'settings'}
        c.client_command('client.layout', {'layout': 'other'}, {})
        self.assertIn('nothing listed', c.handle('do 1 accidental')[0])

    def test_title_focus_refuses_stale_composer_activation(self):
        c = stack_client()
        c.handle('view 2')
        c.handle('stack focus helpers worker')
        self.assertIn('nothing listed', c.handle('do 1 accidental')[0])

    def test_unknown_presentation_keeps_the_old_tabs_behavior(self):
        c = stack_client()
        c.ws.entries['layout/main']['presentation'] = 'future'
        self.assertEqual([leaf[0] for leaf in c.leaves()], ['p'])
        self.assertIn('tabs:', '\n'.join(c.show()))
        self.assertNotIn('stack Helpers', '\n'.join(c.show()))

    def test_overrides_retire_on_removal_so_restored_id_uses_saved_default(self):
        c = stack_client()
        root = c.ws.entries['layout/main']
        c.handle('stack collapse helpers worker')
        removed = root['tabs'].pop(1)
        c.settle_window()
        root['tabs'].append(removed)
        c.settle_window()
        self.assertIn('p', [leaf[0] for leaf in c.leaves()])

    def test_frozen_occurrence_navigation_context_and_reply_fixtures(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/client/stack-occurrence.json').read_text())
        def prepared(tree):
            c = stack_client()
            c.ws.entries['layout/main'] = copy.deepcopy(tree)
            c.ws.versions['layout/main'] = 7
            c.ws.entries['view/a'] = {'kind': 'panel', 'title': 'View title', 'items': []}
            return c
        for case in fixture['cases']:
            with self.subTest(case=case['name']):
                c = prepared(fixture['tree'])
                if case.get('reorder'):
                    c.ws.entries['layout/main']['children'].reverse()
                args = {key: case[key] for key in ('view', 'occurrence') if key in case}
                result = c.client_command('client.focus', args, {})
                if 'expected' in case:
                    self.assertIn(case['expected'], ' '.join(result))
                else:
                    self.assertEqual(c.ctx()['path'], case['path'])
        for case in fixture['contexts']:
            c = prepared(fixture['tree'])
            leaves = c.leaves()
            index = next(i for i, leaf in enumerate(leaves) if leaf[1] == case['path'])
            ctx = c.ctx(index)
            self.assertEqual({key: ctx[key] for key in case['expected']}, case['expected'])
        for key in ('nested', 'duplicate_inside_entry'):
            case = fixture[key]
            c = prepared(case['tree'])
            result = c.client_command('client.focus', {'view': case['view'], 'occurrence': case['occurrence']}, {})
            if 'expected' in case:
                self.assertIn(case['expected'], ' '.join(result))
            else:
                self.assertEqual(c.ctx()['path'], case['path'])
        for case in fixture['menu_contexts']:
            expected = case['context']
            layout = expected['layout']
            c = prepared(fixture['nested']['tree'] if layout == 'nested' else fixture['tree'])
            if layout != 'main':
                c.ws.entries[f'layout/{layout}'] = c.ws.entries.pop('layout/main')
                c.window.show(c.ws, layout)
            c.ws.versions[f'layout/{layout}'] = expected['layout_version']
            entry_id = expected.get('stack_entry_id', 'item')
            c.stack_focus = (layout, expected['stack_id'], entry_id)
            contexts = []
            c.ws.menu_entries = lambda where, ctx: contexts.append(ctx) or []
            c.menu_lines(case['where'])
            self.assertEqual({key: contexts[-1][key] for key in expected}, expected)
        # Reveal MUST precede Focus in the exact reply, even when B starts collapsed.
        c = prepared(fixture['tree'])
        c.ws.entries['layout/main']['children'][1]['tabs'][0]['expanded'] = False
        class Wire:
            def call(self, *_):
                return fixture['replies'][0]
        c.vqro = Wire()
        c.load_snapshot = lambda: None
        c.invoke('fixture.reply', {}, c.ctx())
        self.assertEqual(c.ctx()['stack_id'], 'B')
        self.assertEqual(c.ctx()['occurrence'], fixture['replies'][0]['client']['focus']['occurrence'])

    def test_frozen_status_sources_keep_entry_title_and_do_not_guess_state(self):
        cases = json.loads((Path(__file__).parent / 'fixtures/client/stack.json').read_text())['title_status']
        for case in cases:
            with self.subTest(case=case['name']):
                c = stack_client()
                node = {'view': 'p'} if case['view'] else {'split': 'h', 'children': [{'view': 'p'}]}
                entry = dict(case['entry'], id='entry', node=node)
                c.ws.entries['layout/main']['tabs'] = [entry]
                if case['view']:
                    c.ws.entries['view/p'] = dict(case['view'], resource='r')
                c.ws.resources['r'] = case['resource'] or {}
                line = next(line for line in c.show() if '[entry]' in line)
                self.assertIn(case['expected']['title'], line)
                if case['expected']['status']:
                    self.assertIn('● ' + case['expected']['status'], line)
                else:
                    self.assertNotIn('●', line)

    def test_frozen_fixture_single_list_renders_in_unmodified_legacy_walker(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/client/stack.json').read_text())
        root = fixture['validation']['valid']
        # The pre-Stack text-client walk: unknown metadata is ignored, active selects one child.
        def old_views(node):
            if 'view' in node:
                return [node['view']]
            if 'children' in node:
                return [v for child in node['children'] for v in old_views(child)]
            if node.get('tabs'):
                return old_views(node['tabs'][node.get('active', 0)].get('node', {}))
            return []
        self.assertEqual(old_views(root), ['a'])
        changed = copy.deepcopy(root)
        changed['active'] = 1
        self.assertEqual(old_views(changed), ['b'])
        occurrence = json.loads((Path(__file__).parent / 'fixtures/client/stack-occurrence.json').read_text())
        for case in occurrence['legacy_fallback']:
            self.assertEqual(old_views(case['tree']), [case['expected_view']])
            self.assertEqual(len(case['tree']['tabs']), case['expected_tab_count'])
        c = stack_client()
        c.ws.entries['layout/main'] = copy.deepcopy(root)
        self.assertIn('stack Stack (s)', '\n'.join(c.show()))
        self.assertEqual([leaf[0] for leaf in c.leaves()], ['b'])
        self.assertEqual(text.model_views(root), ['a', 'b'])


if __name__ == '__main__':
    unittest.main()
