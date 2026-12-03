"""Private consumer controls: no native runtime/config/model/credential access."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_fixture import FakeCore
from session_observer import Observer, REGISTRY, VIEW, PREFIX
from session_observer_plugin import profiles, projection
from test_vqro_plugin import profile, catalogue


class PluginConsumer(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore()
        self.ext.epoch = 'core-1'
        self.ext.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'provider': 'backend', 'state': 'live', 'available': True}
        self.profile = profile()
        self.profile['installed_native_tuple'] = dict(runtime='pi', version_stdout='0.87.0', platform='linux',
            native_mode='tui', activation_source='installed', profile_revision=2, asset_revision='bundle-1',
            executable_identity=[{'canonical_path': '/native/pi', 'size': 1, 'mtime_ns': '1', 'sha256': 'a' * 64}])
        self.ext.entries[REGISTRY] = {'version': 1, 'value': {'v': 2, 'profiles': [self.profile]}}
        self.observer = Observer(self.ext, catalogue())
        self.startup_transactions = len(self.ext.transactions)

    def data(self, **changes):
        payload = {'v': 1, 'profile': 'p', 'profile_revision': 2, 'family': 'pi', 'native_mode': 'tui',
                   'native_version': '0.87.0', 'root': 'native-root', 'event': 'agent_start', 'state': 'running',
                   'coverage': 'partial', 'session': {'id': 'native-one', 'cwd': '/work'},
                   'writer': {'id': 'producer-1', 'seq': 1, 'ordering': 'unreported'}}
        payload.update(changes)
        return {'v': 1, 'stream': 'agent-state', 'resource': 'r1', 'provider': 'backend', 'epoch': self.ext.epoch,
                'terminal_incarnation': 'terminal-one', 'context_id': 'context-one', 'seq': 1, 'packet_id': 'packet-one',
                'payload': payload}

    def emit(self, data=None):
        self.observer.on_event('terminal.observation', data or self.data())
        return self.ext.live[VIEW]['profiles']['p']['state_facts']

    def test_state_on_identity_off_is_live_only_and_never_selects_restore(self):
        facts = self.emit()
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]['state'], 'running')
        self.assertEqual(facts[0]['coverage'], 'partial')
        self.assertEqual(facts[0]['version_as_installed'], '0.87.0')
        self.assertEqual(self.ext.transactions[self.startup_transactions:], [])
        self.assertFalse(any(key.startswith(PREFIX) for key in self.ext.entries))
        self.assertIsNone(self.observer.inspect({'resource': 'r1'})['selection'])

    def test_identity_on_state_off_rejects_state_lane(self):
        self.profile['features'].update(identity_restore=True, state=False)
        self.assertEqual(self.emit(), [])
        self.assertEqual(self.ext.transactions[self.startup_transactions:], [])

    def test_current_registry_revoke_or_revision_change_removes_cached_state(self):
        self.assertTrue(self.emit())
        self.profile['enabled'] = False
        self.observer.on_event('entries', {'changes': [{'key': REGISTRY}]})
        self.assertEqual(self.ext.live[VIEW]['profiles']['p']['state_facts'], [])
        self.assertEqual(self.ext.transactions[self.startup_transactions:], [])

    def test_native_version_missing_or_changed_never_inherits_install_version(self):
        self.assertTrue(self.emit())
        parsed = profiles(self.ext.value(REGISTRY))['p']
        for version, reason in [(None, 'runtime_version_unknown'), ('next', 'runtime_version_changed')]:
            data = self.data(native_version=version)
            self.assertEqual(self.emit(data), [])
            self.assertIn(reason, projection(parsed, catalogue(), 'state', data['payload'])['reasons'])
            self.assertIn(reason, self.ext.live[VIEW]['profiles']['p']['state_reasons'])

    def test_unknown_tuple_stale_revision_unreported_mode_are_not_guessed(self):
        for field, value in [('installed_native_tuple', None)]:
            old = self.profile[field]
            self.profile[field] = value
            self.assertEqual(self.emit(), [])
            self.profile[field] = old
        self.assertEqual(self.emit(self.data(profile_revision=1)), [])
        self.assertEqual(self.emit(self.data(native_mode='not-reported')), [])

    def test_no_foreground_winner_from_multiple_sessions_and_no_raw_content_echo(self):
        first = self.data(prompt='secret input', tool_input={'secret': True})
        self.emit(first)
        other = self.data(session={'id': 'native-two', 'cwd': '/other'}, writer={'id': 'other', 'seq': 1, 'ordering': 'unreported'})
        other.update(seq=2, packet_id='other')
        facts = self.emit(other)
        self.assertEqual({row['session']['id'] for row in facts}, {'native-one', 'native-two'})
        self.assertNotIn('secret', str(self.ext.live[VIEW]))
        self.assertIsNone(self.observer.inspect({'resource': 'r1'})['selection'])

    def test_wrong_origin_degradation_and_missed_events_are_not_activity(self):
        wrong = self.data(); wrong['provider'] = 'other'
        self.assertEqual(self.emit(wrong), [])
        self.ext.degraded = True
        self.assertEqual(self.emit(), [])
        self.ext.degraded = False
        self.assertTrue(self.emit())
        self.observer.on_event('missed', {})
        self.assertEqual(self.ext.live[VIEW]['profiles']['p']['state_facts'], [])

    def test_registry_lifecycle_flag_cannot_qualify_new_package_identity(self):
        self.profile['features'].update(identity_restore=True, state=False)
        self.profile['lifecycle_qualified'] = True
        cat = catalogue()
        evidence = cat['runtimes']['pi']['features']['identity_restore']['qualification'][0]
        evidence['events'] = {'start': 'evidence/start.json', 'end': 'evidence/end.json'}
        evidence['lifecycle_qualified'] = False
        self.observer = Observer(self.ext, cat)
        data = self.data(event='start')
        data['stream'] = 'agent-session'
        self.emit(data)
        self.assertIsNone(self.observer.inspect({'resource': 'r1'})['selection'])

    def test_state_sequence_gap_is_unknown_without_touching_identity_history(self):
        self.emit()
        data = self.data(writer={'id': 'producer-1', 'seq': 3, 'ordering': 'callback'})
        data.update(seq=2, packet_id='gap')
        facts = self.emit(data)
        self.assertEqual(facts[0]['state'], 'unknown')
        self.assertIn('producer_sequence_gap', facts[0]['issues'])
        self.assertFalse(any(key.startswith(PREFIX) for key in self.ext.entries))


if __name__ == '__main__':
    unittest.main()
