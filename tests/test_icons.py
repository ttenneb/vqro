"""Icon catalogue and transactional apply controls; no font/rendering claims."""
import copy
import importlib
import os
from pathlib import Path
import sys
import unicodedata
import unittest
from unittest.mock import Mock, patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import vqro_ext as sdk
from agent_fixture import FakeCore


class IconsTests(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore('icons')
        self.ext.run = Mock()
        sys.modules.pop('icons', None)
        # The checkout bootstrap intentionally owns sys.path in its process.
        # This mocked in-process rehearsal must not remove later tests' imports.
        caller_path = sys.path[:]
        try:
            with patch.object(sdk, 'Extension', return_value=self.ext):
                self.mod = importlib.import_module('icons')
        finally:
            sys.path[:] = caller_path
        # Checkout compatibility executes owner source; mapped installs retain the
        # original flat implementation. Neither may fall back to repository code.
        source = EXT / 'icons/main.py' if (EXT / 'icons/main.py').is_file() else EXT / 'icons.py'
        self.assertEqual(Path(self.mod.__file__).resolve(), source.resolve())
        self.ext.run.assert_called_once()

    def test_startup_publishes_catalogue_without_workspace_changes(self):
        self.assertEqual(self.ext.transactions, [])
        self.assertEqual(self.ext.calls, [])
        self.assertEqual(set(self.ext.handlers), {'icons.apply'})
        self.assertEqual(self.ext.live['icons'], {'data': self.mod.SETS, 'preview': self.mod.PREVIEW, 'names': self.mod.NAMES})

    def test_catalogue_has_unique_names_and_bounded_known_glyphs(self):
        self.assertEqual(len(self.mod.BY_NAME), len(self.mod.SETS))
        self.assertTrue(set(self.mod.PREVIEW) <= set(self.mod.NAMES))
        for row in self.mod.SETS:
            with self.subTest(name=row['name']):
                self.assertIn(row['width'], (1, 2))
                self.assertTrue(row['title'] and row['description'] and row['credit'])
                self.assertTrue(set(row['glyphs']) <= set(self.mod.NAMES))
                for glyph in row['glyphs'].values():
                    self.assertEqual(len(glyph), 1)
                    self.assertNotIn(unicodedata.category(glyph), ('Cc', 'Cf', 'Cs'))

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

    def test_default_set_leaves_client_and_extension_fallback_glyphs_intact(self):
        self.assertEqual(self.mod.BY_NAME['default']['glyphs'], {})
        self.ext.handlers['icons.apply']({'name': 'default'})
        self.assertEqual(self.ext.value(self.mod.ENTRY), {'name': 'default', 'width': 1, 'glyphs': {}})

    def test_ascii_set_is_printable_single_cell_data(self):
        row = self.mod.BY_NAME['ascii']
        self.assertEqual(row['width'], 1)
        self.assertEqual(set(row['glyphs']), set(self.mod.NAMES))
        self.assertTrue(all(0x20 <= ord(glyph) <= 0x7e for glyph in row['glyphs'].values()))

    def test_emoji_declares_two_cells_without_variation_or_joiner_sequences(self):
        row = self.mod.BY_NAME['emoji']
        self.assertEqual(row['width'], 2)
        self.assertTrue(all(unicodedata.east_asian_width(glyph) == 'W' for glyph in row['glyphs'].values()))
        self.assertTrue(all('\ufe0f' not in glyph and '\u200d' not in glyph for glyph in row['glyphs'].values()))

    def test_roomy_material_changes_column_width_not_glyphs(self):
        normal, wide = self.mod.BY_NAME['material'], self.mod.BY_NAME['material-wide']
        self.assertEqual((normal['width'], wide['width']), (1, 2))
        self.assertEqual(normal['glyphs'], wide['glyphs'])

    def test_each_set_applies_only_settings_data_with_current_cas(self):
        for name, row in self.mod.BY_NAME.items():
            with self.subTest(name=name):
                version = self.ext.version(self.mod.ENTRY)
                result = self.ext.handlers['icons.apply']({'name': name})
                self.assertEqual(result, {'icons': name})
                ops = self.ext.transactions[-1]
                self.assertEqual(len(ops), 1)
                self.assertEqual(ops[0], {'op': 'set', 'key': self.mod.ENTRY, 'expect': version,
                    'value': {'name': name, 'width': row['width'], 'glyphs': row['glyphs']}})

    def test_menu_value_alias_and_explicit_name_precedence(self):
        self.ext.handlers['icons.apply']({'value': 'ascii'})
        self.assertEqual(self.ext.value(self.mod.ENTRY)['name'], 'ascii')
        self.ext.handlers['icons.apply']({'name': 'default', 'value': 'ascii'})
        self.assertEqual(self.ext.value(self.mod.ENTRY)['name'], 'default')

    def test_invalid_or_missing_name_refuses_without_writes_or_publication(self):
        before = copy.deepcopy((self.ext.entries, self.ext.live, self.ext.transactions))
        for args in ({}, {'name': '../set'}, {'value': 'future'}):
            with self.subTest(args=args), self.assertRaises(sdk.VqroError) as caught:
                self.ext.handlers['icons.apply'](args)
            self.assertEqual(caught.exception.kind, 'invalid')
        self.assertEqual((self.ext.entries, self.ext.live, self.ext.transactions), before)

    def test_applied_glyphs_are_detached_from_catalogue(self):
        original = copy.deepcopy(self.mod.BY_NAME['ascii'])
        with patch.object(self.ext, 'apply', wraps=self.ext.apply) as apply:
            self.ext.handlers['icons.apply']({'name': 'ascii'})
        value = apply.call_args.args[0][0]['value']
        self.assertIsNot(value['glyphs'], self.mod.BY_NAME['ascii']['glyphs'])
        value['glyphs']['repo'] = 'edited'
        self.assertEqual(self.mod.BY_NAME['ascii'], original)

    def test_conflict_retry_uses_new_entry_version(self):
        def retry(fn):
            with patch.object(self.ext, 'apply', side_effect=sdk.VqroError('changed', 'conflict')):
                with self.assertRaises(sdk.VqroError):
                    fn()
            self.ext.entries[self.mod.ENTRY] = {'version': 11, 'value': {'name': 'custom'}}
            return fn()
        self.ext.retrying = retry
        self.ext.handlers['icons.apply']({'name': 'ascii'})
        self.assertEqual(self.ext.transactions[-1][0]['expect'], 11)

    def test_unconfirmed_transaction_cannot_return_success(self):
        before = copy.deepcopy(self.ext.entries)
        with patch.object(self.ext, 'apply', side_effect=sdk.VqroError('unknown', 'durability_unconfirmed')):
            with self.assertRaises(sdk.VqroError):
                self.ext.handlers['icons.apply']({'name': 'ascii'})
        self.assertEqual(self.ext.entries, before)
        self.assertEqual(self.ext.transactions, [])


if __name__ == '__main__':
    unittest.main()
