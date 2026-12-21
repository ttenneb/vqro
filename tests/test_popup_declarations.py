"""Audit controls for other command popups that used to publish without a declaration."""
import unittest
from test_resource_views import load
from agent_fixture import FakeCore
from agent_collections import Collections
from agent_launch import membership_failed
from entry_inspector import open_inspector
from test_entry_inspector import RPC, txn
from vqro_ext import VqroError


class PopupDeclarations(unittest.TestCase):
    def test_move_pickers_have_panel_declarations(self):
        for extension, views in (
            ('panes', ['panes.move-to']),
            ('tabs', [base + suffix for base in ('tabs.move-workspace', 'tabs.move-group', 'tabs.move-stack-child')
                      for suffix in ('', '-group')]),
        ):
            _, core = load(extension)
            for view in views:
                with self.subTest(view=view):
                    self.assertEqual((core.value('view/' + view) or {}).get('kind'), 'panel')

    def test_membership_recovery_declares_its_dynamic_popup(self):
        core = FakeCore('pi')
        result = membership_failed(core, 'r7', VqroError('placement changed', 'conflict'))
        view = result['client']['popup']['view']
        self.assertEqual((core.value('view/' + view) or {}).get('kind'), 'panel')
        self.assertTrue(core.live[view]['items'])
        self.assertFalse(any(name in ('resource.spawn', 'resource.kill') for name, _ in core.calls))

    def test_entry_inspector_declares_its_dynamic_popup_without_retaining_values(self):
        core = FakeCore('settings')
        core.vqro = RPC({'version': 7, 'value': {'private': 'not-in-declaration'}}, [txn()])
        result = open_inspector(core, {'key': 'workspace/active'})
        view = result['client']['popup']['view']
        declaration = core.value('view/' + view) or {}
        self.assertEqual(declaration.get('kind'), 'panel')
        self.assertNotIn('not-in-declaration', str(declaration))
        self.assertTrue(core.live[view]['items'])

    def test_collection_static_popups_are_declared_on_activation(self):
        core = FakeCore('collections')
        Collections(core)
        for view in ('collections-add-existing', 'collections-settings', 'collections-profile-picker', 'collections-agent-view'):
            with self.subTest(view=view):
                self.assertEqual((core.value('view/' + view) or {}).get('kind'), 'panel')


if __name__ == '__main__':
    unittest.main()
