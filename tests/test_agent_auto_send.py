"""A retained delivery choice cannot reopen after another action consumes its revision."""
import threading
import unittest
from unittest.mock import patch

import test_agent_send_queue as queue_tests


class CheckpointLock:
    """Schedule one competing action immediately after the choosing publisher releases its lock."""
    def __init__(self):
        self.lock = threading.RLock()
        self.depth = 0
        self.action = None

    def acquire(self, *args, **kwargs):
        acquired = self.lock.acquire(*args, **kwargs)
        if acquired:
            self.depth += 1
        return acquired

    def release(self):
        self.depth -= 1
        action = self.action if self.depth == 0 else None
        if action:
            self.action = None
        self.lock.release()
        if action:
            action()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_):
        self.release()


class AutoSendTests(unittest.TestCase):
    setUp = queue_tests.SendQueueTests.setUp
    feed = queue_tests.SendQueueTests.feed
    args = queue_tests.SendQueueTests.args
    queue = queue_tests.SendQueueTests.queue

    def native(self):
        return [args for method, args in self.core.calls if method == 'resource.invoke']

    def competing_action(self, action):
        self.resource['data']['agent']['state'] = 'running'
        lock = CheckpointLock()
        self.agents.lock = lock
        original = self.agents.queue_mode_picker
        armed = []
        def picker(resource, record):
            original(resource, record)
            if not armed:
                armed.append(True)
                lock.action = lambda: action(record)
        with patch.object(self.agents, 'queue_mode_picker', side_effect=picker):
            # Explicit retained choice keeps exercising the original race after Auto becomes non-modal.
            reply = self.agents.compose(dict(self.args(), mode=None))
        return reply, self.agents.send_queue.records.get(reply['delivery'])

    def test_inline_choice_accepted_before_original_auto_reply_drops_the_late_popup(self):
        def choose(record):
            self.agents.send_choose({'resource': 'r2', 'delivery': record['delivery'], 'mode': 'boundary',
                                     'caps_rev': record['choice_caps_rev']})
        reply, record = self.competing_action(choose)
        self.assertEqual((record['stage'], record['native_outcome']), ('admitted', 'accepted'))
        self.assertNotIn('popup', reply.get('client', {}))
        self.assertNotIn('agents.send_choose', str(self.queue()))
        self.assertEqual(len(self.native()), 1)

    def test_cancel_before_original_auto_reply_drops_the_late_popup(self):
        reply, record = self.competing_action(lambda record: self.agents.send_cancel({
            'resource': 'r2', 'delivery': record['delivery']}))
        self.assertEqual(record['stage'], 'cancelled')
        self.assertNotIn('popup', reply.get('client', {}))
        self.assertEqual(self.native(), [])

    def test_changed_revision_cannot_forward_the_earlier_popup_even_if_still_choosing(self):
        reply, record = self.competing_action(self.agents.send_queue.touch)
        self.assertEqual(record['stage'], 'choosing')
        self.assertNotIn('popup', reply.get('client', {}))
        self.assertEqual(self.native(), [])

    def test_replacement_cannot_forward_the_old_delivery_popup(self):
        def replace(record):
            self.agents.send_queue.admit(self.resource, 'replacement', 'auto', replace=record)
        reply, record = self.competing_action(replace)
        self.assertIsNone(record)
        self.assertNotIn('popup', reply.get('client', {}))
        self.assertEqual(self.native(), [])

    def test_unchanged_explicit_retained_choice_still_requests_the_existing_popup(self):
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.compose(dict(self.args(), mode=None))
        self.assertEqual(reply['client']['popup']['view'], 'agents-send-r2')
        self.assertEqual(self.agents.send_queue.records[reply['delivery']]['stage'], 'choosing')
        self.assertEqual(self.native(), [])

    def test_idle_auto_still_starts_and_explicit_mode_does_not_change(self):
        self.agents.compose(self.args())
        self.resource['data']['agent']['state'] = 'running'
        self.agents.compose(dict(self.args(), mode='boundary'))
        self.assertEqual([row['args']['mode'] for row in self.native()], ['start', 'boundary'])

    def test_explicit_send_chooser_is_unchanged(self):
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.send({'resource': 'r2', 'text': 'explicit chooser'})
        self.assertEqual(reply['client']['popup']['view'], 'agents-send-r2')
        self.assertEqual(self.native(), [])


if __name__ == '__main__':
    unittest.main()
