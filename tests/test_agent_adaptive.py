"""One ordinary agent declaration, fitted locally by clients; no runtime or live core."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agents
import test_agent_pane as source


class AdaptiveAgent(unittest.TestCase):
    def setUp(self):
        self.fixture = source.AgentPane()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.core, self.app = self.fixture.core, self.fixture.agents
        self.resource = self.core.resources['r2']
        self.fixture.make_v0()
        self.values = {
            ('message', 'question'): {'position': 1, 'role': 'user', 'content': source.text('Please inspect'), 'final': True,
                                      'historical': True, 'history_label': 'retained history'},
            ('message', 'thinking'): {'position': 2, 'role': 'thought', 'content': source.text('Authorized retained reasoning'), 'final': True},
            ('tool', 'tool'): {'position': 3, 'title': 'bash', 'input': {'command': 'inspect'}, 'status': 'completed',
                              'content': source.text('Retained tool output\nsecond output line')},
            ('message', 'reply'): {'position': 4, 'role': 'assistant', 'content': source.text('Recent reply\nlast output'), 'final': True},
        }
        self.fixture.feed(source.snapshot(self.values, coverage='tail'))

    def panel(self):
        return self.app.panel(self.resource)

    def test_publication_matches_shared_client_example(self):
        fixture = Path(__file__).parent / 'fixtures/client/agent-adaptive.json'
        self.assertEqual(self.panel(), json.loads(fixture.read_text()))

    def test_tall_ordinary_agent_panes_do_not_enter_collection_density_by_width(self):
        adaptive = self.panel()['adaptive']
        self.assertEqual(adaptive['below_rows'], 18)
        self.assertNotIn('below_cols', adaptive,
                         'normal-width tall panes keep boxed input, footer and full transcript')
        self.assertEqual((adaptive['tail_rows'], adaptive['tail_group']), (10, 'agent-output'))

    def test_one_source_declares_profile_and_local_tail_not_a_second_composer(self):
        panel = self.panel()
        self.assertEqual(panel['adaptive'], {'below_rows': 18, 'tail_rows': 10, 'tail_group': 'agent-output'})
        self.assertNotIn('presentation', panel, 'axis semantics are producer-resolved, size fitting stays local')
        self.assertEqual(panel['view_modes']['values'], {'tools': 'summary', 'thinking': 'hide', 'system': 'show'})
        rows = list(source.all_rows(panel['items']))
        composers = [row for row in rows if row.get('type') == 'composer']
        self.assertEqual(len(composers), 1)
        self.assertTrue(composers[0]['id'].startswith('compose:'))
        reply = next(row for row in rows if row.get('id') == 'm:reply')
        self.assertEqual(reply['group'], 'agent-output')
        self.assertEqual(reply['text'], 'Recent reply\nlast output')
        groups = [row for row in panel['items'] if row.get('id', '').startswith('g:')]
        self.assertEqual(len(groups), 1, 'Summary is one collapsed Activity, not every inline step')
        self.assertFalse(groups[0]['expanded'])
        self.assertFalse(any(row.get('id') == 't:tool' for row in panel['items']))

    def test_show_is_explicit_and_hide_does_not_discard_retained_native_material(self):
        self.core.entries[agents.VIEW_PANE + 'r2'] = {'version': 1, 'value': {
            'thinking': 'hide', 'tools': 'summary', 'values': {'thinking': 'hide', 'tools': 'summary'}}}
        hidden = self.panel()
        self.assertNotIn('Authorized retained reasoning', json.dumps(hidden))
        retained = copy.deepcopy(self.app.conversations['r2'].view.entities)
        self.core.entries[agents.VIEW_PANE + 'r2']['value']['values'] = {'thinking': 'show', 'tools': 'show'}
        panel = self.panel()
        thought = next(row for row in panel['items'] if row.get('id') == 'th:thinking')
        self.assertIn('Authorized retained reasoning', thought['text'])
        tool = next(row for row in panel['items'] if row.get('id') == 't:tool')
        self.assertNotIn('presentation', tool)
        self.assertNotIn('fold', tool)
        self.assertNotIn('compact', tool)
        self.assertIn('Retained tool output', json.dumps(tool))
        inspect = next(item for item in tool['menu'] if item.get('command') == 'agents.tools')
        self.assertEqual(inspect['args'], {'resource': 'r2', 'selected_resource': 'r2', 'run': 'tool'})
        self.assertEqual(self.app.conversations['r2'].view.entities, retained)

    def test_startup_block_shows_in_adaptive_panes_as_oldest_fitted_output(self):
        # relay-109: `requires_absent: adaptive_panel@1` hid the start-up block in every adaptive
        # client once the TUI advertised that feature. It must show, give way first in small
        # occurrences (fitted tail group) and never become required pre-submit context.
        self.values['startup', 'current'] = {'runtime': {'name': 'Pi'}, 'skills': [], 'commands': [], 'extensions': []}
        self.fixture.feed(source.snapshot(self.values))
        panel = self.panel()
        rows = [row for row in panel['items'] if row.get('id', '').startswith('startup:')]
        self.assertTrue(rows)
        for row in rows:
            self.assertNotIn('adaptive_panel@1', row.get('requires_absent', []))
            self.assertEqual(row.get('group'), panel['adaptive']['tail_group'])
            self.assertFalse(row.get('essential'))
        self.assertTrue(any(row['id'] == 'startup:identity' for row in rows))

    def test_tool_source_keeps_verbatim_recent_lines_not_only_the_old_inspection_preview(self):
        output = '\n'.join('verbatim output line ' + str(index) for index in range(600)) + '\nLAST RETAINED LINE'
        self.core.entries[agents.VIEW_PANE + 'r2'] = {'version': 1, 'value': {'values': {'tools': 'show'}}}
        self.values['tool', 'tool']['content'] = source.text(output)
        self.fixture.feed(source.snapshot(self.values))
        tool = next(row for row in self.panel()['items'] if row.get('id') == 't:tool')
        body = '\n'.join(row.get('text', '') for row in tool.get('children', []))
        self.assertTrue(body.endswith('LAST RETAINED LINE'))
        self.assertIn('verbatim output line 599', body)
        self.assertIn('verbatim output line 0', body)
        self.assertNotIn('verbatim output', tool['text'])
        self.assertFalse(tool.get('expanded'))

    def test_safety_context_is_required_but_history_is_not(self):
        original = next(row for row in self.app.bottom_rows(self.resource) if row.get('type') == 'composer')
        panel = self.panel()
        composer = next(row for row in panel['items'] if row.get('type') == 'composer')
        for key in ('id', 'command', 'args', 'fallback', 'max_bytes', 'clear_on_submit', 'submit'):
            self.assertEqual(composer[key], original[key], key)
        self.assertTrue(composer['essential'])
        for row in panel['items']:
            if row.get('style') in ('warn', 'error'):
                self.assertTrue(row.get('essential'), row)
                self.assertNotEqual(row.get('compact'), 'omit')
            elif row.get('id') == source.agent_transcript.HISTORY_GAP['id']:
                self.assertFalse(row.get('essential'), row)
                self.assertEqual(row.get('group'), 'agent-coverage')
        self.assertFalse(any(control.get('command') == 'agents.pane' for control in composer.get('controls', [])))
        self.assertFalse(any(row.get('id') == 'gear' for row in panel['items']), 'shared menu, not one gear per child')

    def test_profile_change_never_reprojects_the_shared_source_or_changes_execution(self):
        before = self.panel()
        old = copy.deepcopy(self.resource)
        self.core.entries['doc/profile/a'] = {'version': 1, 'value': {'values': {'tools': 'show', 'thinking': 'show'}}}
        self.core.entries['doc/profile/b'] = {'version': 1, 'value': {'values': {'tools': 'summary', 'thinking': 'hide'}}}
        self.assertEqual(before, self.panel())
        self.assertEqual(self.resource, old)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_stack_and_legacy_tab_fallback_settings_route_to_one_shared_menu(self):
        self.core.entries['layout/test'] = {'version': 3, 'value': {'presentation': 'stack', 'id': 's',
            'title': 'Helpers', 'tabs': [{'id': 'kid', 'title': 'Agent', 'node': {'view': 'agents-r2'}}]}}
        for context in ({'layout': 'test', 'layout_version': 3, 'path': [0], 'view': 'agents-r2'},
                        {'layout': 'test', 'layout_version': 3, 'stack_id': 's', 'stack_path': [],
                         'occurrence': {'entries': [{'stack_id': 's', 'stack_entry_id': 'kid'}], 'view': 'agents-r2'}}):
            for command in (self.app.pane_menu, self.app.set_view):
                before = copy.deepcopy(self.core.entries)
                self.core.calls.clear()
                command({'resource': 'r2', 'context': context, 'set': 'thinking', 'value': 'show'})
                self.assertEqual(self.core.calls, [('collections.agent_view', {'context': context})])
                self.assertEqual(before, self.core.entries, 'no conflicting resource-global preference write')

    def test_repeated_view_without_occurrence_context_uses_the_picker_not_first_match(self):
        leaf = {'view': 'agents-r2'}
        self.core.entries['layout/test'] = {'version': 3, 'value': {'presentation': 'stack', 'id': 's',
            'title': 'Helpers', 'tabs': [{'id': 'one', 'title': 'One', 'node': leaf},
                                       {'id': 'two', 'title': 'Two', 'node': leaf}]}}
        for context in ({'view': 'agents-r2'}, None):
            args = {'resource': 'r2', 'set': 'thinking', 'value': 'show'}
            if context is not None:
                args['context'] = context
            self.core.calls.clear()
            self.app.set_view(args)
            self.assertEqual(self.core.calls, [('collections.agent_view', {'context': context or {}})])
            self.assertIsNone(self.core.value(agents.VIEW_PANE + 'r2'))

    def test_standalone_record_has_only_the_retained_axes(self):
        self.app.set_view({'resource': 'r2', 'set': 'thinking', 'value': 'show'})
        saved = self.core.value(agents.VIEW_PANE + 'r2')
        self.assertEqual(saved['values'], {'tools': 'summary', 'thinking': 'show'})
        self.assertNotIn('history_label', self.app.view_of('r2'))
        self.assertEqual(self.panel()['view_modes']['values']['thinking'], 'show')

    def test_restored_user_has_the_same_card_as_live_user(self):
        restored = next(row for row in self.panel()['items'] if row.get('id') == 'm:question')
        self.values['message', 'question'].pop('historical')
        self.values['message', 'question'].pop('history_label')
        self.fixture.feed(source.snapshot(self.values, coverage='tail'))
        live = next(row for row in self.panel()['items'] if row.get('id') == 'm:question')
        self.assertEqual(restored, live)
        self.assertEqual(live['title'], 'unknown sender?')
        self.assertEqual(live['sender']['verification'], 'unknown')

    def test_restored_turn_uses_the_same_source_and_compact_annotation_as_live(self):
        before = self.panel()
        self.values['message', 'reply'].update(historical=True, history_label='retained history')
        self.fixture.feed(source.snapshot(self.values, coverage='tail'))
        self.assertEqual(self.panel(), before)

    def test_invalid_occurrence_path_refuses_instead_of_editing_standalone(self):
        self.core.entries['layout/test'] = {'version': 3, 'value': {'view': 'agents-r2'}}
        for path in ([True], [1], ['0'], list(range(33))):
            with self.assertRaises(agents.VqroError):
                self.app.set_view({'resource': 'r2', 'context': {'layout': 'test', 'path': path},
                                   'set': 'thinking', 'value': 'show'})
        self.assertIsNone(self.core.value(agents.VIEW_PANE + 'r2'))

    def test_alias_publications_share_the_aggregate_budget_without_changing_retained_history(self):
        values = {('message', 'reply-' + str(index)): {'position': index, 'role': 'assistant',
                  'content': source.text(('retained ' + str(index) + ' ') * 400), 'final': True} for index in range(40)}
        self.fixture.feed(source.snapshot(values))
        retained = copy.deepcopy(self.app.conversations['r2'].view.entities)
        attached = sum(method == 'resource.attach' for method, _ in self.core.calls)
        for index in range(126):
            self.core.entries['view/alias-' + str(index)] = {'version': 1, 'value': {
                'kind': 'panel', 'agent_binding': True, 'resource': 'r2', 'owner': 'agents'}}
        self.app.publish_panel(self.resource)
        import agent_display
        self.assertEqual(len(self.app.publication_targets()), 128)
        self.assertLessEqual(sum(agent_display.charge(key, value) for key, value in self.app.display.values.items()),
                             agent_display.DISPLAY_BYTES)
        self.assertTrue(any(row.get('id') == agent_display.GAP['id'] for row in self.core.live['agents-r2']['items']))
        self.assertIs(self.app.published['r2'], self.app.display.values['agents-r2'])
        self.assertIs(self.app.published_aliases['alias-0'], self.app.display.values['alias-0'])
        self.assertEqual(self.app.conversations['r2'].view.entities, retained)
        self.assertEqual(sum(method == 'resource.attach' for method, _ in self.core.calls), attached)

    def test_tail_preference_is_bounded_and_does_not_depend_on_window_dimensions(self):
        for raw, expected in [(3, 3), (100, 100), (True, 10), (0, 10), (101, 10), ('8', 10)]:
            self.core.entries['doc/settings/collections'] = {'version': 1, 'value': {'expanded_tail_lines': raw}}
            self.assertEqual(self.panel()['adaptive']['tail_rows'], expected)

    def test_single_dot_uses_semantic_roles_without_guessing_success(self):
        for state, lifecycle, available, role in [('running', 'live', True, 'accent'), ('idle', 'live', True, 'ok'),
                ('settled', 'live', True, 'ok'), ('running', 'live', False, 'error'), ('idle', 'ended', True, 'dim')]:
            with self.subTest(state=state, lifecycle=lifecycle, available=available):
                self.resource['available'] = available
                self.resource['data']['agent'].update(state=state, lifecycle=lifecycle)
                frame = self.app.frame(self.resource)
                self.assertTrue(frame['title_right'].startswith('● '))
                self.assertEqual(frame['title_right_style'], role)
        self.resource['available'] = True
        self.resource['data']['agent'].update(state='blocked', lifecycle='live')
        self.assertEqual(self.app.frame(self.resource)['title_right_style'], 'warn')


if __name__ == '__main__':
    unittest.main()
