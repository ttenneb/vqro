"""Plain UI copy never upgrades the underlying delivery evidence."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_wording as words


class WordingTests(unittest.TestCase):
    def test_unknown_compact_without_progress_uses_general_notice_not_a_version_diagnosis(self):
        import copy
        for phase in (None, 'dispatched'):
            record = {'command': 'compact', 'stage': 'unknown', 'error': 'exact retained diagnostic',
                      'native_outcome': 'dispatched', 'reporting_deadline': True}
            if phase is not None:
                record['command_phase'] = phase
            before = copy.deepcopy(record)
            with self.subTest(phase=phase):
                value = words.send_words(record, 'Pi')
                self.assertEqual(value['summary'], "/compact: no progress — don't resend")
                self.assertEqual(value['guidance'], 'Check the conversation first; do not send it again.')
                self.assertEqual(value['notice'], "Agents started on an older vqro version can't report it; restarting the agent enables it.")
                self.assertIn('exact retained diagnostic', str(value['technical']))
                self.assertEqual(record, before, 'copy never changes command facts or retry permissions')

    def test_compact_reported_progress_and_other_command_states_keep_existing_copy(self):
        for record, expected in (
                ({'command': 'compact', 'stage': 'running', 'command_phase': 'running'}, 'Pi is compacting the conversation.'),
                ({'command': 'compact', 'stage': 'running', 'command_phase': 'finishing'}, 'Waiting for Pi to confirm the result.'),
                ({'command': 'compact', 'stage': 'handled'}, 'Pi compacted the conversation.'),
                ({'command': 'compact', 'stage': 'dispatched'}, 'Waiting for Pi to start or report the result.'),
                ({'command': 'compact', 'stage': 'rejected'}, 'Pi reported that the command failed. See Details.'),
                ({'command': 'compact', 'stage': 'unknown', 'command_phase': 'running'},
                 'Pi has not confirmed the result. It may still be running. Check the conversation; do not resend.'),
                ({'command': 'compact', 'stage': 'unknown', 'command_phase': 'finishing'},
                 'Pi has not confirmed the result. It may still be running. Check the conversation; do not resend.'),
                ({'command': 'other', 'stage': 'unknown'},
                 'Pi has not confirmed the result. It may still be running. Check the conversation; do not resend.')):
            with self.subTest(record=record):
                value = words.send_words(record, 'Pi')
                self.assertEqual(value['summary'], expected)
                self.assertNotIn('notice', value)

    def test_script_revision_refusal_is_send_options_changed_never_pi_busy(self):
        message = 'agents.send: delivery modes changed; inspect the current declaration; nothing sent.'
        record = {'stage': 'rejected', 'error': message, 'error_kind': 'invalid', 'error_outcome': 'rejected'}
        wording = words.send_words(record, 'Pi')
        self.assertEqual(wording['summary'], "The agent's send options changed. Choose again.")
        self.assertIn(message, str(wording['technical']))
        self.assertNotIn('busy', wording['summary'])
        record.update(stage='unknown', error_outcome='indeterminate')
        self.assertIn('could not be confirmed', words.send_words(record, 'Pi')['summary'])

    def test_queued_summary_reports_the_prior_ack_not_a_current_native_observation(self):
        generic = words.send_words({'stage': 'queued', 'mode': 'start'}, 'Pi')
        settle = words.send_words({'stage': 'queued', 'mode': 'settle'}, 'Pi')
        self.assertEqual(generic['summary'], 'Pi queued it earlier.')
        self.assertEqual(settle['summary'], 'Pi queued it earlier, for after its current work. '
                         'This row cannot move it to Steer or send it again.')
        self.assertIn('held by the runtime', str(generic['technical']))
        self.assertIn(words.QUEUED_SETTLE_TECHNICAL, str(settle['technical']))
        self.assertNotIn("Waiting in the agent's queue", generic['summary'] + settle['summary'])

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

    def test_auto_words_match_native_queue_or_inline_choice_not_old_popup_policy(self):
        value = words.auto_words()
        self.assertIn('Prompt when ready', value['summary'])
        self.assertIn('Queue if available', value['summary'])
        self.assertIn('your choice', value['summary'])
        self.assertNotIn('otherwise asks how to send', value['summary'])
        self.assertIn('hold locally and choose inline', str(value['technical']))
        self.assertIn('cannot move a queued message', str(value['technical']))

    def test_queue_hint_uses_declared_short_label_and_keeps_old_hint_verbatim(self):
        value = words.queue_mode_words('settle', {'point': 'would_stop', 'idle': 'start'})
        self.assertEqual(value['summary'], 'Send option: Queue (before it stops)')
        self.assertIn('Send option: Queue (when work finishes)', str(value['technical']))
        self.assertIn('trigger=would_stop', str(value['technical']))
        self.assertEqual(words.queue_mode_words('settle', {})['summary'], 'Send option: Queue (timing unknown)')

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

    def test_starting_rejection_preserves_explicit_no_send_copy(self):
        record = {'command': 'compact', 'stage': 'rejected', 'error_kind': 'starting',
                  'error_outcome': 'rejected', 'error': 'Not sent: Pi was still starting. Send again.'}
        value = words.send_words(record, 'Pi')
        self.assertEqual(value['summary'], 'Pi was still starting. Nothing was sent. Send again.')
        self.assertIn(record['error'], str(value['technical']))
        record.update(stage='unknown', error_outcome='indeterminate')
        value = words.send_words(record, 'Pi')
        self.assertEqual(value['summary'], "/compact: no progress — don't resend")
        self.assertIn('may still be running', str(value['technical']))
        self.assertNotIn('Nothing was sent', value['summary'])
        self.assertNotIn('Send again', value['summary'])

    def test_kind_without_error_does_not_create_starting_evidence(self):
        from agent_send_queue import SendQueue
        queue = SendQueue({}, {})
        record = queue.admit({'id': 'agent'}, 'private wording fixture', 'start')
        queue.update(record, 'rejected', error_kind='starting')
        self.assertNotIn('error_kind', record)

    def test_queued_ack_remains_an_earlier_report_not_current_holdings(self):
        record = {'stage': 'queued', 'mode': 'settle'}
        value = words.send_words(record, 'Pi')['summary']
        self.assertEqual(value, 'Pi queued it earlier, for after its current work. This row cannot move it to Steer or send it again.')
        record['mode'] = 'start'
        self.assertEqual(words.send_words(record, 'Pi')['summary'], 'Pi queued it earlier.')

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

    def test_edit_guidance_remains_plain_without_weakening_eligibility(self):
        from agent_send_queue import SendQueue
        for stage in ('rejected', 'unknown', 'choosing'):
            queue = SendQueue({}, {})
            record = queue.admit({'id': 'agent'}, 'light edit-guidance fixture', 'auto')
            queue.update(record, stage)
            rendered = queue.rows('agent', {})[0]
            self.assertTrue(any(action.get('command') == 'agents.send_edit' for action in rendered['menu']))
            children = queue.message_panel('agent', record['delivery'], {}, 'Pi')['items']
            visible = [row.get('text', '') for row in children]
            self.assertFalse(any('Edit opens' in row.get('text', '') for row in rendered['children']))
            expected = ('Edit opens this locally held message.' if stage == 'choosing' else
                        'Edit opens this row. This attempt was not sent.' if stage == 'rejected' else
                        'Edit opens this row; sending again may duplicate an earlier attempt.')
            self.assertIn(expected, visible)
            if stage == 'unknown':
                queue.note_outcome(record, 'accepted')
                self.assertFalse(queue.editable(record))
                readonly = queue.rows('agent', {})[0]
                self.assertFalse(any(action.get('command') == 'agents.send_edit' for action in readonly['menu']))
                self.assertNotIn('Edit opens this row', str(readonly))
                self.assertNotIn('sending again may duplicate an earlier attempt.', str(readonly))

    def test_inflight_guidance_waits_for_evidence_without_claiming_a_current_holding(self):
        from agent_send_queue import SendQueue
        queue = SendQueue({}, {})
        record = queue.admit({'id': 'agent'}, 'light in-flight fixture', 'start')
        for stage in ('recorded', 'dispatched'):
            queue.update(record, stage)
            self.assertFalse(queue.editable(record))
            self.assertIn('Waiting to confirm it arrived.',
                          [row.get('text', '') for row in queue.message_panel('agent', record['delivery'], {}, 'Pi')['items']])

    def test_pending_command_does_not_acquire_message_delivery_guidance(self):
        from agent_send_queue import SendQueue
        queue = SendQueue({}, {})
        record = queue.admit({'id': 'agent'}, '/compact', 'start')
        record['command'] = 'compact'
        queue.update(record, 'running')
        row = queue.rows('agent', {})[0]
        self.assertIn('compacting the conversation', str(row))
        self.assertFalse(any(action.get('command') == 'agents.send_edit' for action in row['actions']))
        self.assertNotIn('waiting for delivery evidence', str(row).lower())
        self.assertNotIn('waiting to confirm it arrived', str(row).lower())
        self.assertNotIn('edit opens', str(row).lower())

    def test_diagnostics_are_control_safe_and_bounded(self):
        value = words.send_words({'stage': 'rejected', 'error': '\x1b[31m' + 'x' * 5000}, '\x1b[31mPi')
        self.assertNotIn('\x1b', str(value))
        self.assertLess(len(str(value)), 2048)
        value = words.usage_words({'source': '\x1b[31m' + 'x' * 5000})
        self.assertNotIn('\x1b', str(value))
        self.assertLess(len(str(value)), 2048)


class ProducerTests(unittest.TestCase):
    def test_published_auto_and_queued_hints_split_plain_and_verbatim_technical(self):
        import test_agent_send_queue as queue_tests
        fixture = queue_tests.SendQueueTests('test_path_starting_send_rejection_is_failed_not_unconfirmed')
        fixture.setUp()
        modes = fixture.resource['data']['agent']['caps']['agent.send']['modes']
        modes['settle'] = {'point': 'would_stop', 'idle': 'start'}
        menu = fixture.agents.gear_panel(fixture.resource)
        delivery = next(row for row in menu['items'] if row.get('id') == 'delivery-details')
        self.assertFalse(delivery['expanded'])
        auto = next(row for row in delivery['children'] if row.get('id') == 'auto-help')
        self.assertIn('Queue if available', auto['text'])
        self.assertIn('hold locally and choose inline', str(auto['children']))
        composer = next(row for row in fixture.agents.bottom_rows(fixture.resource) if row.get('type') == 'composer')
        self.assertNotIn('options_description', composer['controls'][0])
        self.assertNotIn('otherwise asks how to send', str(composer['controls'][0]))
        record = fixture.agents.send_queue.admit(fixture.resource, 'native-held private fixture', 'settle')
        fixture.agents.send_queue.update(record, 'queued')
        row = fixture.agents.send_queue.rows('r2', modes)[0]
        self.assertEqual(row['columns'][2], 'native-held private fixture')
        self.assertEqual(row['actions'], [])
        self.assertEqual(row['badges'][0]['text'], 'with Pi', 'earlier ACK is not a second native queue item')
        self.assertFalse(row['expanded'])
        details = fixture.details(row)
        visible = [child.get('text', '') for child in details['items']]
        self.assertIn('Send option: Queue (before it stops)', visible)
        self.assertIn('Queued in the agent for after its current work. This row cannot move it to Steer or send it again.', str(details))
        self.assertIn('queued it earlier, for after its current work.', str(details))
        self.assertTrue(any('trigger=would_stop' in text for text in visible), 'exact policy remains behind the explicit Details action')
        self.assertFalse(any('trigger=' in child.get('text', '') for child in row['children']))

    def test_published_gear_policy_keeps_exact_raw_fields_reachable(self):
        import json
        import test_agent_send_queue as queue_tests
        fixture = queue_tests.SendQueueTests('test_path_starting_send_rejection_is_failed_not_unconfirmed')
        fixture.setUp()
        fixture.resource['data']['agent']['caps']['agent.send']['modes']['boundary'] = {
            'point': 'after_tool_calls', 'idle': 'park'}
        fixture.core.handlers['agents.pane']({'resource': 'r2'})
        panel = fixture.core.live['agents-pane-r2']
        delivery = next(row for row in panel['items'] if row.get('id') == 'delivery-details')
        self.assertFalse(delivery['expanded'])
        row = next(row for row in delivery['children'] if row.get('id') == 'delivery-mode-boundary')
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
        self.assertFalse(row['expanded'])
        self.assertEqual(row['children'][0]['text'], message)
        self.assertTrue(row['children'][0]['wrap'])
        self.assertFalse(row['children'][0].get('children'), 'one full body, no nested preview expander')

    def test_picker_has_short_labels_and_plain_context_for_only_declared_options(self):
        import test_agent_send_queue as queue_tests
        fixture = queue_tests.SendQueueTests('test_path_starting_send_rejection_is_failed_not_unconfirmed')
        fixture.setUp()
        fixture.resource['data']['agent']['caps']['agent.send']['modes'] = {
            'start': {'busy': 'reject'}, 'boundary': {'point': 'after_tool_calls', 'idle': 'start'}}
        composer = next(row for row in fixture.agents.bottom_rows(fixture.resource) if row.get('type') == 'composer')
        picker = composer['controls'][0]
        self.assertEqual(picker['options'], [{'label': 'Auto', 'value': 'auto', 'hint': 'now, or after current work'},
                                           {'label': 'Steer', 'value': 'boundary', 'hint': 'after current tool calls'}])
        self.assertEqual(picker['options_title'], 'When to send')
        self.assertEqual(picker['options'][1]['hint'], 'after current tool calls')
        self.assertNotIn('options_description', picker)
        self.assertNotIn('Queue:', str(picker))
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
        self.assertTrue(any(action.get('command') == 'agents.send_edit' for action in row['actions']))
        self.assertEqual(row['badges'][0]['text'], 'not sent')
        details = fixture.details(row)
        self.assertIn('did not confirm it was ready', str(details))
        self.assertIn('Edit opens this row. This attempt was not sent.', str(details))
        self.assertFalse(any(child.get('children') for child in details['items']))
        self.assertIn('endpoint is not evidenced idle', str(details))
        self.assertFalse(any('trigger=' in text for text, _ in fixture.core.notices))


if __name__ == '__main__':
    unittest.main()
