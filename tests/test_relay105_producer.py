"""Relay-105 producer contracts; fake core only, no native effects."""
import unittest

import test_agent_pane as pane


class ProducerStatusTests(unittest.TestCase):
    def setUp(self):
        pane.AgentPane.setUp(self)
        self.resource = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}})
        self.resource['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live', 'epoch': 'e1',
            'caps': {'rev': 7, 'agent.send': {'modes': {'start': {}}}}}
        pane.AgentPane.feed(self, pane.snapshot({}))

    feed = pane.AgentPane.feed

    def test_send_problems_are_one_status_per_condition_with_counts_and_no_replay(self):
        for stage in ('unknown', 'unknown', 'rejected', 'admitted'):
            record = self.agents.send_queue.admit(self.resource, 'private send fixture', 'start')
            self.agents.send_queue.update(record, stage)
        self.agents.publish_panel(self.resource)
        rows = self.core.live['agents-r2']['items']
        statuses = [row for row in rows if row.get('display_hint') == 'status']
        self.assertEqual([row['text'] for row in statuses], ['2 sends not confirmed', '1 send failed'])
        for row in statuses:
            self.assertLessEqual(len(row['short']), 16)
            self.assertEqual(row['command'], 'agents.send_queue')
            self.assertFalse(row['expanded'])
            self.assertNotIn('requires', row, 'old clients must render this ordinary item inline')
            self.assertNotIn('essential', row)
            self.assertEqual(row['actions'][0]['style'], 'control')
        ids = [row['id'] for row in statuses]
        for record in self.agents.send_queue.records.values():
            self.agents.send_queue.update(record, 'inserted')
        self.agents.publish_panel(self.resource)
        self.assertFalse(any(row.get('id') in ids for row in self.core.live['agents-r2']['items']))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))


if __name__ == '__main__':
    unittest.main()
