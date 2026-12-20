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
        self.assertIsInstance(ctx['occurrence'], list)
        self.assertIn('worker', ctx['occurrence'])
        self.assertNotIn('tab_path', c.ctx(0))
        root['tabs'].insert(0, {'id': 'new', 'title': 'New', 'expanded': False, 'node': {'view': 'p'}})
        self.assertEqual(c.ctx(1)['occurrence'], ctx['occurrence'])

    def test_explicit_status_remains_textual_and_is_not_inferred_for_subtrees(self):
        c = stack_client()
        c.ws.entries['view/p']['title_right'] = '● needs answer'
        c.ws.entries['view/p']['title_right_style'] = 'warn'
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
        c = stack_client()
        c.ws.entries['layout/main'] = copy.deepcopy(root)
        self.assertIn('stack Stack (s)', '\n'.join(c.show()))
        self.assertEqual([leaf[0] for leaf in c.leaves()], ['b'])
        self.assertEqual(text.model_views(root), ['a', 'b'])


if __name__ == '__main__':
    unittest.main()
