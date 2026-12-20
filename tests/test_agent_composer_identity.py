"""A draft's row identity follows its target, never a cosmetic or inventory update."""
import copy
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import test_agent_pane as source


class ComposerIdentity(unittest.TestCase):
    def setUp(self):
        self.fixture = source.AgentPane(); self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app, self.core = self.fixture.agents, self.fixture.core
        self.fixture.make_v0()
        self.resource = self.core.resources['r2']
        self.resource['incarnation'] = 'incarnation-old'
        self.resource['data']['agent']['session'] = {'id': 'session-old'}

    def composer(self):
        return next(row for row in self.app.bottom_rows(self.resource) if row.get('type') == 'composer')

    def test_session_and_incarnation_each_change_the_composer_identity(self):
        old = self.composer()
        self.resource['data']['agent']['session']['id'] = 'session-new'
        session = self.composer()
        self.assertNotEqual(old['id'], session['id'])
        self.resource['incarnation'] = 'incarnation-new'
        incarnation = self.composer()
        self.assertNotEqual(session['id'], incarnation['id'])
        self.assertEqual(self.composer()['id'], incarnation['id'])
        for row in (old, session, incarnation):
            self.assertTrue(row['id'].startswith('compose:'))
            self.assertLessEqual(len(row['id'].encode()), 128)
            self.assertEqual(row['command'], 'agents.compose')
            self.assertEqual(row['args']['resource'], 'r2')
            self.assertIn('caps_rev', row['args'])
            self.assertIn('inventory_rev', row['args'])
            self.assertEqual(row['args']['inventory_epoch'], 'e1')

    def test_ordinary_updates_keep_identity_while_args_fences_still_update(self):
        old = self.composer()
        self.resource['name'] = 'Renamed'
        facts = self.resource['data']['agent']
        facts['session'].update(cwd='/project', model={'id': 'different-model'})
        facts['state'] = 'running'
        facts['usage'] = {'tokens': {'input': 9, 'output': 7}}
        facts['caps']['rev'] += 1
        values = copy.deepcopy(source.CONVERSATION)
        values['startup', 'current'] = {'runtime': {'name': 'Pi'}}
        self.fixture.feed(source.snapshot(values))
        changed = self.composer()
        self.assertEqual(changed['id'], old['id'])
        self.assertNotEqual(changed['args']['caps_rev'], old['args']['caps_rev'])
        self.assertNotEqual(changed['args']['inventory_rev'], old['args']['inventory_rev'])
        self.assertEqual(changed['args']['inventory_epoch'], old['args']['inventory_epoch'])

    def test_native_stream_epoch_without_session_change_still_changes_target_identity(self):
        old = self.composer()
        self.fixture.feed(source.snapshot(source.CONVERSATION).replace(b'"epoch": "e1"', b'"epoch": "e2"'))
        changed = self.composer()
        self.assertNotEqual(changed['id'], old['id'])
        self.assertEqual(changed['args']['inventory_epoch'], 'e2')


if __name__ == '__main__':
    unittest.main()
