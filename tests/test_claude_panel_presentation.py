"""The full-only Claude helper checks real producer rows, not retired axis hints."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from claude_launcher_e2e import ClaudeLaunch
import test_agent_pane as source


class ClaudePanelPresentation(unittest.TestCase):
    def setUp(self):
        fixture = source.AgentPane()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.make_v0()
        fixture.feed(source.snapshot({
            ('message', 'user'): {'position': 1, 'role': 'user', 'final': True, 'content': source.text('hello')},
            ('message', 'first'): {'position': 2, 'role': 'assistant', 'final': True,
                                    'content': source.text('first synthetic block')},
            ('tool', 'tool'): {'position': 3, 'title': 'Bash', 'status': 'completed', 'content': source.text('output')},
            ('message', 'second'): {'position': 4, 'role': 'assistant', 'final': True,
                                     'content': source.text('second synthetic block')},
        }))
        self.panel = fixture.agents.panel(fixture.core.resources['r2'])
        self.fake = SimpleNamespace(call=Mock(), snapshot=lambda: {'live': {'agents-r2': self.panel}}, log=[])

    def test_real_summary_group_and_replies_pass_without_a_presentation_header(self):
        self.assertNotIn('presentation', self.panel)
        ClaudeLaunch.check_conversation_presentation(self.fake, 'r2', complete=True)
        self.assertEqual(self.fake.log[0]['relay104_presentation']['tool_groups'], 1)

    def test_inline_tool_regression_is_rejected_instead_of_merely_checking_metadata(self):
        self.panel['items'].insert(0, {'id': 't:bad', 'text': 'Step 1 · Bash'})
        with self.assertRaises(AssertionError):
            ClaudeLaunch.check_conversation_presentation(self.fake, 'r2', complete=True)

    def test_restart_can_have_no_retained_tool_but_must_keep_actual_replies(self):
        self.panel['items'] = [row for row in self.panel['items'] if not row.get('id', '').startswith('g:')]
        ClaudeLaunch.check_conversation_presentation(self.fake, 'r2', complete=False)
        with self.assertRaises(AssertionError):
            ClaudeLaunch.check_conversation_presentation(self.fake, 'r2', complete=True)
