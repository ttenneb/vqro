"""Presentation-only regressions: in-memory fixtures, no workers, sockets or processes."""
import copy
import threading
import unittest
from unittest import mock

import test_agent_pane as pane
from agent_display import Publisher, VALUE_BYTES, charge
from agent_send_queue import SendQueue, RETENTION_NOTE
from agent_view_settings import PROFILE_AXES, PROFILE_DEFAULTS, STACK_AXES
from agents import Agents
from vqro_ext import VqroError


def walk(rows):
    for row in rows:
        yield row
        for key in ('children', 'chips', 'items'):
            yield from walk(row.get(key, []))


class ViewMenu(unittest.TestCase):
    def test_stack_and_agent_use_identical_relevant_labels_order_and_pickers(self):
        import test_stack_policy as stacks
        fixture = stacks.StackPolicyTests()
        fixture.setUp()
        fixture.observe()
        result = fixture.service.agent_view(fixture.target())
        stack_rows = fixture.core.live[result['client']['popup']['view']]['items']
        agent_rows = Agents.view_rows(None, 'r2', dict(PROFILE_DEFAULTS, system='summary', hidden_senders=[], summary=[]), {})
        relevant = [row for row in agent_rows if row.get('args', {}).get('set') in PROFILE_AXES]
        pickers = [row for row in stack_rows if row.get('args', {}).get('axis') in PROFILE_AXES]
        self.assertEqual([row['text'] for row in pickers], [row['text'] for row in relevant])
        self.assertEqual([row['args']['axis'] for row in pickers], ['thinking', 'tools'])
        # Owner decision: share the component, not a broader policy. Preserve each
        # context's source-defined option order, including Stack Summary/Show.
        for row in pickers:
            self.assertEqual([option['value'] for option in row['options']], list(STACK_AXES[row['args']['axis']]))
        for row in relevant:
            self.assertEqual([option['value'] for option in row['options']], PROFILE_AXES[row['args']['set']])
        self.assertEqual([option['value'] for option in pickers[1]['options']], ['summary', 'show'])
        self.assertEqual([option['value'] for option in relevant[1]['options']], ['show', 'summary', 'hide'])
        self.assertEqual([option['label'] for option in pickers[1]['options']], ['Summary', 'Show'])
        self.assertEqual([option['label'] for option in relevant[1]['options']], ['Show', 'Summary', 'Hide'])
        self.assertEqual([row['text'] for row in relevant], ['Thinking: Hide', 'Tools: Summary'])
        system = next(row for row in agent_rows if row.get('args', {}).get('set') == 'system')
        self.assertEqual(system['text'], 'System: Summary')
        self.assertEqual([option['value'] for option in system['options']], ['show', 'summary', 'hide'])
        self.assertTrue(all('expect' in row['args'] and 'context' in row['args'] for row in pickers))
        self.assertEqual(stack_rows[-1]['command'], 'collections.settings')


class QueueUI(unittest.TestCase):
    def setUp(self):
        self.core = pane.FakeCore()
        self.resource = {'id': 'r2', 'kind': 'agent', 'name': 'Pi', 'available': True, 'data': {}}
        self.core.resources['r2'] = self.resource
        # Exercise real producers/handlers without starting Agents' conversation worker.
        self.agents = Agents.__new__(Agents)
        self.agents.ext, self.agents.lock = self.core, threading.RLock()
        self.agents.send_queue = SendQueue(self.core.live, self.core.entries)
        self.agents.modes = lambda resource: {'start': {}}
        self.agents.agent = lambda args, **kwargs: self.resource
        self.agents.invocation_inventory = lambda resource: ({}, {}, {})
        self.agents.publish_panel = mock.Mock()
        self.agents.open_send_queues, self.agents.queue_pages = set(), {}
        self.agents.send_queue_focus = {}
        self.agents.display = Publisher(self.core, lambda: set(), lambda *args: None)

    def record(self, stage='rejected', text='Retained message', principal='owner'):
        record = self.agents.send_queue.admit(self.resource, text, 'start', principal=principal)
        self.agents.send_queue.update(record, stage)
        return record

    def test_gear_delivery_and_usage_are_collapsed_with_ledger_only_in_technical(self):
        self.agents.conversations = {}
        self.agents.has_settings = lambda resource: False
        self.agents.can_stop = lambda resource: False
        self.resource['data']['agent'] = {'usage': {'at_ms': 1000, 'source': 'native.sample'}}
        content = self.agents.gear_panel(self.resource)
        delivery = next(row for row in content['items'] if row.get('text') == 'Delivery details')
        usage = next(row for row in content['items'] if row.get('text') == 'Usage details')
        for section in (delivery, usage):
            self.assertFalse(section['expanded'])
            self.assertTrue(section['children'])
        self.assertFalse(any('ledger limit' in row.get('text', '') for row in content['items']))
        self.assertFalse(any(RETENTION_NOTE in row.get('text', '') for row in content['items']))
        technical = next(row for row in delivery['children'] if row.get('text') == 'Technical details')
        self.assertTrue(any(row.get('text') == RETENTION_NOTE for row in technical['children']))

    def test_delivery_section_preserves_summaries_and_exact_technical_for_every_state(self):
        from agent_wording import delivery_words
        modes = {'start': {'busy': 'reject'},
                 'boundary': {'point': 'tool_boundary', 'idle': 'reject'},
                 'settle': {'point': 'would_stop', 'idle': 'start'}, 'admit': {}}
        self.agents.conversations = {}
        self.agents.has_settings = lambda resource: False
        self.agents.can_stop = lambda resource: False
        self.agents.modes = lambda resource: modes
        for state in ('idle', 'running', 'unknown'):
            with self.subTest(state=state):
                self.resource['data']['agent'] = {'state': state}
                items = self.agents.gear_panel(self.resource)['items']
                section = next(row for row in items if row.get('id') == 'delivery-details')
                self.assertFalse(section['expanded'])
                for mode, descriptor in modes.items():
                    row = next(row for row in section['children'] if row.get('id') == 'delivery-mode-' + mode)
                    expected = delivery_words(mode, descriptor)
                    self.assertEqual(row['text'], expected['summary'])
                    self.assertFalse(row['expanded'])
                    self.assertNotIn('trigger=', row['text'])
                    self.assertFalse(row['children'][0]['expanded'])
                    self.assertEqual(row['children'][0]['children'], expected['technical'])
                    self.assertIn('trigger=' + descriptor.get('point', 'unknown'), str(row['children']))
                    self.assertIn('idle=' + descriptor.get('idle', 'unknown'), str(row['children']))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_single_failure_popup_has_full_message_only_behind_details(self):
        message = 'a' * (64 * 1024 - 4) + 'TAIL'
        record = self.record(text=message)
        result = self.agents.show_send_queue({'resource': 'r2', 'delivery': record['delivery']})
        content = self.core.live[result['client']['popup']['view']]
        self.assertLess(charge(result['client']['popup']['view'], content), VALUE_BYTES)
        self.assertNotIn('ledger limit', str(content))
        self.assertFalse(any(message in row.get('text', '') for row in content['items']))
        details = next(row for row in content['items'] if row.get('text') == 'Details')
        self.assertFalse(details['expanded'])
        self.assertIn(message, [row.get('text') for row in walk(details['children'])])
        actions = [row for row in walk(content['items']) if row.get('command')]
        self.assertTrue(any(row.get('text') == 'Dismiss' for row in actions))
        self.assertTrue(any(row['command'] == 'agents.send_retry' for row in actions))
        self.assertFalse(any('Clear failed' in row.get('text', '') for row in actions))

    def test_clear_failed_requires_two_failed_rows_and_never_includes_unknown(self):
        self.record()
        self.record('unknown')
        content = self.agents.queue_panel(self.resource)
        self.assertFalse(any('Clear failed' in row.get('text', '') for row in walk(content['items'])))
        self.record()
        content = self.agents.queue_panel(self.resource)
        clear = next(row for row in walk(content['items']) if row.get('text', '').startswith('Clear failed'))
        self.assertEqual(clear['args']['states'], ['failed'])

    def test_exact_row_dismiss_preserves_other_failed_rows(self):
        first, second = self.record(), self.record()
        args = {'resource': 'r2', 'delivery': first['delivery'], 'states': ['failed'],
                'selection': [{'delivery': first['delivery'], 'revision': self.agents.send_queue.revision(first)}]}
        result = self.agents.queue_dismiss(args)
        self.assertEqual([row['delivery'] for row in result['removed']], [first['delivery']])
        self.assertIn(second['delivery'], self.agents.send_queue.records)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_exact_unknown_dismiss_confirmation_stays_scoped_and_revision_fenced(self):
        first, second = self.record('unknown'), self.record('unknown')
        args = {'resource': 'r2', 'delivery': first['delivery'], 'states': ['unconfirmed'],
                'selection': [{'delivery': first['delivery'], 'revision': self.agents.send_queue.revision(first)}]}
        result = self.agents.queue_dismiss(args)
        self.assertEqual(result['removed'], [])
        self.assertTrue(result['confirmation_required'])
        self.assertEqual(result['apply_args']['delivery'], first['delivery'])
        self.agents.send_queue.touch(first)
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaises(VqroError):
            self.agents.queue_dismiss(result['apply_args'])
        self.assertEqual(before, self.agents.send_queue.records)
        self.assertIn(second['delivery'], before)

    def test_unknown_command_dismiss_keeps_may_finish_warning_and_cancel_default(self):
        record = self.record('unknown', text='/compact')
        record.update(command='compact', reporting_deadline=True, native_outcome='accepted')
        self.agents.send_queue.touch(record)
        self.agents.invocation_inventory = lambda resource: ({}, {}, {'runtime': {'name': 'Pi'}})
        other = self.record('unknown')
        action = self.agents.send_queue.dismiss_row_action(record)
        question = self.agents.queue_dismiss(action['args'])
        content = self.core.live[question['client']['popup']['view']]
        self.assertEqual(content['title'], '1 command may still finish in Pi — clear anyway?')
        self.assertEqual(content['items'][0]['text'], 'Cancel')
        self.assertIs(content['items'][0]['args']['value'], False)
        self.agents.queue_dismiss(content['items'][0]['args'])
        self.assertFalse(record.get('command_cleared'))
        self.agents.queue_dismiss(content['items'][-1]['args'])
        self.assertTrue(record['command_cleared'])
        self.assertEqual(record['native_outcome'], 'accepted')
        self.assertIn(record['delivery'], self.agents.send_queue.records, 'late result correlation must survive')
        self.assertIn(other['delivery'], self.agents.send_queue.records)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_focused_details_do_not_mutate_a_wording_helpers_technical_list(self):
        record = self.record()
        technical = [{'type': 'text', 'text': 'source diagnostic'}]
        before = copy.deepcopy(technical)
        with mock.patch('agent_send_queue.send_words', return_value={'summary': 'Not sent.', 'technical': technical}):
            self.agents.send_queue.message_panel('r2', record['delivery'], {'start': {}}, 'Pi')
        self.assertEqual(technical, before)

    def test_gear_native_queue_uses_plain_labels_without_the_legacy_formatter(self):
        self.agents.conversations = {}
        self.agents.has_settings = lambda resource: False
        self.agents.can_stop = lambda resource: False
        self.agents.supported = lambda *args: False
        self.resource['data']['agent'] = {'queue': [{'mode': 'start', 'preview': 'native preview'}]}
        with mock.patch('agents.mode_label', side_effect=AssertionError('legacy formatter is not the gear seam')):
            content = self.agents.gear_panel(self.resource)
        delivery = next(row for row in content['items'] if row.get('id') == 'delivery-details')
        native = next(row for row in delivery['children'] if row.get('id') == 'queue')
        self.assertEqual(native['children'][0]['text'], 'Prompt: native preview')
        self.assertEqual(native['text'], '1 message waiting in Pi')

    def test_unknown_confirmation_removes_only_the_selected_row_without_native_effect(self):
        first, second = self.record('unknown'), self.record('unknown')
        action = self.agents.send_queue.dismiss_row_action(first)
        question = self.agents.queue_dismiss(action['args'])
        self.assertIn('may have arrived', question['message'])
        self.assertIn(first['delivery'], self.agents.send_queue.records)
        result = self.agents.queue_dismiss(question['apply_args'])
        self.assertEqual([row['delivery'] for row in result['removed']], [first['delivery']])
        self.assertIn(second['delivery'], self.agents.send_queue.records)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_foreign_row_cannot_be_disclosed_or_dismissed_by_delivery_knowledge(self):
        record = self.record(principal='another-sender')
        self.core.caller_record['principal'] = 'not-owner'
        with self.assertRaises(VqroError):
            self.agents.show_send_queue({'resource': 'r2', 'delivery': record['delivery']})
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaises(VqroError):
            self.agents.queue_dismiss(self.agents.send_queue.dismiss_row_action(record)['args'])
        self.assertEqual(before, self.agents.send_queue.records)
        self.assertEqual(self.core.live, {})

    def test_row_dismiss_without_revision_is_refused(self):
        record = self.record()
        with self.assertRaises(VqroError):
            self.agents.queue_dismiss({'resource': 'r2', 'delivery': record['delivery'], 'states': ['failed']})
        self.assertIn(record['delivery'], self.agents.send_queue.records)

    def test_clear_failed_snapshot_refuses_new_rows_and_keeps_unknown(self):
        self.record(); self.record()
        unknown = self.record('unknown')
        action = self.agents.send_queue.dismiss_action('r2')
        self.record()
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaises(VqroError):
            self.agents.queue_dismiss(action['args'])
        self.assertEqual(before, self.agents.send_queue.records)
        fresh = self.agents.send_queue.dismiss_action('r2')
        removed = self.agents.queue_dismiss(fresh['args'])['removed']
        self.assertEqual(len(removed), 3)
        self.assertEqual(set(self.agents.send_queue.records), {unknown['delivery']})

    def test_accepted_unknown_keeps_existing_no_retry_edit_or_dismiss_eligibility(self):
        record = self.record('unknown')
        record['native_outcome'] = 'accepted'
        actions, _ = self.agents.send_queue.row_actions(record, {'start': {}})
        self.assertEqual(actions, [])
        self.assertIsNone(self.agents.send_queue.dismiss_action('r2'))

    def test_shared_resource_focus_never_retargets_captured_actions(self):
        first, second = self.record(text='first body'), self.record(text='second body')
        result = self.agents.show_send_queue({'resource': 'r2', 'delivery': first['delivery']})
        target = result['client']['popup']['view']
        first_content = copy.deepcopy(self.core.live[target])
        first_action = next(row for row in walk(first_content['items']) if row.get('text') == 'Dismiss')
        changed = self.agents.show_send_queue({'resource': 'r2', 'delivery': second['delivery']})
        self.assertEqual(changed['client']['popup']['view'], target, 'approved resource-shared popup identity')
        self.assertEqual(changed['client']['popup']['reveal'], 'send:' + second['delivery'])
        details = next(row for row in self.core.live[target]['items'] if row.get('text') == 'Details')
        self.assertEqual(details['children'][0]['text'], 'second body')
        for row in walk(first_content['items']):
            if row.get('command', '').startswith('agents.'):
                self.assertEqual(row['args']['selected_resource'], 'r2')
        removed = self.agents.queue_dismiss(first_action['args'])['removed']
        self.assertEqual([row['delivery'] for row in removed], [first['delivery']])
        self.assertIn(second['delivery'], self.agents.send_queue.records)

    def test_removed_focused_record_discloses_gap_instead_of_another_message(self):
        record = self.record(text='body no longer retained')
        result = self.agents.show_send_queue({'resource': 'r2', 'delivery': record['delivery']})
        target = result['client']['popup']['view']
        del self.agents.send_queue.records[record['delivery']]
        self.record(text='another message')
        self.agents.publish(target, self.agents.queue_panel(self.resource))
        content = self.core.live[target]
        self.assertEqual(content['title'], 'Message no longer retained')
        self.assertNotIn('body no longer retained', str(content))
        self.assertNotIn('another message', str(content))
        self.assertFalse(any(row.get('command') == 'agents.send_retry' for row in walk(content['items'])))

    def test_exact_64k_unicode_and_escaped_message_survives_fixed_publication(self):
        message = ('雪\"\\\\' * 10922) + 'xyzw'
        self.assertEqual(len(message.encode()), 65536)
        record = self.record(text=message)
        result = self.agents.show_send_queue({'resource': 'r2', 'delivery': record['delivery']})
        content = self.core.live[result['client']['popup']['view']]
        details = next(row for row in content['items'] if row.get('text') == 'Details')
        self.assertEqual(details['children'][0]['text'], message)
        self.assertLess(charge(result['client']['popup']['view'], content), VALUE_BYTES)

    def test_single_problem_opens_focused_but_all_messages_does_not_loop(self):
        self.record()
        result = self.agents.show_send_queue({'resource': 'r2'})
        self.assertEqual(result['client']['popup']['view'], 'agents-send-queue-r2')
        self.assertTrue(result['client']['popup']['reveal'].startswith('send:'))
        all_messages = self.agents.show_send_queue({'resource': 'r2', 'all': True})
        content = self.core.live[all_messages['client']['popup']['view']]
        group = next(row for row in content['items'] if row.get('text') == 'Needs attention')
        self.assertEqual(len(group['children']), 1)
        self.assertFalse(any('ledger limit' in row.get('text', '') for row in content['items']))

    def test_stage1_native_duplicates_and_earlier_history_remain_independent(self):
        record = self.record('queued', text='same preview')
        self.agents.modes = lambda resource: {}
        self.agents.supported = lambda *args: False
        self.agents.v0 = lambda *args: False
        self.agents.schedule_queue_retirement = mock.Mock()
        self.resource['data']['agent'] = {'epoch': 'e1', 'queue': [
            {'mode': 'settle', 'preview': 'same preview'}, {'mode': 'settle', 'preview': 'same preview'}]}
        rows = self.agents.bottom_rows(self.resource)
        native = next(row for row in rows if row.get('id') == 'send-queue')
        self.assertEqual(native['text'], 'Queue · 2', 'earlier history is not a third queue item')
        occurrences = [row for row in native['children'] if row.get('id', '').startswith('native-item:')]
        self.assertEqual(len(occurrences), 2)
        self.assertNotEqual(occurrences[0]['id'], occurrences[1]['id'])
        self.assertNotIn(record['delivery'], str(occurrences))
        self.assertEqual(native['children'][0]['id'], 'send-reports')
        self.assertEqual(native['children'][0]['text'], '1 earlier message may be in this list')
        self.assertEqual(len([row for row in rows if row.get('id') == 'send-queue']), 1)
        self.assertFalse(any(row.get('id') == 'send-native-queue' for row in rows))

    def test_stage1_unavailable_native_queue_keeps_nested_honest_history_hint(self):
        self.record('queued')
        self.agents.modes = lambda resource: {}
        self.agents.supported = lambda *args: False
        self.agents.v0 = lambda *args: False
        self.agents.schedule_queue_retirement = mock.Mock()
        self.resource['data']['agent'] = {'incomplete': ['queue']}
        rows = self.agents.bottom_rows(self.resource)
        native = next(row for row in rows if row.get('id') == 'send-native-queue')
        self.assertIn('details unavailable', native['text'])
        self.assertTrue(native['expanded'])
        self.assertEqual(native['children'][0]['text'], '1 sent earlier')
        self.assertFalse(any(row.get('id') == 'send-reports' for row in rows))
        self.assertFalse(any(row.get('id', '').startswith('native-item:') for row in walk(native['children'])))

    def test_stage1_earlier_ack_stays_history_not_a_current_popup_queue_item(self):
        record = self.record('queued', text='earlier native handoff')
        self.assertTrue(self.agents.send_queue.earlier_report(record))
        pinned = self.agents.send_queue.rows('r2', {'start': {}}, section='pinned', native_items_visible=True)
        self.assertEqual([row['id'] for row in pinned], ['send-reports'])
        self.assertEqual(pinned[0]['text'], '1 earlier message may be in this list')
        content = self.agents.queue_panel(self.resource)
        history = next(row for row in content['items'] if row.get('text') == 'History')
        self.assertEqual(history['children'][0]['id'], 'send:' + record['delivery'])
        self.assertEqual(history['children'][0]['columns'][0], 'Accepted')
        self.assertFalse(any(row.get('text') == 'Waiting or sending' for row in content['items']))
        result = self.agents.show_send_queue({'resource': 'r2', 'delivery': record['delivery']})
        focused = self.core.live[result['client']['popup']['view']]
        self.assertTrue(focused['title'].startswith('Message to Pi · sent earlier  '))
        self.assertIn('queued it earlier', focused['items'][1]['text'])

    def test_focused_popup_target_is_in_the_real_resource_declarations(self):
        self.agents.supported = lambda *args: False
        self.agents.has_settings = lambda resource: False
        self.agents.can_stop = lambda resource: False
        declarations = self.agents.declarations([self.resource])
        record = self.record()
        result = self.agents.show_send_queue({'resource': 'r2', 'delivery': record['delivery']})
        key = 'view/' + result['client']['popup']['view']
        self.assertIn(key, declarations, 'live-only content cannot declare a popup renderer')
        self.assertEqual(declarations[key]['kind'], 'panel')

    def test_focused_popup_does_not_fall_back_to_another_delivery(self):
        self.record()
        with self.assertRaises(VqroError):
            self.agents.show_send_queue({'resource': 'r2', 'delivery': 'missing'})


if __name__ == '__main__':
    unittest.main()
