"""Gesture policy declarations only; clients' mouse mechanics are not exercised."""
import importlib
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import vqro_ext as sdk
from agent_fixture import FakeCore


class GesturesTests(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore('gestures')
        self.ext.run = Mock()
        self.ext.entries['binding/other.middle'] = {'version': 1, 'value': {
            'owner': 'other', 'key': 'mouse.middle', 'command': 'other.action'}}
        sys.modules.pop('gestures', None)
        caller_path = sys.path[:]
        try:
            with patch.object(sdk, 'Extension', return_value=self.ext) as construct:
                self.mod = importlib.import_module('gestures')
        finally:
            sys.path[:] = caller_path
        source = EXT / 'gestures/main.py' if (EXT / 'gestures/main.py').is_file() else EXT / 'gestures.py'
        self.assertEqual(Path(self.mod.__file__).resolve(), source.resolve())
        construct.assert_called_once_with('gestures', event_types=['entries'])
        self.ext.run.assert_called_once()
        self.bindings = {k.removeprefix('binding/gestures.'): row['value']
                         for k, row in self.ext.entries.items() if k.startswith('binding/gestures.')}

    def test_only_expected_gesture_namespace_is_contributed(self):
        self.assertEqual(set(self.bindings), {'pane-menu', 'tab-menu', 'tab-close', 'tab-drag', 'link-open'})
        self.assertTrue(all(v['owner'] == 'gestures' for v in self.bindings.values()))
        self.assertEqual(len(self.ext.transactions), 1)
        self.assertTrue(all(op['key'].startswith('binding/gestures.') for op in self.ext.transactions[0]))

    def test_right_click_menus_keep_tab_and_pane_context_separate(self):
        for where in ('pane', 'tab'):
            row = self.bindings[where + '-menu']
            self.assertEqual((row['key'], row['where'], row['command'], row['args']),
                             ('mouse.right', where, 'client.menu', {'where': where}))

    def test_middle_click_only_closes_tabs_not_panes_or_resources(self):
        row = self.bindings['tab-close']
        self.assertEqual((row['key'], row['where'], row['command']), ('mouse.middle', 'tab', 'tabs.close'))
        self.assertNotIn('args', row)
        self.assertEqual([r['where'] for r in self.bindings.values() if r['key'] == 'mouse.middle'], ['tab'])

    def test_drag_passes_client_tab_context_to_move_without_fabricated_target(self):
        row = self.bindings['tab-drag']
        self.assertEqual((row['key'], row['where'], row['command']), ('mouse.drag', 'tab', 'tabs.move'))
        self.assertNotIn('args', row)

    def test_link_gesture_delegates_validation_to_links_command(self):
        row = self.bindings['link-open']
        self.assertEqual((row['key'], row['where'], row['command']), ('mouse.link', 'pane', 'links.open'))
        self.assertNotIn('args', row)

    def test_does_not_capture_client_focus_wheel_or_left_button_mechanics(self):
        self.assertFalse({'mouse.left', 'mouse.wheel', 'mouse.move'} & {r['key'] for r in self.bindings.values()})
        self.assertTrue(all(row.get('label') for row in self.bindings.values()))
        self.assertEqual(self.ext.calls, [])
        self.assertEqual(self.ext.handlers, {})
        self.assertEqual(self.ext.live, {})

    def test_other_extension_bindings_are_untouched(self):
        self.assertEqual(self.ext.value('binding/other.middle'), {
            'owner': 'other', 'key': 'mouse.middle', 'command': 'other.action'})
        self.assertFalse(any(op['key'] == 'binding/other.middle' for op in self.ext.transactions[0]))


if __name__ == '__main__':
    unittest.main()
