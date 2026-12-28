"""Queue truth follows absorbed item facts, not panel publication. Fake public SDK only."""
import unittest
from unittest import mock

import test_agent_pane as pane
import test_agent_send_queue as fixture


class QueueReconciliation(unittest.TestCase):
    def setUp(self):
        self.base = fixture.SendQueueTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.agents, self.core, self.resource = self.base.agents, self.base.core, self.base.resource

    def receipt(self, delivery, stage='completed', seq=1):
        return pane.line({'op': 'put', 'seq': seq, 'kind': 'receipt', 'id': delivery, 'rev': 1,
                          'value': {'delivery': delivery, 'stage': stage}})

    def test_absorbed_receipt_reaches_status_without_any_panel_publication(self):
        reply = self.agents.compose(self.base.args())
        delivery = reply['delivery']
        self.assertEqual(self.agents.send_queue.get('r2', delivery)['stage'], 'admitted')
        stream = self.agents.conversations['r2'].stream
        effects = len([1 for method, _ in self.core.calls if method == 'resource.invoke'])
        with mock.patch.object(self.agents, 'publish_conversation') as publish:
            self.core.sinks[stream].data(self.receipt(delivery))
            self.agents.flush_conversations()  # ordinary stream-worker boundary; publisher does nothing
        publish.assert_called_once()
        self.assertEqual(self.agents.send_queue.get('r2', delivery)['stage'], 'completed')
        status = self.core.handlers['agents.delivery_status']({'resource': 'r2', 'delivery': delivery})
        self.assertEqual(status['stage'], 'completed')
        self.assertEqual(len([1 for method, _ in self.core.calls if method == 'resource.invoke']), effects)

    def test_last_valid_receipt_survives_actual_incompatible_stop_without_render(self):
        delivery = self.agents.compose(self.base.args())['delivery']
        receipt = {('receipt', delivery): {'delivery': delivery, 'stage': 'completed'}}
        with mock.patch.object(self.agents, 'publish_conversation'):
            for attempt in range(3):
                stream = self.agents.conversations['r2'].stream
                self.assertIsNotNone(stream)
                self.core.sinks[stream].data(pane.snapshot(receipt, seq=4) +
                    pane.line({'op': 'put', 'seq': 5, 'kind': 'message'}))  # SDK rejects missing id
                self.agents.flush_conversations()
                if attempt < 2:
                    pane.AgentPane.elapse(self.base)  # actual existing backoff/reattach boundary
        conversation = self.agents.conversations['r2']
        self.assertEqual(conversation.incompatible['attempts'], 3)
        self.assertIsNone(conversation.stream)
        self.assertFalse(conversation.reconstruction_ready)
        self.assertEqual(self.core.handlers['agents.delivery_status'](
            {'resource': 'r2', 'delivery': delivery})['stage'], 'completed')

    def test_receipt_after_stopped_stream_requires_real_current_reattachment(self):
        delivery = self.agents.compose(self.base.args())['delivery']
        with mock.patch.object(self.agents, 'publish_conversation'):
            for attempt in range(3):
                stream = self.agents.conversations['r2'].stream
                old_sink = self.core.sinks[stream]
                old_sink.data(pane.snapshot({}, seq=4) + pane.line({'op': 'put', 'seq': 5, 'kind': 'message'}))
                self.agents.flush_conversations()
                if attempt < 2:
                    pane.AgentPane.elapse(self.base)
            conversation = self.agents.conversations['r2']
            self.assertIsNotNone(conversation.incompatible)
            self.assertIsNone(conversation.stream)
            old_sink.data(self.receipt(delivery, seq=6))  # closed generation is NOT receipt proof
            self.agents.flush_conversations()
            self.assertEqual(self.agents.send_queue.get('r2', delivery)['stage'], 'admitted')
            self.core.handlers['agents.show']({'resource': 'r2'})  # explicit read-only reattachment
            self.agents.flush_conversations()
            self.assertIsNotNone(conversation.stream)
            self.core.sinks[conversation.stream].data(pane.snapshot({('receipt', delivery):
                {'delivery': delivery, 'stage': 'completed'}}, seq=6))
            self.agents.flush_conversations()
        self.assertEqual(self.core.handlers['agents.delivery_status'](
            {'resource': 'r2', 'delivery': delivery})['stage'], 'completed')

    def test_resource_loss_does_not_leave_an_active_row_or_invent_non_delivery(self):
        delivery = self.agents.compose(self.base.args())['delivery']
        row = self.agents.send_queue.get('r2', delivery)
        self.core.resources.pop('r2')
        self.agents.event('resource.removed', {'id': 'r2'})
        self.assertEqual(row['stage'], 'unknown')
        self.assertEqual(row['native_outcome'], 'accepted')
        self.assertNotIn(delivery, self.agents.send_queue.records)  # existing P1 gone-history eviction
        self.assertEqual(self.agents.send_queue.pruned['r2'], 1)

    def test_drawing_a_panel_never_reconciles_delivery_truth(self):
        with mock.patch.object(self.agents.send_queue, 'reconcile', wraps=self.agents.send_queue.reconcile) as reconcile:
            self.agents.panel(self.resource)
        reconcile.assert_not_called()


if __name__ == '__main__':
    unittest.main()
