"""Human-chosen Auto: native follow-up while busy, otherwise held inline without a popup."""
import unittest
from unittest.mock import patch

import test_agent_pane as pane
import test_agent_send_queue as queue_tests


class AutoPolicyTests(unittest.TestCase):
    setUp = queue_tests.SendQueueTests.setUp
    feed = queue_tests.SendQueueTests.feed
    args = queue_tests.SendQueueTests.args
    queue = queue_tests.SendQueueTests.queue

    def settle(self):
        self.resource['data']['agent']['caps']['agent.send']['modes']['settle'] = {
            'point': 'would_stop', 'idle': 'start', 'batch': 'one'}

    def native(self):
        return [args for method, args in self.core.calls if method == 'resource.invoke']

    def test_busy_auto_selects_declared_settle_without_popup_and_names_it_on_the_row(self):
        self.settle()
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.compose(self.args())
        self.assertNotIn('popup', reply.get('client', {}))
        self.assertEqual(len(self.native()), 1)
        self.assertEqual(self.native()[0]['args']['mode'], 'settle')
        self.assertEqual(self.agents.send_queue.records[reply['delivery']]['mode'], 'settle')
        self.assertIn('Queue', self.queue()[0]['columns'][0])
        self.assertIn('Queue (when work finishes)', str(self.queue()[0]['children']))

    def test_auto_without_settle_holds_one_local_entry_and_only_inline_choices(self):
        for command in ('compose', 'send'):
            with self.subTest(command=command):
                self.setUp()
                self.resource['data']['agent']['state'] = 'running'
                reply = getattr(self.agents, command)(self.args())
                self.assertNotIn('popup', reply.get('client', {}))
                self.assertEqual(self.native(), [])
                record = self.agents.send_queue.records[reply['delivery']]
                self.assertEqual(record['stage'], 'choosing')
                choices = [row for row in self.queue()[0]['menu'] if row['command'] == 'agents.send_choose']
                self.assertEqual([row['args']['mode'] for row in choices], ['start', 'boundary'])
                self.resource['data']['agent']['state'] = 'idle'
                self.agents.publish_panel(self.resource)
                self.assertEqual(self.native(), [], 'local hold is never an executable scheduler')

    def test_unknown_caps_hold_without_guessing_modes_or_sending(self):
        self.resource['data']['agent']['caps'] = {}
        reply = self.agents.send({'resource': 'r2', 'mode': 'auto', 'text': 'held until declared'})
        self.assertNotIn('popup', reply.get('client', {}))
        self.assertEqual(self.agents.send_queue.records[reply['delivery']]['stage'], 'choosing')
        self.assertEqual(self.native(), [])

    def test_native_receipt_before_reply_and_later_idle_never_request_a_choice(self):
        self.settle()
        self.resource['data']['agent']['state'] = 'running'
        original = self.core.call
        def call(method, args):
            if method != 'resource.invoke':
                return original(method, args)
            self.core.calls.append((method, args))
            delivery = args['args']['delivery']
            self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': delivery, 'rev': 1,
                                'value': {'delivery': delivery, 'stage': 'queued'}}))
            return {'outcome': 'dispatched', 'data': {'receipt': {'stage': 'recorded'}}}
        with patch.object(self.core, 'call', side_effect=call):
            reply = self.agents.compose(self.args())
        record = self.agents.send_queue.records[reply['delivery']]
        self.assertEqual((record['stage'], record['native_outcome']), ('queued', 'accepted'))
        self.assertNotIn('popup', reply.get('client', {}))
        self.resource['data']['agent']['state'] = 'idle'
        self.agents.publish_panel(self.resource)
        self.assertNotIn('agents.send_choose', str(self.queue()))
        self.assertEqual(len(self.native()), 1)

    def test_idle_start_and_explicit_boundary_remain_exact(self):
        self.settle()
        self.agents.compose(self.args())
        self.resource['data']['agent']['state'] = 'running'
        self.agents.compose(dict(self.args(), mode='boundary'))
        self.assertEqual([row['args']['mode'] for row in self.native()], ['start', 'boundary'])


if __name__ == '__main__':
    unittest.main()
