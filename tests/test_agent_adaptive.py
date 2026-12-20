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
            ('message', 'question'): {'position': 1, 'role': 'user', 'content': source.text('Please inspect'), 'final': True},
            ('message', 'thinking'): {'position': 2, 'role': 'thought', 'content': source.text('Authorized retained reasoning'), 'final': True},
            ('tool', 'tool'): {'position': 3, 'title': 'bash', 'input': {'command': 'inspect'}, 'status': 'completed',
                              'content': source.text('Retained tool output\nsecond output line')},
            ('message', 'reply'): {'position': 4, 'role': 'assistant', 'content': source.text('Recent reply\nlast output'), 'final': True},
        }
        self.fixture.feed(source.snapshot(self.values, coverage='tail'))

    def panel(self):
        return self.app.panel(self.resource)

    def test_one_source_declares_profile_and_local_tail_not_a_second_composer(self):
        panel = self.panel()
        self.assertEqual(panel['adaptive'], {'below_rows': 18, 'below_cols': 72, 'tail_rows': 10, 'tail_group': 'agent-output'})
        self.assertEqual(panel['presentation']['profile'], 'agent-view')
        self.assertEqual(panel['presentation']['settings'], agents.VIEW_PANE + 'r2')
        self.assertEqual(panel['presentation']['axes'], {'tools': ['summary', 'show'], 'thinking': ['show', 'hide'],
                                                        'history': ['show', 'hide']})
        self.assertEqual(panel['presentation']['defaults'], {'tools': 'summary', 'thinking': 'hide', 'history': 'show'})
        rows = list(source.all_rows(panel['items']))
        self.assertEqual([row['id'] for row in rows if row.get('type') == 'composer'], ['compose'])
        reply = next(row for row in rows if row.get('id') == 'm:reply')
        self.assertEqual(reply['group'], 'agent-output')
        self.assertEqual(reply['text'], 'Recent reply\nlast output')
        self.assertFalse(any(row.get('id', '').startswith('g:') for row in rows), 'no duplicate Activity/transcript projection')
        self.assertEqual(json.dumps(panel).count('Retained tool output'), 2, 'one display source plus its existing copy payload')

    def test_show_material_survives_hidden_standalone_preferences(self):
        self.core.entries[agents.VIEW_PANE + 'r2'] = {'version': 1, 'value': {
            'thinking': 'hide', 'tools': 'summary', 'values': {'thinking': 'hide', 'tools': 'summary'}}}
        panel = self.panel()
        rows = list(source.all_rows(panel['items']))
        thought = next(row for row in rows if row.get('id') == 'th:thinking')
        self.assertIn('Authorized retained reasoning', thought['text'])
        self.assertEqual(thought['presentation'], {'when': {'thinking': ['show']}, 'otherwise': 'omit'})
        tool = next(row for row in rows if row.get('id') == 't:tool')
        self.assertEqual(tool['presentation']['when'], {'tools': ['show']})
        self.assertTrue(tool['presentation']['otherwise']['fold'])
        self.assertIn('Retained tool output', json.dumps(tool))
        self.assertNotIn('agents.tools', json.dumps(tool), 'detail stays on the original tool row')

    def test_safety_disclosures_and_fences_are_not_optional(self):
        original = next(row for row in self.app.bottom_rows(self.resource) if row.get('type') == 'composer')
        panel = self.panel()
        composer = next(row for row in panel['items'] if row.get('type') == 'composer')
        for key in ('id', 'command', 'args', 'fallback', 'max_bytes', 'clear_on_submit', 'submit'):
            self.assertEqual(composer[key], original[key], key)
        self.assertTrue(composer['essential'])
        for row in panel['items']:
            if row.get('style') in ('warn', 'error') or row.get('id') == 'send-history-gap' or 'recent history' in row.get('text', ''):
                self.assertTrue(row.get('essential'), row)
                self.assertNotEqual(row.get('compact'), 'omit')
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
