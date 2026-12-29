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
    details = queue_tests.SendQueueTests.details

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
        self.assertEqual(self.queue()[0]['badges'][0]['text'], 'with Pi')
        self.assertIn('would_stop', str(self.details(self.queue()[0])), 'the declared native point remains in Details')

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
        self.assertEqual(self.queue()[0]['actions'], [], 'native queued input cannot be resent or converted')
        self.assertEqual(self.queue()[0]['badges'][0]['text'], 'with Pi')
        self.assertIn('would_stop', str(self.details(self.queue()[0])))
        control = next(row for row in self.agents.bottom_rows(self.resource) if row.get('type') == 'composer')['controls'][0]
        self.assertIn('boundary', [option['value'] for option in control['options']], 'Steer remains available for new input')
        self.assertEqual(len(self.native()), 1)

    def test_local_held_row_has_one_step_steer_and_sends_exactly_once(self):
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.compose(self.args())
        steer = next(action for action in self.queue()[0]['menu'] if action.get('args', {}).get('mode') == 'boundary')
        self.agents.send_choose(steer['args'])
        self.assertEqual(len(self.native()), 1)
        self.assertEqual(self.native()[0]['args']['delivery'], reply['delivery'])
        self.assertEqual(self.native()[0]['args']['mode'], 'boundary')

    def test_command_and_native_queue_rows_keep_separate_reporting(self):
        self.settle()
        queue = self.agents.send_queue
        command = queue.admit(self.resource, '/compact', 'auto', principal='owner')
        command.update(command='compact', command_phase='running')
        queue.update(command, 'running')
        message = queue.admit(self.resource, 'follow-up message', 'settle', principal='owner')
        queue.update(message, 'queued')
        rows = {row['id']: row for row in queue.rows('r2', self.agents.modes(self.resource))}
        command_row, message_row = rows['send:' + command['delivery']], rows['send:' + message['delivery']]
        self.assertEqual(command_row['columns'][:2], ['Compacting…', '/compact'])
        self.assertNotIn('Send option', str(command_row['children']))
        self.assertNotIn('Queued in the agent', str(command_row['children']))
        self.assertEqual(message_row['columns'][2], 'follow-up message')
        self.assertEqual(message_row['badges'][0]['text'], 'with Pi')
        self.assertIn('would_stop', str(self.details(message_row)))
        pinned = queue.rows('r2', self.agents.modes(self.resource), section='pinned')
        self.assertNotIn('send:' + message['delivery'], str(pinned), 'native-owned message is history-only')
        hint = next(row for row in pinned if row.get('id') == 'send-reports')
        self.assertEqual(hint['text'], '1 sent earlier')
        self.assertIn('send:' + command['delivery'], str(pinned), 'running commands retain separate reporting')
        self.assertEqual(message_row['actions'], [])
        self.assertFalse(queue.dismissible(message), 'positive message admission cannot be Cleared')
        revision = command['revision']
        queue.command_result(command, {'command': 'compact', 'native_success': True})
        self.assertGreater(command['revision'], revision)
        self.assertTrue(queue.dismissible(command), 'settled command reports retain their distinct Clear policy')
        self.assertFalse(queue.dismissible(message))

    def test_idle_start_and_explicit_boundary_remain_exact(self):
        self.settle()
        self.agents.compose(self.args())
        self.resource['data']['agent']['state'] = 'running'
        self.agents.compose(dict(self.args(), mode='boundary'))
        self.assertEqual([row['args']['mode'] for row in self.native()], ['start', 'boundary'])


if __name__ == '__main__':
    unittest.main()
