"""Native queue observations are not the local send ledger; no processes or sleeps."""
import copy
import json
import unittest

import test_agent_pane as pane
from vqro_ext import VqroError


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get('children', []))


class NativeQueueRows(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed
    make_v0 = pane.AgentPane.make_v0

    def resource(self):
        return self.core.resources['r2']

    def bottom(self, queue, **facts):
        self.make_v0(queue=queue, **facts)
        self.core.calls.clear()
        before = copy.deepcopy(self.agents.send_queue.records)
        rows = self.agents.bottom_rows(self.resource())
        self.assertEqual(before, self.agents.send_queue.records, 'projection never mutates retained send evidence')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        return rows

    def native_group(self, rows):
        # An observation hint can live inside the one combined Queue root.
        hints = [row for row in walk(rows) if row.get('id') == 'send-native-queue']
        return hints[0] if hints else next(row for row in rows if row.get('id') == 'send-queue')

    def native_items(self, rows):
        return [row for row in walk(rows) if row.get('id', '').startswith('native-item:')]

    def report(self, stage='queued', text='same native text'):
        record = self.agents.send_queue.admit(self.resource(), text, 'settle', principal='owner')
        self.agents.send_queue.note_outcome(record, 'accepted')
        self.agents.send_queue.update(record, stage)
        return record

    def command_report(self, stage='handled', error=None):
        record = self.agents.send_queue.admit(self.resource(), '/compact', 'admit', principal='owner')
        record['command'] = 'compact'
        self.agents.send_queue.update(record, stage, error)
        return record

    def queue_sections(self, rows):
        return [row for row in walk(rows) if row.get('id') == 'send-queue']

    def test_pi_held_item_and_finished_compact_have_one_queue_without_finished_row(self):
        self.make_v0(queue=[])
        record = self.command_report()
        rows = self.bottom([{'mode': 'settle', 'preview': 'actual held follow-up'}])
        sections = self.queue_sections(rows)
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]['text'], 'Queue 1')
        self.assertFalse(any('Compacted' in row.get('text', '') for row in walk(sections)))
        history = self.agents.send_queue.rows('r2', self.agents.modes(self.resource()))
        self.assertTrue(any(row.get('id') == 'send:' + record['delivery'] for row in history))

    def test_settled_command_feedback_is_not_a_queue_even_before_old_retirement_deadline(self):
        for stage, error in (('handled', None), ('rejected', 'Already compacted'),
                             ('rejected', 'native command failed'), ('cancelled', None)):
            with self.subTest(stage=stage, error=error):
                self.agents.send_queue.records.clear()
                self.make_v0(queue=[])
                record = self.command_report(stage, error)
                rows = self.bottom([])
                self.assertFalse(self.queue_sections(rows))
                self.assertEqual(record['stage'], stage, 'presentation cannot manufacture a result')
                feedback = [row for row in rows if row.get('id') == 'send:' + record['delivery']]
                self.assertEqual(len(feedback), 1)
                self.assertNotIn('pin', feedback[0])
                self.assertFalse(feedback[0].get('spinner'))
                if self.agents.send_queue.command_ok(record):
                    self.assertEqual(feedback[0]['style'], 'dim')

    def test_native_and_local_held_items_share_one_waiting_count_and_table(self):
        self.make_v0(queue=[])
        record = self.agents.send_queue.admit(self.resource(), 'still local', 'auto', principal='owner')
        self.agents.send_queue.update(record, 'choosing')
        rows = self.bottom([{'mode': 'settle', 'preview': 'native held'}])
        sections = self.queue_sections(rows)
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]['text'], 'Queue 2')
        self.assertIn('child_table', sections[0])
        self.assertEqual(len(self.native_items(sections)), 1)
        self.assertTrue(any(row.get('id') == 'send:' + record['delivery'] for row in walk(sections)))

    def test_unobserved_native_queue_qualifies_local_count_without_claiming_total(self):
        self.make_v0(queue=[])
        record = self.agents.send_queue.admit(self.resource(), 'still local', 'auto', principal='owner')
        self.agents.send_queue.update(record, 'choosing')
        rows = self.bottom(None, state='running')
        sections = self.queue_sections(rows)
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]['text'], 'Queue unknown')
        self.assertIsNone(self.resource()['data']['agent']['queue'])
        self.assertEqual(sections[0]['hint'], 'Queue not reported. See History.')

    def test_unavailable_native_observations_count_only_local_entries_in_one_section(self):
        for queue, facts, stale in ((None, {'incomplete': ['queue']}, False),
                                    ([{'mode': 'settle', 'preview': 'x'}] * 33, {}, False),
                                    ([], {}, True), (None, {'lifecycle': 'ended'}, False)):
            with self.subTest(facts=facts, stale=stale):
                self.agents.send_queue.records.clear()
                self.make_v0(queue=[])
                record = self.agents.send_queue.admit(self.resource(), 'local draft', 'auto')
                self.agents.send_queue.update(record, 'choosing')
                self.resource()['stale'] = stale
                try:
                    rows = self.bottom(queue, **facts)
                    sections = self.queue_sections(rows)
                    self.assertEqual(len(sections), 1)
                    self.assertEqual(sections[0]['text'], 'Queue unknown')
                    self.assertFalse(self.native_items(rows))
                    self.assertEqual(sections[0]['hint'], 'Queue not reported. See History.')
                    self.assertEqual(self.resource()['data']['agent']['queue'], queue)
                finally:
                    self.resource().pop('stale', None)

    def test_real_producer_queue_goldens_keep_feedback_before_one_activity_and_composer(self):
        from agent_view_fixture import queue_cases
        from pathlib import Path
        actual = queue_cases()
        frozen = json.loads((Path(__file__).parent / 'fixtures/client/agent-view-modes.json').read_text())['cases']
        self.assertEqual(actual, [case for case in frozen if case['name'].startswith('queue-')])
        for case in actual:
            with self.subTest(case=case['name']):
                rows = case['panel']['items']
                queues = self.queue_sections(rows)
                self.assertEqual(len(queues), 1)
                self.assertNotIn('_waiting_count', str(rows))
                activity = next(row for row in rows if row.get('id') == 'working:u')
                self.assertEqual([row['id'] for row in rows if row.get('spinner')], ['working:u'])
                self.assertLess(rows.index(activity), rows.index(queues[0]))
                self.assertLess(rows.index(queues[0]), next(i for i, row in enumerate(rows) if row.get('type') == 'composer'))
                if case['name'] == 'queue-native-and-settled-command':
                    feedback = next(row for row in rows if row.get('id', '').startswith('send:'))
                    self.assertLess(rows.index(feedback), rows.index(activity))
                    self.assertEqual(feedback['style'], 'dim')
                    self.assertNotIn('pin', feedback)
                    self.assertFalse(any('Compacted' in row.get('text', '') for row in walk(queues)))
                    self.assertEqual(queues[0]['text'], 'Queue 1')
                elif case['name'] == 'queue-native-and-local':
                    self.assertEqual(queues[0]['text'], 'Queue 2')
                else:
                    self.assertEqual(queues[0]['text'], 'Queue unknown')

    def check_feedback_paging(self, with_conversation, alias=False):
        self.make_v0(queue=[])
        if not with_conversation:
            self.agents.conversations.pop('r2', None)
        records = [self.command_report('rejected', 'native failure ' + str(index)) for index in range(3)]
        target = 'feedback-alias' if alias else 'agents-r2'
        if alias:
            self.core.apply([{'op': 'set', 'key': 'view/' + target,
                              'value': {'owner': 'agents', 'kind': 'panel'}}], 'private feedback alias')
            self.agents.bind({'view': target, 'resource': 'r2'})
        self.agents.publish_panel(self.resource())
        self.core.calls.clear()
        before = copy.deepcopy(self.agents.send_queue.records)
        canonical = copy.deepcopy(self.core.live['agents-r2'])
        def rows():
            return self.core.live[target]['items']
        def ids():
            return [row['id'] for row in rows() if row.get('id', '').startswith('send:')]
        def action(direction):
            footer = next(row for row in rows() if row.get('id') == 'pager:send-command-feedback')
            result = next(item for item in footer['chips'] if item.get('args', {}).get('direction') == direction)
            self.assertEqual(result['command'], 'agents.table_page')
            self.assertEqual(result['args']['group'], 'send-command-feedback')
            self.assertEqual(result['args']['view'], target)
            return result['args']
        expected = ['send:' + record['delivery'] for record in records]
        self.assertEqual(ids(), expected[2:])
        self.agents.table_page(action('prev'))
        self.assertEqual(ids(), expected[:2])
        self.assertFalse(self.queue_sections(rows()))
        self.agents.table_page(action('next'))
        self.assertEqual(ids(), expected[2:])
        if alias:
            self.assertEqual(self.core.live['agents-r2'], canonical, 'alias paging must not move canonical feedback')
            previous = action('prev')
            state = copy.deepcopy(self.agents.queue_pages[('r2', target)].state)
            self.core.entries['view/' + target]['value']['resource'] = 'other'
            with self.assertRaises(VqroError) as error:
                self.agents.table_page(previous)
            self.assertEqual(error.exception.kind, 'conflict')
            self.assertEqual(self.agents.queue_pages[('r2', target)].state, state)
        self.assertEqual(before, self.agents.send_queue.records)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_feedback_published_paging_actions_with_conversation(self):
        self.check_feedback_paging(True)

    def test_feedback_published_paging_actions_without_conversation(self):
        self.check_feedback_paging(False)

    def test_feedback_published_alias_paging_and_resource_fence_with_conversation(self):
        self.check_feedback_paging(True, alias=True)

    def test_feedback_published_alias_paging_and_resource_fence_without_conversation(self):
        self.check_feedback_paging(False, alias=True)

    def test_local_source_tags_distinguish_held_rows_from_uncertain_reports_without_changing_evidence(self):
        for stage, tag in (('choosing', 'in vqro'), ('recorded', 'vqro report'),
                           ('dispatched', 'vqro report'), ('unknown', 'vqro report'), ('rejected', 'vqro report')):
            with self.subTest(stage=stage):
                self.agents.send_queue.records.clear()
                self.make_v0(queue=[])
                record = self.agents.send_queue.admit(self.resource(), 'source tag fixture', 'auto')
                self.agents.send_queue.update(record, stage)
                rows = self.bottom([{'mode': 'settle', 'preview': 'native tag fixture'}])
                # Compare projections after the fixture's resource rebind: the menu's
                # exact Dismiss selection must retain the same CURRENT revision.
                original = self.agents.send_queue.rows('r2', self.agents.modes(self.resource()))[0]
                row = next(item for item in walk(rows) if item.get('id') == 'send:' + record['delivery'])
                self.assertEqual(row['columns'], original['columns'])
                self.assertIn('source tag fixture', row['text'])
                self.assertEqual(row['badges'], original['badges'])
                self.assertEqual(row['children'], original['children'], 'source copy cannot change delivery/Details evidence')
                self.assertEqual(row['actions'], original['actions'])
                self.assertEqual(row.get('column_sort'), original.get('column_sort'))
                self.assertEqual(record['stage'], stage)

    def test_idle_after_turn_with_unobserved_queue_and_no_local_context_has_no_section(self):
        # The bridge invalidates queue on input. Settlement can report idle while
        # the next queue_update has not arrived; absence is not an empty list.
        self.bottom([])
        rows = self.bottom(None, incomplete=['history', 'items'])
        self.assertIsNone(self.resource()['data']['agent']['queue'])
        native = self.native_group(rows)
        self.assertEqual(native['text'], 'Queue unknown')
        self.assertEqual(native['hint'], 'Queue not reported. See History.')
        self.assertFalse(self.native_items(rows))
        self.assertTrue(any(row.get('type') == 'composer' for row in rows))

    def test_unobserved_queue_with_a_send_report_has_one_plain_hint_and_hidden_details(self):
        self.make_v0(queue=[])
        self.report('admitted')
        rows = self.bottom(None)
        native = self.native_group(rows)
        self.assertEqual(native.get('style'), 'dim')
        self.assertEqual(native['text'], 'Queue unknown')
        self.assertEqual(native['hint'], 'Queue not reported. See History.')
        self.assertNotIn('sent earlier', str(rows))
        self.assertFalse(any(row.get('id') == 'send-reports' for row in rows))
        self.assertFalse(native['children'])
        self.assertEqual(native['actions'][0]['command'], 'agents.send_queue')
        self.assertFalse(self.native_items(rows))

    def test_unobserved_queue_with_a_local_choice_keeps_one_plain_callout(self):
        self.make_v0(queue=[])
        record = self.agents.send_queue.admit(self.resource(), 'still local', 'auto', principal='owner')
        self.agents.send_queue.update(record, 'choosing')
        rows = self.bottom(None)
        native = self.native_group(rows)
        self.assertEqual(native['text'], 'Queue unknown')
        self.assertEqual(native['hint'], 'Queue not reported. See History.')
        self.assertEqual(native.get('type'), 'header')
        self.assertTrue(any(row.get('id') == 'send:' + record['delivery'] for row in walk(rows)))

    def test_composer_keeps_auto_and_the_shared_mode_label_hook_for_relay132(self):
        from unittest.mock import patch
        # Relay132 replaces this existing hook; no competing footer mapper may
        # override its point-aware wording or silently alter native mode values.
        with patch('agents.mode_label', side_effect=lambda mode, descriptor: 'shared:' + mode):
            rows = self.bottom([])
        composer = next(row for row in rows if row.get('type') == 'composer')
        control = composer['controls'][0]
        self.assertEqual(control['value'], 'auto')
        options = {row['value']: row['label'] for row in control['options']}
        self.assertEqual(options, {'auto': 'Auto', 'boundary': 'shared:boundary', 'settle': 'shared:settle'})
        self.assertEqual(control['text'], 'Send option')

    def test_busy_or_unknown_without_local_context_is_quiet_without_claiming_empty_queue(self):
        for state in ('running', 'unknown', 'requires_action'):
            with self.subTest(state=state):
                rows = self.bottom(None, state=state)
                native = self.native_group(rows)
                self.assertEqual(native['text'], 'Queue unknown')
                self.assertEqual(native['hint'], 'Queue not reported. See History.')
                self.assertIsNone(self.resource()['data']['agent']['queue'])
                self.assertNotIn('_unobserved', str(rows))
                self.assertTrue(any(row.get('type') == 'composer' for row in rows))

    def test_busy_unobserved_queue_with_local_context_keeps_its_plain_dim_hint(self):
        for state in ('running', 'unknown'):
            with self.subTest(state=state):
                self.agents.send_queue.records.clear()
                self.make_v0(queue=[], state=state)
                self.report('admitted')
                native = self.native_group(self.bottom(None, state=state))
                self.assertEqual(native['style'], 'dim')
                self.assertEqual(native['text'], 'Queue unknown')
                self.assertEqual(native['hint'], 'Queue not reported. See History.')
                self.assertNotIn('sent earlier', str(native))
                self.assertFalse(native['children'])
                self.assertIsNone(self.resource()['data']['agent']['queue'])

    def test_busy_incomplete_stale_and_over_cap_queue_observations_still_show_unavailable(self):
        cases = ((None, {'incomplete': ['queue']}),
                 ([{'mode': 'settle', 'preview': 'x'}] * 33, {}),
                 (None, {'lifecycle': 'ended'}))
        for queue, facts in cases:
            with self.subTest(facts=facts, count=len(queue) if isinstance(queue, list) else None):
                native = self.native_group(self.bottom(queue, state='running', **facts))
                self.assertEqual(native['text'], 'Queue unknown')
                self.assertEqual(native['hint'], 'Queue not reported. See History.')
                self.assertFalse(self.native_items([native]))
        self.resource()['stale'] = True
        try:
            native = self.native_group(self.bottom(None, state='running'))
            self.assertEqual(native['text'], 'Queue unknown')
        finally:
            self.resource().pop('stale')

    def test_real_native_preview_modes_and_quoted_sender_are_visible(self):
        rows = self.bottom([{'id': None, 'mode': 'boundary', 'preview': 'Message from Pi [r7]\n\nSteer body'},
                            {'id': None, 'mode': 'settle', 'preview': 'Follow-up body'}])
        native = self.native_group(rows)
        self.assertEqual(native['pin'], 'bottom')
        items = self.native_items(rows)
        self.assertEqual(len(items), 2)
        rendered = json.dumps(items, ensure_ascii=False)
        for expected in ('after tool', 'after turn', 'Pi [r7]', 'Steer body', 'Follow-up body'):
            self.assertIn(expected, rendered)
        self.assertIn('unknown sender?', rendered)
        self.assertNotIn('earlier', rendered, 'missing native time is omitted, not invented')
        self.assertNotIn('Queued at', rendered, 'native enqueue time was not reported')
        self.assertTrue(all(a.get('args', {}).get('native_details') is True
                            for item in walk(items) for a in item.get('actions', []) + item.get('menu', [])))

    def test_native_rows_start_collapsed_with_hint_under_header_and_composer_after_queue(self):
        self.make_v0(queue=[])
        self.report()
        rows = self.bottom([{'mode': 'settle', 'preview': f'Preview {i}'} for i in range(5)])
        native = self.native_group(rows)
        self.assertEqual(native['hint'], 'Some may repeat your earlier sends.')
        self.assertEqual(native['actions'][-1]['command'], 'agents.send_queue')
        self.assertFalse(any(row.get('id') == 'send-reports' for row in walk(rows)))
        items = self.native_items(rows)
        self.assertEqual(len(items), 5)
        for index, item in enumerate(items):
            self.assertIs(item['expanded'], False)
            self.assertIn(f'Preview {index}', item['text'])
            self.assertTrue(any(a.get('text') == 'Details' for child in item['children'] for a in child.get('actions', [])))
        composer = next(i for i, row in enumerate(rows) if row.get('type') == 'composer')
        self.assertGreater(composer, rows.index(native))
        # One structural root + five collapsed items; the hint is on the root, not another row.
        # Actual80/40x32 visibility remains a separate gate.
        self.assertEqual(1 + len(native['children']), 6)

    def test_compact_native_fold_keeps_the_report_without_table_or_pager(self):
        self.make_v0(queue=[])
        self.report()
        rows = self.bottom([{'mode': 'settle', 'preview': str(i)} for i in range(6)])
        more = next(row for row in walk(rows) if row.get('id') == 'send-queue-more')
        self.assertEqual(more['text'], '1 more queued')
        self.assertFalse(more['expanded'])
        self.assertFalse(any(row.get('id', '').startswith('pager:send-') for row in walk(rows)))
        self.assertEqual(len(self.native_items(rows)), 6)
        self.assertEqual(self.native_group(rows)['hint'], 'Some may repeat your earlier sends.')

    def test_identical_native_occurrences_and_local_ack_never_merge(self):
        self.make_v0(queue=[])
        record = self.report()
        entry = {'id': record['delivery'], 'delivery': record['delivery'], 'mode': 'settle', 'preview': record['text']}
        rows = self.bottom([copy.deepcopy(entry), copy.deepcopy(entry)])
        self.assertEqual(len(self.native_items(rows)), 2, 'even guessed/shared-looking IDs confer no association here')
        group = self.native_group(rows)
        self.assertEqual(group['text'], 'Queue 2')
        self.assertEqual(group['hint'], 'Some may repeat your earlier sends.')
        self.assertEqual(group['actions'][-1]['command'], 'agents.send_queue')
        self.assertFalse(any(row.get('id') == 'send:' + record['delivery'] for row in walk(rows)))
        local = next(row for row in self.agents.send_queue.rows('r2', self.agents.modes(self.resource()))
                     if row.get('id') == 'send:' + record['delivery'])
        self.assertEqual(local['badges'][0]['text'], 'with Pi', 'queued ACK is a report, not a second waiting item')
        self.assertFalse(local['actions'])
        self.assertTrue(any(a.get('text') == 'Details' for child in local['children'] for a in child.get('actions', [])))
        self.assertEqual(self.agents.send_queue.records[record['delivery']]['stage'], 'queued')

    def test_local_positive_ack_report_is_separate_even_with_empty_or_unknown_native_queue(self):
        self.make_v0(queue=[])
        record = self.report('admitted')
        for queue in ([], None):
            with self.subTest(queue=queue):
                rows = self.bottom(queue)
                self.assertFalse(any(row.get('id') == 'send-reports' for row in walk(rows)))
                self.assertTrue(any(row.get('text') == '1 with Pi' for row in rows))
                self.assertFalse(any(row.get('id') == 'send:' + record['delivery'] for row in walk(rows)))
                history = self.agents.send_queue.rows('r2', self.agents.modes(self.resource()))
                self.assertTrue(any(row.get('id') == 'send:' + record['delivery'] for row in history))
                self.assertFalse(any(row.get('id') == 'send-queue' for row in rows))

    def test_aggregate_link_opens_retained_history_without_native_input_or_evidence_change(self):
        self.make_v0(queue=[])
        record = self.report()
        rows = self.bottom([{'mode': 'settle', 'preview': record['text']}])
        summary = next(a for a in self.native_group(rows)['actions'] if a.get('text') == 'History')
        before = copy.deepcopy(self.agents.send_queue.records)
        self.core.calls.clear()
        result = self.core.handlers[summary['command']](summary['args'])
        history = self.core.live[result['client']['popup']['view']]['items']
        self.assertTrue(any(row.get('id') == 'send:' + record['delivery'] for row in walk(history)))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.assertEqual(before, self.agents.send_queue.records)

    def test_same_sender_count_order_and_truncated_prefix_do_not_associate(self):
        self.make_v0(queue=[])
        record = self.report(text='a' * 256 + ' local suffix')
        rows = self.bottom([{'mode': 'settle', 'preview': 'a' * 256},
                            {'mode': 'settle', 'preview': 'a' * 256}])
        self.assertEqual(len(self.native_items(rows)), 2)
        self.assertFalse(any(row.get('id') == 'send:' + record['delivery'] for row in walk(rows)))
        self.assertEqual(self.native_group(rows)['hint'], 'Some may repeat your earlier sends.')

    def test_unknown_native_mode_and_controls_are_literal_bounded_observations(self):
        rows = self.bottom([{'mode': 'future-mode', 'preview': 'Message from sender\x1b[31m\n\nbody\x07' + 'z' * 4096},
                            {'preview': ''}])
        items = self.native_items(rows)
        self.assertEqual(len(items), 2)
        rendered = json.dumps(items, ensure_ascii=False)
        self.assertEqual(items[0]['badges'][0]['text'], 'queued')
        details = items[0]['menu'][0]
        popup = self.core.handlers[details['command']](details['args'])
        self.assertIn('future-mode', str(self.core.live[popup['client']['popup']['view']]))
        self.assertNotIn('\x1b', str(items))
        self.assertNotIn('\x07', str(items))
        self.assertLess(len(rendered.encode()), 8192)
        self.assertIn('(empty)', rendered)
        self.assertFalse(any(item.get('command') for item in walk(items)))
        self.assertTrue(all(a.get('args', {}).get('native_details') is True
                            for item in walk(items) for a in item.get('actions', [])))

    def test_idle_unknown_is_hidden_without_conflating_stale_and_oversize(self):
        self.assertFalse(any(row.get('id') == 'send-native-queue' for row in self.bottom([])))
        self.assertEqual(self.native_group(self.bottom(None))['text'], 'Queue unknown')
        self.assertIsNone(self.resource()['data']['agent']['queue'], 'unknown does not mean observed empty')
        self.resource()['stale'] = True
        stale = self.native_group(self.bottom([{'mode': 'settle', 'preview': 'OLD PREVIEW'}]))
        self.assertNotIn('OLD PREVIEW', str(stale))
        self.resource().pop('stale')
        oversized = self.native_group(self.bottom([{'mode': 'settle', 'preview': 'x'}] * 33))
        self.assertEqual(oversized['text'], 'Queue unknown')
        self.assertFalse(self.native_items([oversized]))

    def test_explicitly_incomplete_empty_observation_is_not_empty(self):
        rows = self.bottom([], incomplete=['queue'])
        group = self.native_group(rows)
        self.assertEqual(group['text'], 'Queue unknown')
        self.assertFalse(self.native_items(rows))
        self.assertFalse(any(a.get('command') == 'agents.clear_queue' for a in group.get('menu', [])))

    def test_explicitly_incomplete_subset_is_not_a_complete_observation(self):
        rows = self.bottom([{'mode': 'settle', 'preview': 'retained subset'}], incomplete=['queue'])
        group = self.native_group(rows)
        self.assertEqual(group['text'], 'Queue unknown')
        self.assertNotIn('retained subset', str(group))
        self.assertNotIn('reports 1', group['text'])
        self.assertFalse(self.native_items(rows))
        self.assertFalse(any(a.get('command') == 'agents.clear_queue' for a in group.get('menu', [])))

    def test_unavailable_queue_history_hint_is_indented_honest_and_clickable(self):
        self.make_v0(queue=None)
        self.report()
        rows = self.bottom(None, incomplete=['queue'])
        group = self.native_group(rows)
        self.assertEqual(group['text'], 'Queue unknown')
        self.assertEqual(group['hint'], 'Queue not reported. See History.')
        self.assertFalse(group['expanded'], 'unknown status never auto-opens details')
        self.assertFalse(any(row.get('id') == 'send-reports' for row in walk(rows)), 'older counts are History-only')
        history = next(a for a in group['actions'] if a.get('text') == 'History')
        self.assertEqual(history['command'], 'agents.send_queue')
        self.assertEqual(history['args'], {'resource': 'r2', 'all': True})
        result = self.core.handlers[history['command']](history['args'])
        self.assertTrue(any(row.get('id', '').startswith('send:')
                            for row in walk(self.core.live[result['client']['popup']['view']]['items'])))
        self.assertFalse(self.native_items(rows))

    def test_other_incomplete_fields_do_not_erase_a_known_queue_observation(self):
        rows = self.bottom([{'mode': 'settle', 'preview': 'known queue'}], incomplete=['commands'])
        self.assertEqual(len(self.native_items(rows)), 1)
        self.assertIn('known queue', str(rows))

    def test_explicit_queue_incompleteness_survives_missing_list_capability(self):
        self.make_v0(queue=None, incomplete=['queue'])
        self.resource()['data']['agent']['caps'].pop('agent.queue')
        rows = self.agents.bottom_rows(self.resource())
        self.assertEqual(self.native_group(rows)['text'], 'Queue unknown')
        self.assertFalse(self.native_items(rows))

    def test_locally_unsubmitted_choices_and_commands_are_not_accepted_reports(self):
        self.make_v0(queue=[])
        choosing = self.agents.send_queue.admit(self.resource(), 'choose', 'auto', principal='owner')
        self.agents.send_queue.update(choosing, 'choosing')
        command = self.agents.send_queue.admit(self.resource(), '/compact', 'start', principal='owner')
        command['command'] = 'compact'
        self.agents.send_queue.update(command, 'dispatched')
        rows = self.bottom([{'mode': 'settle', 'preview': 'independent'}])
        self.assertFalse(any(row.get('id') == 'send-reports' for row in rows))
        self.assertTrue(any(row.get('id') == 'send:' + choosing['delivery'] for row in walk(rows)))
        self.assertFalse(any(row.get('id') == 'send:' + command['delivery'] for row in walk(rows)),
                         '/compact is activity, not a second queue item')

    def test_lost_placement_with_ack_keeps_no_retry_and_no_clear_authority(self):
        self.make_v0(queue=[])
        record = self.report('admitted')
        self.agents.send_queue.update(record, 'unknown')
        rows = self.bottom([{'mode': 'settle', 'preview': record['text']}])
        self.assertEqual(self.native_group(rows)['hint'], 'Some may repeat your earlier sends.')
        self.assertFalse(any(row.get('id') == 'send:' + record['delivery'] for row in walk(rows)))
        local = next(row for row in self.agents.send_queue.rows('r2', self.agents.modes(self.resource()))
                     if row.get('id') == 'send:' + record['delivery'])
        self.assertFalse(local['actions'])
        self.assertFalse(self.agents.send_queue.retryable(record))
        self.assertFalse(self.agents.send_queue.dismissible(record))
        self.assertEqual(record['native_outcome'], 'accepted')
        self.assertEqual(record['stage'], 'unknown')

    def test_native_clear_is_only_whole_queue_menu_not_a_native_item_action(self):
        rows = self.bottom([{'mode': 'settle', 'preview': 'x'}])
        group = self.native_group(rows)
        self.assertEqual(group['menu'][0]['command'], 'agents.clear_queue')
        self.assertIn('queue', group['menu'][0]['label'].lower())
        self.resource()['data']['agent']['caps']['agent.queue']['actions'] = ['list']
        rows = self.agents.bottom_rows(self.resource())
        self.assertFalse(any(a.get('command') == 'agents.clear_queue'
                             for a in self.native_group(rows).get('menu', [])))

    def test_small_native_pages_preserve_all_occurrences_and_do_not_invent_native_ids(self):
        rows = self.bottom([{'id': None, 'mode': 'settle', 'preview': 'body ' + str(i)} for i in range(12)])
        group = self.native_group(rows)
        self.assertEqual(len([row for row in group['children'] if row.get('id', '').startswith('native-item:')]), 5)
        self.assertEqual(len(self.native_items(rows)), 12)
        self.assertIn('7 more queued', str(rows))
        self.assertTrue(all('body ' + str(i) in str(self.resource()['data']['agent']['queue']) for i in range(12)))

    def test_native_fold_preserves_every_occurrence_once_and_is_not_a_send(self):
        rows = self.bottom([{'mode': 'settle', 'preview': 'body ' + str(i)} for i in range(8)])
        seen = [row['id'] for row in self.native_items(rows)]
        self.assertEqual(len(seen), 8)
        self.assertEqual(len(set(seen)), 8)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_diagnostic_and_ownership_explanations_are_collapsed_not_visible_paragraphs(self):
        self.make_v0(queue=[])
        self.report()
        rows = self.bottom([{'mode': 'settle', 'preview': 'Message from Pi [r7]\\n\\nbody'}])
        def visible(items):
            for row in items:
                yield row.get('text', '')
                yield row.get('description', '')
                if row.get('expanded', True):
                    yield from visible(row.get('children', []))
        text = ' '.join(visible(rows)).lower()
        for diagnostic in ('association not proved', 'not authority', 'independent send evidence', 'replay policy'):
            self.assertNotIn(diagnostic, text)
        for item in self.native_items(rows):
            self.assertFalse(item.get('expanded'))
            self.assertTrue(any(a.get('text') == 'Details' for row in item['children'] for a in row.get('actions', [])))

    def test_registration_help_uses_conditional_pi_settle_not_an_unqualified_start_example(self):
        help_text = self.core.titles['agents.send']
        self.assertIn('only if settle is declared', help_text)
        self.assertIn('queues in Pi itself', help_text)
        self.assertIn('start requires evidenced readiness and does not wait', help_text)
        self.assertNotIn('"mode":"start"', help_text)
        self.assertIn('without sending again', help_text)
        self.assertIn('Scripts require explicit mode', help_text)
        self.assertIn('auto may refuse and never opens a script chooser', help_text)
        self.assertIn('Interactively, omit mode', help_text)
        metadata = self.core.command_metadata['agents.send']
        self.assertEqual(metadata['examples'][0]['args']['mode'], 'auto')
        self.assertIn('Recommended agent send', metadata['examples'][0]['description'])
        self.assertEqual(metadata['examples'][1]['args']['mode'], 'settle')
        self.assertIn('only if declared', metadata['examples'][1]['description'])
        self.assertIn('explicit mode in scripts', metadata['careful'])
        self.assertEqual(metadata['execution'], {'script': True})
        self.assertEqual(set(metadata['args_schema']['properties']), {'resource', 'mode', 'text', 'delivery'})

    def test_known_prewrite_refusal_is_distinct_from_unconfirmed_delivery(self):
        self.make_v0(queue=[])
        for error, expected in ((VqroError('not sent: endpoint is not evidenced idle', 'busy',
                                         data={'outcome': 'rejected', 'sent': False}), 'rejected'),
                                (VqroError('delivery not confirmed', 'timeout'), 'unknown')):
            with self.subTest(expected=expected):
                record = self.agents.send_queue.admit(self.resource(), 'separate attempt ' + expected, 'start', principal='owner')
                self.agents.send_failure(record, error)
                self.assertEqual(record['stage'], expected)
                status = self.agents.send_queue.status(record)
                self.assertEqual(status['outcome'], 'rejected' if expected == 'rejected' else 'indeterminate')
                self.assertEqual(record['error'].startswith('not sent'), expected == 'rejected')
