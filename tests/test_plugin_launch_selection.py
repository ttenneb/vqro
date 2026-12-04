"""Pure matching only, no source-byte/native/launch authority claimed."""
import copy
import unittest
from test_vqro_plugin import profile
from plugin_launch_selection import select, AMBIGUOUS


class Selection(unittest.TestCase):
    def registry(self, rows): return {'version': 7, 'value': {'v': 2, 'profiles': rows}}

    def test_genuinely_unbound_keeps_legacy_and_aliases_are_not_inferred(self):
        self.assertEqual(select(None, 'pi', ['pi']), {'kind': 'legacy'})
        self.assertEqual(select(self.registry([profile()]), 'pi', ['/usr/bin/pi']), {'kind': 'legacy'})

    def test_unique_literal_prefix_preserves_approved_root_and_disabled_origin(self):
        value = profile(); value['enabled'] = False
        result = select(self.registry([value]), 'pi', ['pi', '--model', 'example'])
        self.assertEqual(result['kind'], 'package')
        self.assertFalse(result['profile']['enabled'])
        self.assertEqual(result['profile']['config_dir'], value['config_dir'])
        self.assertEqual(result['registry_version'], 7)

    def test_multiple_matches_do_not_choose_first_enabled_root_or_legacy_injection(self):
        first = profile(); second = copy.deepcopy(first)
        second.update(id='other', config_dir='/another/approved/root', enabled=False)
        for rows in ([first, second], [second, first]):
            self.assertEqual(select(self.registry(rows), 'pi', ['pi']), {'kind': 'plain', 'notice': AMBIGUOUS})

    def test_unknown_registry_or_non_tier1_runtime_never_guesses_legacy(self):
        for value in ({}, {'version': 1, 'value': {'v': 99}}, {'version': True, 'value': {}}):
            self.assertEqual(select(value, 'pi', ['pi'])['kind'], 'plain')
        self.assertEqual(select(None, 'codex', ['codex'])['kind'], 'plain')


if __name__ == '__main__': unittest.main()
