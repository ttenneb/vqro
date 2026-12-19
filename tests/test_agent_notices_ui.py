"""Notice controls are extension policy, not fabricated native runtime settings."""
import copy
import unittest
from test_agent_notices import resource
from agent_fixture import FakeCore
from agents import Agents


class NoticeUITests(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore()
        self.resource = resource('r1', 'p:child')
        self.resource['data']['agent'].update(state='idle', lifecycle='live')
        self.ext.resources['r1'] = self.resource
        self.ext.live['agent-notices'] = {'data': {'default': True, 'agents': {'r1': {
            'enabled': True, 'state': 'armed', 'reason': 'baseline; no replay', 'parent': 'r2'}}}}
        self.agents = Agents(self.ext)
    def items(self): return self.agents.settings_panel(self.resource)['items']
    def test_settings_has_same_default_on_toggle_and_honest_status(self):
        toggle = next(row for row in self.items() if row.get('text') == 'Notify parent when idle')
        self.assertTrue(toggle['value'])
        self.assertEqual(toggle['command'], 'agent-notices.toggle')
        self.assertEqual(toggle['args'], {'resource': 'r1'})
        self.assertTrue(any('Parent notice: armed' in row.get('text', '') for row in self.items()))
        self.assertTrue(self.agents.has_settings(self.resource))
    def test_pane_menu_has_live_on_off_toggle_not_workspace_state_updates(self):
        declarations = self.agents.declarations()
        toggle = declarations['menu/agents.r1.notify_parent_on']
        self.assertIn('Notify parent when idle', toggle['label'])
        self.assertEqual(toggle['command'], 'agent-notices.toggle')
        self.assertTrue(toggle['when']['menu.notify_parent_on'])
        before = copy.deepcopy(self.ext.transactions)
        flags = self.agents.pane_menu_flags(self.resource)
        self.assertTrue(flags['notify_parent_on']); self.assertFalse(flags['notify_parent_off'])
        self.ext.live['agent-notices']['data']['agents']['r1'].update(enabled=False, state='off', reason='off')
        flags = self.agents.pane_menu_flags(self.resource)
        self.assertFalse(flags['notify_parent_on']); self.assertTrue(flags['notify_parent_off'])
        self.assertEqual(self.ext.transactions, before)
    def test_missing_receipt_has_plain_status_and_no_allow_or_grant_action(self):
        self.ext.live['agent-notices']['data']['agents']['r1'].update(
            state='not set up', reason='no protected launch receipt', allow=True)  # old/unknown fields ignored
        rows = self.items()
        self.assertTrue(any('no protected launch receipt' in row.get('text', '') for row in rows))
        self.assertFalse(any(row.get('command') == 'agent-notices.allow' for row in rows))
        self.agents.open_settings.add('r1')
        self.agents.event('view.content', {'view': 'agent-notices'})
        self.assertTrue(any('no protected launch receipt' in row.get('text', '')
                            for row in self.ext.live['agents-settings-r1']['items']))
    def test_missing_restore_evidence_is_plainly_visible_in_settings(self):
        self.ext.live['agent-notices']['data']['agents']['r1'].update(
            state='not set up', reason='after restore: no launch evidence for r1')
        self.assertTrue(any(row.get('text') == 'Parent notice: not set up after restore: no launch evidence for r1'
                            for row in self.items()))
    def test_extension_off_or_unsupported_runtime_never_claims_armed(self):
        del self.resource['data']['agent']['caps']['agent.settled']
        self.assertTrue(any('not supported' in row.get('text', '') for row in self.items()))
        self.ext.live.pop('agent-notices')
        self.assertFalse(self.agents.pane_menu_flags(self.resource).get('notify_parent_on', False))


if __name__ == '__main__': unittest.main()
