"""Actual restore dispatcher, private fake Core + spy spawner; no native execution."""
import copy
import unittest
import test_identity_restore_policy as fixtures
from agent_restore import PREFIX
from vqro_ext import VqroError


class DurableMarkers(unittest.TestCase):
    def probe(self, marker):
        fixture = fixtures.Policy(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        launcher = fixture.actual_launcher()
        record = copy.deepcopy(fixture.ext.entries[PREFIX + 'pane']['value'])
        record.pop('integration'); record.pop('profile')
        record.update(marker)
        fixture.ext.entries[PREFIX + 'pane']['value'] = copy.deepcopy(record)
        calls = []
        launcher.spawn = lambda *args, **kwargs: calls.append((args, kwargs)) or {'resource': 'spy', 'principal': 'p:spy', 'problems': []}
        launcher.confirm_restore = lambda *args, **kwargs: {'outcome': 'unknown'}
        try:
            launcher.restore({'view': 'pane', 'record': record})
        except VqroError:
            pass
        return calls

    def test_any_durable_plugin_marker_cannot_enter_full_lane_without_identity_tag(self):
        for marker in ({'plugin_contract': None}, {'plugin_binding': None}, {'plugin_native_tuple': None},
                       {'profile': {'v': 2}}, {'profile': {'v': 1, 'integration': 'identity-only'}},
                       {'profile': {'package': None}}, {'profile': {'installed_native_tuple': None}}):
            with self.subTest(marker=marker):
                self.assertEqual(self.probe(marker), [], 'durable marker selected managed full prepare/spawn')

    def test_untagged_legacy_full_restore_positive_is_preserved(self):
        self.assertEqual(len(self.probe({})), 1)


if __name__ == '__main__': unittest.main()
