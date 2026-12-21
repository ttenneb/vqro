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

    def test_testing_status_uses_structured_evidence_and_removes_old_reply_blocks(self):
        for state, headline, style in (('out_of_date', 'Tests out of date', 'warn'),
                                       ('unavailable', 'Tests unavailable', 'warn'),
                                       ('failed', 'Tests failed', 'error')):
            self.feed(pane.snapshot({('notice', 'testing-status'): {'position': 1,
                'text': 'private testing evidence and receipt', 'vqro_status': {'id': 'testing', 'state': state}}}))
            rows = self.core.live['agents-r2']['items']
            statuses = [row for row in rows if row.get('display_hint') == 'status']
            self.assertEqual(len(statuses), 1)
            status = statuses[0]
            self.assertEqual((status['text'], status['style']), (headline, style))
            self.assertEqual(status['id'], 'agents:r2:testing')
            self.assertEqual(status['command'], 'test.unit.show')
            self.assertLessEqual(len(status['short']), 16)
            self.assertNotIn('requires', status)
            self.assertNotIn('essential', status)
            self.assertFalse(status['expanded'])
            self.assertIn('private testing evidence', str(status['children']))
            self.assertFalse(any('private testing evidence' in row.get('text', '') for row in rows))
        self.feed(pane.snapshot({
            ('notice', 'old'): {'position': 1, 'text': 'private old error', 'vqro_status': {'id': 'testing', 'state': 'failed'}},
            ('notice', 'new'): {'position': 2, 'text': 'private current receipt', 'vqro_status': {'id': 'testing', 'state': 'ok'}}}))
        self.assertFalse(any(row.get('display_hint') == 'status' for row in self.core.live['agents-r2']['items']))
        self.assertFalse(any('private old error' in row.get('text', '') for row in self.core.live['agents-r2']['items']))

    def test_unstructured_third_party_testing_words_are_never_classified(self):
        self.feed(pane.snapshot({('notice', 'third-party'): {'position': 1, 'text': '[vqro-testing] Tests failed'}}))
        rows = self.core.live['agents-r2']['items']
        self.assertFalse(any(row.get('display_hint') == 'status' for row in rows))
        self.assertTrue(any('[vqro-testing] Tests failed' in row.get('text', '') for row in rows))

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
