"""Composer copy is brief; command guidance belongs outside the editing placeholder."""
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
import agents
import test_agent_pane as pane

HELP = 'Use /command-name to run an agent command when it is ready, with Auto or Prompt selected.'


class ComposerHelp(unittest.TestCase):
    feed = pane.AgentPane.feed

    def setUp(self):
        pane.AgentPane.setUp(self)
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        self.resource = self.core.resources['r2']
        self.resource['data']['agent'] = {
            'v': 0, 'state': 'idle', 'lifecycle': 'live',
            'commands': [{'name': 'review'}],
            'caps': {'rev': 7, 'agent.send': {'modes': {'start': {}, 'boundary': {}, 'settle': {}}}, 'agent.command': {}}}
        self.feed(pane.snapshot({('startup', 'current'): {'commands': [{'name': 'review'}]}}))

    def composer(self):
        return next(row for row in self.agents.bottom_rows(self.resource) if row.get('type') == 'composer')

    def test_placeholder_contains_only_the_displayed_agent_name(self):
        for name in ('Pi', 'Reviewer / helper'):
            with self.subTest(name=name):
                self.resource['name'] = name
                row = self.composer()
                self.assertEqual(row['placeholder'], f'Message {name}…')
                self.assertNotIn(HELP, row['placeholder'])
                self.assertEqual(row['fallback']['text'], f'Message {name}…')

    def test_help_is_dim_inert_and_immediately_below_agent_settings(self):
        rows = self.agents.gear_panel(self.resource)['items']
        settings = next(i for i, row in enumerate(rows) if row.get('command') == 'agents.config')
        help_row = rows[settings + 1]
        self.assertEqual(help_row['text'], HELP)
        self.assertEqual(help_row['type'], 'text')
        self.assertEqual(help_row['style'], 'dim')
        self.assertTrue(help_row['wrap'])
        for key in ('command', 'args', 'input', 'options', 'actions'):
            self.assertNotIn(key, help_row)
        self.assertEqual(sum(row.get('text') == HELP for row in rows), 1)

    def test_help_remains_in_agent_section_when_no_native_settings_exist(self):
        self.resource['data']['agent'].pop('commands')
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'startup', 'id': 'current', 'rev': 2,
                             'value': {'runtime': {'name': 'Pi'}}}))
        rows = self.agents.gear_panel(self.resource)['items']
        self.assertFalse(any(row.get('command') == 'agents.config' for row in rows))
        section = next(i for i, row in enumerate(rows) if row.get('text') == 'Agent')
        self.assertEqual(rows[section + 1], {'type': 'text', 'style': 'dim', 'wrap': True, 'text': HELP})

    def test_auto_help_explains_native_queue_and_steer_without_changing_the_placeholder(self):
        rows = self.agents.gear_panel(self.resource)['items']
        delivery = next(row for row in rows if row.get('id') == 'delivery-details')
        self.assertFalse(delivery['expanded'])
        self.assertFalse(any(row.get('id') == 'auto-help' for row in rows))
        help_row = next(row for row in delivery['children'] if row.get('text') == agents.COMPOSER_AUTO_HELP)
        self.assertEqual((help_row['type'], help_row['style']), ('text', 'dim'))
        self.assertTrue(help_row['wrap'])
        self.assertIn('Queue if available', help_row['text'])
        self.assertIn('your choice', help_row['text'])
        self.assertIn('cannot move a queued message', help_row['text'])
        self.assertFalse(help_row['expanded'])
        self.assertIn('Queue after work', str(help_row['children']))
        self.assertIn('hold locally and choose inline', str(help_row['children']))
        self.assertNotIn(agents.COMPOSER_AUTO_HELP, self.composer()['placeholder'])
        self.assertFalse(any(key in help_row for key in ('command', 'actions', 'options')))

    def test_no_draft_hook_or_unagreed_conditional_hint_field_is_emitted(self):
        row = self.composer()
        self.assertEqual(set(row), {'type', 'id', 'pin', 'text', 'command', 'args', 'placeholder', 'rows',
                                    'max_bytes', 'submit', 'autofocus', 'clear_on_submit', 'requires', 'send_button', 'controls', 'fallback'})
        self.assertNotIn(HELP, json.dumps(row))

    def test_existing_composer_submission_modes_limits_and_recovery_stay_unchanged(self):
        row = self.composer()
        self.assertEqual(row['command'], 'agents.compose')
        self.assertEqual(row['args']['resource'], 'r2')
        self.assertEqual(row['args']['caps_rev'], 7)
        self.assertIn('inventory_rev', row['args'])
        self.assertIn('inventory_epoch', row['args'])
        self.assertEqual(row['rows'], agents.COMPOSER_ROWS)
        self.assertEqual(row['max_bytes'], 65536)
        self.assertEqual(row['submit'], 'Enter')
        self.assertFalse(row['send_button'])
        self.assertEqual(row['controls'][0]['value'], 'auto')
        self.assertEqual(row['controls'][1]['command'], 'agents.pane')
        self.assertEqual(row['fallback']['command'], 'agents.compose')
        self.assertTrue(row['fallback']['multiline'])
        self.assertNotIn(HELP, json.dumps(row['args']))

    def test_rendering_help_does_not_invoke_native_commands_or_write_settings(self):
        self.core.calls.clear()
        self.composer()
        self.agents.gear_panel(self.resource)
        self.assertFalse(any(method in ('resource.invoke', 'workspace.apply', 'workspace.transact')
                             for method, _ in self.core.calls))


if __name__ == '__main__':
    unittest.main()
