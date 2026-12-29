"""Queue attribution is display-only; no inferred placement or replay."""
import unittest
from unittest.mock import patch

import test_agent_native_queue as native
from test_agent_native_queue import walk
import test_agent_pane as pane
import agent_native_queue as queue


class QueueWording(unittest.TestCase):
    setUp = native.NativeQueueRows.setUp
    feed = native.NativeQueueRows.feed
    make_v0 = native.NativeQueueRows.make_v0
    resource = native.NativeQueueRows.resource
    bottom = native.NativeQueueRows.bottom
    report = native.NativeQueueRows.report
    native_items = native.NativeQueueRows.native_items
    queue_sections = native.NativeQueueRows.queue_sections

    def test_delivery_match_shows_sender_time_without_speculative_report(self):
        self.make_v0(queue=[])
        record = self.report(text='full message ' * 40)
        rows = self.bottom([{'id': None, 'delivery': record['delivery'], 'mode': 'settle', 'preview': 'full message'}])
        item = self.native_items(rows)[0]
        self.assertEqual(item['columns'][1], 'you')
        self.assertEqual(item['badges'][0]['text'], 'after turn')
        self.assertNotIn('—', item['text'])
        self.assertFalse(any(row.get('id') == 'send-reports' for row in walk(rows)))
        self.assertFalse(any(row.get('table_header') for row in walk(rows)))
        self.assertIn('child_table', self.queue_sections(rows)[0])
        self.assertEqual(record['stage'], 'queued')

    def test_exact_complete_text_in_dispatch_window_matches_only_unique_item(self):
        self.make_v0(queue=[])
        record = self.report(text='exact short message')
        record['dispatched_ms'] = record['created_ms']
        item = {'mode': 'settle', 'preview': record['text'], 'preview_complete': True,
                'observed_at_ms': record['dispatched_ms'] + 20}
        rows = self.bottom([item])
        self.assertEqual(self.native_items(rows)[0]['columns'][1], 'you')
        rows = self.bottom([item, item])
        self.assertTrue(all('unknown sender?' in row['text'] for row in self.native_items(rows)))
        for changes in ({'preview_complete': False}, {'observed_at_ms': record['dispatched_ms'] + 60001}):
            rows = self.bottom([dict(item, **changes)])
            self.assertIn('unknown sender?', self.native_items(rows)[0]['text'])

    def test_two_dispatches_one_item_never_guesses_sender(self):
        self.make_v0(queue=[])
        for _ in range(2):
            record = self.report(text='identical')
            record['dispatched_ms'] = record['created_ms']
        rows = self.bottom([{'mode': 'settle', 'preview': 'identical', 'preview_complete': True,
                             'observed_at_ms': record['dispatched_ms'] + 10}])
        self.assertIn('unknown sender?', self.native_items(rows)[0]['text'])

    def test_edited_and_truncated_previews_never_match(self):
        self.make_v0(queue=[])
        record = self.report(text='original text')
        record['dispatched_ms'] = record['created_ms']
        for preview in ('original', 'edited text'):
            rows = self.bottom([{'mode': 'settle', 'preview': preview, 'preview_complete': True,
                                 'observed_at_ms': record['dispatched_ms'] + 10}])
            self.assertIn('unknown sender?', self.native_items(rows)[0]['text'])

    def test_pi_complete_preview_uses_first_observation_not_redraw_time(self):
        self.make_v0(queue=[])
        self.resource()['status'] = {'app': 'pi'}
        record = self.report(text='complete short text')
        record['dispatched_ms'] = record['created_ms']
        with patch('agent_native_queue.time.time_ns', return_value=(record['dispatched_ms'] + 5) * 1_000_000):
            rows = self.bottom([{'mode': 'settle', 'preview': record['text']}])
        self.assertEqual(self.native_items(rows)[0]['columns'][1], 'you')
        with patch('agent_native_queue.time.time_ns', return_value=(record['dispatched_ms'] + 600000) * 1_000_000):
            rows = self.bottom([{'mode': 'settle', 'preview': record['text']}])
        self.assertEqual(self.native_items(rows)[0]['columns'][1], 'you')

    def test_pi_utf8_clip_boundary_is_not_treated_as_complete(self):
        self.make_v0(queue=[])
        self.resource()['status'] = {'app': 'pi'}
        for length in (253, 254, 255, 256):
            self.agents.send_queue.records.clear()
            record = self.report(text='a' * length)
            record['dispatched_ms'] = record['created_ms']
            rows = self.bottom([{'mode': 'settle', 'preview': record['text']}])
            self.assertIn('unknown sender?', self.native_items(rows)[0]['text'])

    def test_asymmetric_candidate_graph_requires_mutual_uniqueness(self):
        resource = {'id': 'r', 'incarnation': 'i', 'status': {'app': 'pi'}}
        a = {'resource': 'r', 'incarnation': 'i', 'epoch': 'e', 'session': 's', 'native_outcome': 'accepted',
             'mode': 'settle', 'text': 'identical', 'delivery': 'A', 'dispatched_ms': 100000}
        b = dict(a, delivery='B', dispatched_ms=120000)
        for times in ((110000, 130000), (130000, 170000)):
            facts = {'epoch': 'e', 'session': {'id': 's'}, 'queue': [
                {'mode': 'settle', 'preview': 'identical', 'observed_at_ms': at} for at in times]}
            self.assertEqual(queue.matches(resource, facts, [a, b]), {})

    def test_unrelated_queue_mutation_never_refreshes_an_existing_items_age(self):
        resource = {'id': 'r', 'incarnation': 'i', 'status': {'app': 'pi'}}
        record = {'resource': 'r', 'incarnation': 'i', 'epoch': 'e', 'session': 's', 'native_outcome': 'accepted',
                  'mode': 'settle', 'text': 'identical', 'delivery': 'A', 'dispatched_ms': 120000}
        facts = {'epoch': 'e', 'session': {'id': 's'}, 'queue': [{'mode': 'settle', 'preview': 'identical'}]}
        observation = {}
        with patch('agent_native_queue.time.time_ns', return_value=100000 * 1_000_000):
            self.assertEqual(queue.matches(resource, facts, [], observation), {})
        with patch('agent_native_queue.time.time_ns', return_value=130000 * 1_000_000):
            self.assertEqual(queue.matches(resource, facts, [record], observation), {})
            facts['queue'].append({'mode': 'settle', 'preview': 'unrelated'})
            self.assertEqual(queue.matches(resource, facts, [record], observation), {})
            facts['queue'].reverse()
            self.assertEqual(queue.matches(resource, facts, [record], observation), {})
            # No native occurrence identity exists: disappearance/reappearance cannot make
            # an already seen text into new causal evidence for a later local send.
            facts['queue'] = []
            self.assertEqual(queue.matches(resource, facts, [record], observation), {})
            facts['queue'] = [{'mode': 'settle', 'preview': 'identical'}]
            self.assertEqual(queue.matches(resource, facts, [record], observation), {})

    def test_observation_history_is_bounded_and_saturation_never_invents_age(self):
        resource = {'id': 'r', 'incarnation': 'i', 'status': {'app': 'pi'}}
        facts = {'epoch': 'e', 'session': {'id': 's'}, 'queue': []}
        observation = {}
        with patch('agent_native_queue.time.time_ns', return_value=130000 * 1_000_000):
            for index in range(queue.MAX_OBSERVATIONS):
                facts['queue'] = [{'mode': 'settle', 'preview': str(index)}]
                queue.matches(resource, facts, [], observation)
            record = {'resource': 'r', 'incarnation': 'i', 'epoch': 'e', 'session': 's', 'native_outcome': 'accepted',
                      'mode': 'settle', 'text': 'new', 'delivery': 'A', 'dispatched_ms': 120000}
            facts['queue'] = [{'mode': 'settle', 'preview': 'new'}]
            self.assertEqual(queue.matches(resource, facts, [record], observation), {})
            self.assertEqual(len(observation['first_seen']), queue.MAX_OBSERVATIONS)
            facts['queue'][0]['delivery'] = 'A'
            self.assertEqual(queue.matches(resource, facts, [record], observation), {0: record})

    def test_other_sender_is_shown_only_for_proven_match(self):
        self.make_v0(queue=[])
        record = self.report()
        record['principal'] = 'liaison'
        self.core.resources['r7'] = {'id': 'r7', 'kind': 'agent', 'name': 'liaison', 'principal': 'liaison', 'available': True}
        rows = self.bottom([{'delivery': record['delivery'], 'mode': 'settle', 'preview': 'body'}])
        self.assertEqual(self.native_items(rows)[0]['columns'][1], 'liaison [r7]')

    def test_only_unmatched_earlier_report_has_plain_disclaimer(self):
        self.make_v0(queue=[])
        matched = self.report(text='matched')
        self.report(text='different earlier send')
        rows = self.bottom([{'delivery': matched['delivery'], 'mode': 'settle', 'preview': 'matched'},
                            {'mode': 'settle', 'preview': 'external earlier item'}])
        reports = [row for row in walk(rows) if row.get('id') == 'send-reports']
        self.assertEqual(reports, [])
        self.assertEqual(self.queue_sections(rows)[0]['hint'], 'Some may repeat your earlier sends.')
        self.assertIn('unknown sender?', self.native_items(rows)[1]['text'])

    def test_stale_epoch_or_session_never_matches_delivery(self):
        self.make_v0(queue=[])
        record = self.report()
        record['epoch'] = 'different'
        rows = self.bottom([{'delivery': record['delivery'], 'mode': 'settle', 'preview': record['text']}])
        self.assertIn('unknown sender?', self.native_items(rows)[0]['text'])

    def test_many_native_items_show_newest_five_then_collapsed_remainder(self):
        rows = self.bottom([{'mode': 'settle', 'preview': 'message ' + str(i)} for i in range(8)])
        group = self.queue_sections(rows)[0]
        visible = [row for row in group['children'] if row.get('id', '').startswith('native-item:')]
        self.assertEqual(len(visible), 5)
        self.assertTrue(visible[0]['text'].endswith('message 3'))
        self.assertTrue(visible[-1]['text'].endswith('message 7'))
        more = next(row for row in group['children'] if row.get('id') == 'send-queue-more')
        self.assertEqual(more['text'], '3 more queued')
        self.assertEqual(more['style'], 'dim')
        self.assertFalse(more['expanded'])
        self.assertEqual(len(more['children']), 3)
        self.assertIn('child_table', group)
        self.assertFalse(any(row.get('table_header') for row in walk(rows)))

    def test_many_local_items_show_newest_five_with_singular_fold(self):
        self.make_v0(queue=[])
        for i in range(6):
            record = self.agents.send_queue.admit(self.resource(), 'local ' + str(i), 'settle', principal='owner')
            self.agents.send_queue.update(record, 'choosing')
        rows = self.agents.bottom_rows(self.resource())
        group = self.queue_sections(rows)[0]
        visible = [row for row in group['children'] if row.get('id', '').startswith('send:')]
        self.assertEqual(len(visible), 5)
        self.assertTrue(visible[0]['text'].endswith('local 1'))
        more = next(row for row in group['children'] if row.get('id') == 'send-queue-more')
        self.assertEqual(more['text'], '1 more queued')
        self.assertFalse(more['expanded'])
        self.assertEqual(len(more['children']), 1)

    def test_global_testing_off_hides_saved_unavailable_status(self):
        self.core.entries['extension/test-unit'] = {'value': {'enabled': False}, 'version': 1}
        self.feed(pane.snapshot({('notice', 'testing'): {'position': 1, 'text': 'Testing checker cannot connect',
                  'vqro_status': {'id': 'testing', 'state': 'unavailable'}}}))
        self.assertFalse(any(row.get('id') == 'agents:r2:testing' for row in self.core.live['agents-r2']['items']))

    def test_testing_toggle_republishes_without_new_agent_events(self):
        self.core.entries['extension/test-unit'] = {'value': {'enabled': True}, 'version': 1}
        self.feed(pane.snapshot({('notice', 'testing'): {'position': 1, 'text': 'No current result',
                  'vqro_status': {'id': 'testing', 'state': 'unavailable'}}}))
        self.assertTrue(any(row.get('id') == 'agents:r2:testing' for row in self.core.live['agents-r2']['items']))
        self.core.entries['extension/test-unit'] = {'value': {'enabled': False}, 'version': 2}
        self.agents.event('entries', {'changes': [{'key': 'extension/test-unit'}]})
        self.assertFalse(any(row.get('id') == 'agents:r2:testing' for row in self.core.live['agents-r2']['items']))

    def test_global_testing_on_shows_plain_unavailable_reason(self):
        self.core.entries['extension/test-unit'] = {'value': {'enabled': True}, 'version': 1}
        self.feed(pane.snapshot({('notice', 'testing'): {'position': 1, 'text': 'Testing checker cannot connect',
                  'vqro_status': {'id': 'testing', 'state': 'unavailable'}}}))
        status = next(row for row in self.core.live['agents-r2']['items'] if row.get('id') == 'agents:r2:testing')
        self.assertEqual(status['text'], 'Tests unavailable: Testing checker cannot connect')


if __name__ == '__main__':
    unittest.main()
