"""Plain UI copy never upgrades the underlying delivery evidence."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_wording as words


class WordingTests(unittest.TestCase):
    def test_pi_modes_keep_exact_policy_only_in_technical_rows(self):
        value = words.delivery_words('boundary', {'point': 'after_tool_calls', 'idle': 'start'})
        self.assertIn('after tool calls finish', value['summary'])
        self.assertNotIn('trigger=', value['summary'])
        self.assertIn('Steer (boundary) · trigger=after_tool_calls · idle=start', str(value['technical']))
        self.assertIn('about to finish', words.delivery_words('settle', {'point': 'would_stop'})['summary'])
        self.assertIn('work finishes', words.delivery_words('settle', {'point': 'settled'})['summary'])
        self.assertIn('not reported when', words.delivery_words('boundary', {})['summary'])
        self.assertIn('not reported when', words.delivery_words('boundary', {'point': '_future'})['summary'])
        self.assertIn('_future', str(words.delivery_words('boundary', {'point': '_future'})['technical']))

    def test_picker_labels_are_short_and_do_not_embed_policy_sentences(self):
        for mode, descriptor, expected in (
                ('boundary', {'point': 'after_tool_calls'}, 'Steer (after tool calls)'),
                ('settle', {'point': 'settled'}, 'Queue (when work finishes)'),
                ('settle', {'point': 'would_stop'}, 'Queue (before it stops)'),
                ('boundary', {}, 'Steer (timing unknown)'),
                ('settle', {'point': '_future'}, 'Queue (timing unknown)'),
                ('preempt', {}, 'Stop and send')):
            self.assertEqual(words.delivery_label(mode, descriptor), expected)
            self.assertLessEqual(len(expected), 26)

    def test_idle_policy_is_not_inferred_from_the_mode_name(self):
        for idle, expected in (('start', 'Starts new work when ready'), ('park', 'waits for later work'),
                               ('reject', 'Not sent when the agent is idle'), (None, 'not reported what happens when idle')):
            self.assertIn(expected, words.delivery_words('boundary', {'idle': idle})['summary'])
        self.assertIn('will not wait', words.delivery_words('start', {'busy': 'reject'})['summary'])

    def test_usage_default_is_relative_but_technical_keeps_exact_source_and_time(self):
        usage = {'at_ms': 100_000, 'source': 'pi.get_session_stats'}
        value = words.usage_words(usage, now_ms=880_000)
        self.assertEqual(value['summary'], 'Usage updated 13 min ago.')
        technical = str(value['technical'])
        for text in ('1970-01-01T00:01:40Z', '780s ago at render', 'pi.get_session_stats', 'not an activity indicator'):
            self.assertIn(text, technical)
        for stamp in (None, True, -1, '100', 881_000, 2**63):
            self.assertEqual(words.usage_words({'at_ms': stamp}, now_ms=880_000)['summary'],
                             'Usage update time not reported.')
        for absent in (None, {}, []):
            self.assertIsNone(words.usage_words(absent))

    def test_usage_technical_source_preserves_marked_prefix_clipping(self):
        import agent_transcript
        for source in ('pi.get_session_stats:' + 'x' * 260,
                       'pi.get_session_stats:' + '界' * 200,
                       '\x1b[31mpi.get_session_stats:' + '界' * 200):
            prior = agent_transcript.clip(agent_transcript.plain(source), 256)
            row = words.usage_words({'source': source})['technical'][0]
            self.assertIn('source ' + prior + ';', row['text'])
            self.assertIn('pi.get_session_stats:', row['text'])
            self.assertIn('…', row['text'])
            self.assertNotIn('\x1b', row['text'])

    def test_readiness_refusal_never_claims_the_agent_was_busy(self):
        record = {'stage': 'rejected', 'error_kind': 'busy', 'error_outcome': 'rejected',
                  'error': 'endpoint is not evidenced idle'}
        value = words.send_words(record, 'Pi')
        self.assertEqual(value['summary'], 'Pi did not confirm it was ready, so it was not sent.')
        self.assertNotIn('was busy', value['summary'])
        self.assertIn(record['error'], str(value['technical']))
        self.assertEqual((value['kind'], value['outcome']), ('busy', 'rejected'))
        record['stage'] = 'unknown'
        value = words.send_words(record, 'Pi')
        self.assertIn('may already have arrived', value['summary'])
        self.assertNotIn('not sent', value['summary'])
        for later_stage in ('unknown', 'rejected'):
            record.update(stage=later_stage, native_outcome='accepted')
            self.assertIn('accepted', words.send_words(record, 'Pi')['summary'].lower())
            self.assertNotIn('not sent', words.send_words(record, 'Pi')['summary'])

    def test_unknown_causes_do_not_become_busy_or_no_effect(self):
        record = {'stage': 'rejected', 'error_kind': 'overloaded', 'error': 'some provider limit'}
        self.assertNotIn('vqro was busy', words.send_words(record)['summary'])
        record['stage'] = 'unknown'
        self.assertIn('may already have arrived', words.send_words(record)['summary'])
        self.assertNotIn('not sent', words.send_words(record)['summary'])

    def test_command_words_keep_no_answer_separate_from_no_effect(self):
        record = {'command': 'compact', 'stage': 'running'}
        self.assertEqual(words.send_words(record, 'Pi')['summary'], 'Pi is compacting the conversation.')
        record['command_phase'] = 'finishing'
        self.assertIn('waiting for', words.send_words(record, 'Pi')['summary'].lower())
        record.update(stage='unknown', reporting_deadline=True)
        self.assertIn('may still be running', words.send_words(record, 'Pi')['summary'])
        self.assertNotIn('not sent', words.send_words(record, 'Pi')['summary'])
        record.update(stage='rejected', error='Nothing to compact (session too small)')
        self.assertEqual(words.send_words(record, 'Pi')['summary'], 'Nothing new to compact.')
        self.assertIn(record['error'], str(words.send_words(record, 'Pi')['technical']))
        record.update(stage='handled')
        self.assertEqual(words.send_words(record, 'Pi')['summary'], 'Pi compacted the conversation.')

    def test_failure_metadata_is_bounded_revised_and_cleared_with_the_error(self):
        from agent_send_queue import SendQueue
        queue = SendQueue({}, {})
        record = queue.admit({'id': 'agent'}, 'private wording fixture', 'start')
        queue.update(record, 'rejected', 'endpoint is not evidenced idle',
                     error_kind='busy' + 'x' * 1000, error_outcome='rejected')
        self.assertEqual(len(record['error_kind']), 64)
        self.assertEqual(record['error_outcome'], 'rejected')
        revision = record['revision']
        queue.update(record, 'rejected', record['error'], error_kind='busy', error_outcome='rejected')
        self.assertGreater(record['revision'], revision)
        self.assertLessEqual(queue.storage_bytes(), 256 * 1024)
        queue.update(record, 'unknown')
        for field in ('error', 'error_kind', 'error_outcome'):
            self.assertNotIn(field, record)

    def test_diagnostics_are_control_safe_and_bounded(self):
        value = words.send_words({'stage': 'rejected', 'error': '\x1b[31m' + 'x' * 5000}, '\x1b[31mPi')
        self.assertNotIn('\x1b', str(value))
        self.assertLess(len(str(value)), 2048)
        value = words.usage_words({'source': '\x1b[31m' + 'x' * 5000})
        self.assertNotIn('\x1b', str(value))
        self.assertLess(len(str(value)), 2048)


class ProducerTests(unittest.TestCase):
    def test_published_gear_policy_keeps_exact_raw_fields_reachable(self):
        import json
        import test_agent_send_queue as queue_tests
        fixture = queue_tests.SendQueueTests('test_path_starting_send_rejection_is_failed_not_unconfirmed')
        fixture.setUp()
        fixture.resource['data']['agent']['caps']['agent.send']['modes']['boundary'] = {
            'point': 'after_tool_calls', 'idle': 'park'}
        fixture.core.handlers['agents.pane']({'resource': 'r2'})
        panel = fixture.core.live['agents-pane-r2']
        row = next(row for row in panel['items'] if row.get('id') == 'delivery-mode-boundary')
        self.assertNotIn('trigger=', row['text'])
        self.assertFalse(row['expanded'])
        self.assertIn('trigger=after_tool_calls', json.dumps(row['children']))
        self.assertIn('idle=park', json.dumps(row['children']))

    def test_expanded_send_row_keeps_wrapped_message_preview(self):
        import json
        import test_agent_send_queue as queue_tests
        fixture = queue_tests.SendQueueTests('test_path_starting_send_rejection_is_failed_not_unconfirmed')
        fixture.setUp()
        message = 'message beginning ' + 'middle ' * 20 + 'unique tail'
        record = fixture.agents.send_queue.admit(fixture.resource, message, 'start')
        fixture.agents.send_queue.update(record, 'rejected', 'endpoint is not evidenced idle')
        fixture.agents.publish_panel(fixture.resource)
        row = fixture.queue()[0]
        self.assertIn(message, json.dumps(row['children']))
        preview = next(child for child in row['children'] if child.get('text') == 'Message preview')
        self.assertFalse(preview['expanded'])
        self.assertTrue(preview['children'][0]['wrap'])

    def test_picker_has_short_labels_and_plain_context_for_only_declared_options(self):
        import test_agent_send_queue as queue_tests
        fixture = queue_tests.SendQueueTests('test_path_starting_send_rejection_is_failed_not_unconfirmed')
        fixture.setUp()
        fixture.resource['data']['agent']['caps']['agent.send']['modes'] = {
            'start': {'busy': 'reject'}, 'boundary': {'point': 'after_tool_calls', 'idle': 'start'}}
        composer = next(row for row in fixture.agents.bottom_rows(fixture.resource) if row.get('type') == 'composer')
        picker = composer['controls'][0]
        self.assertEqual(picker['options'], [{'label': 'Auto', 'value': 'auto'},
                                           {'label': 'Steer (after tool calls)', 'value': 'boundary'}])
        self.assertEqual(picker['options_title'], 'When to send')
        self.assertIn('after tool calls finish', picker['options_description'])
        self.assertNotIn('Queue:', picker['options_description'])
        self.assertNotIn('trigger=', str(picker))

    def test_real_shaped_rejection_reaches_plain_reason_and_keeps_raw_details(self):
        import test_agent_send_queue as queue_tests
        from unittest import mock
        from vqro_ext import VqroError
        fixture = queue_tests.SendQueueTests('test_path_starting_send_rejection_is_failed_not_unconfirmed')
        fixture.setUp()
        original = fixture.core.call
        def refused(method, args):
            if method == 'resource.invoke':
                raise VqroError('endpoint is not evidenced idle', 'busy', data={'outcome': 'rejected'})
            return original(method, args)
        with mock.patch.object(fixture.core, 'call', side_effect=refused):
            with self.assertRaises(VqroError) as caught:
                fixture.agents.compose(fixture.args())
        record = fixture.agents.send_queue.get('r2', caught.exception.data['queue_entry'])
        self.assertEqual((record['error_kind'], record['error_outcome']), ('busy', 'rejected'))
        row = fixture.queue()[0]
        self.assertIn('did not confirm it was ready', str(row))
        self.assertIn('endpoint is not evidenced idle', str(row))
        self.assertNotIn('Edit opens this row', str(row))
        self.assertFalse(any('trigger=' in text for text, _ in fixture.core.notices))


if __name__ == '__main__':
    unittest.main()
