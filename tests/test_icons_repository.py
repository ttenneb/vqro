"""Repository-only icon contracts; deliberately outside the installed unit suite."""
from pathlib import Path
import unittest

import test_icons


class IconRepositoryContractTests(unittest.TestCase):
    # Share mocked extension setup, not inheritance/discovery of the portable tests.
    setUp = test_icons.IconsTests.setUp

    def test_message_state_names_cover_every_concrete_set_and_match_client_fixture(self):
        import json
        states = ('sending', 'queued', 'paused', 'unconfirmed')
        self.assertTrue(set(states) <= set(self.mod.NAMES))
        self.assertTrue(set(states) <= set(self.mod.PREVIEW))
        for row in self.mod.SETS:
            if row['name'] != 'default':
                self.assertTrue(set(states) <= set(row['glyphs']), row['name'])
        actual = {
            'fallback': {name: self.mod.BY_NAME['unicode']['glyphs'][name] for name in states},
            'sets': [{'name': row['name'], 'width': row['width'],
                      'glyphs': {name: row['glyphs'][name] for name in states if name in row['glyphs']}}
                     for row in self.mod.SETS],
        }
        fixture = Path(__file__).parent / 'fixtures/client/icon-states.json'
        self.assertEqual(actual, json.loads(fixture.read_text()))

    def test_message_state_nerd_glyphs_exist_in_the_vendored_font_table(self):
        import ast
        source = Path(__file__).resolve().parents[1] / 'vendor/libghostty-vt/src/font/nerd_font_codepoint_tables.py'
        tree = ast.parse(source.read_text())
        tables = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == 'cp_tables' for target in node.targets))
        for set_name, family in [('material', 'Material'), ('codicons', 'Codicons')]:
            for name in ('sending', 'queued', 'paused', 'unconfirmed'):
                self.assertIn(ord(self.mod.BY_NAME[set_name]['glyphs'][name]), tables[family].values())
