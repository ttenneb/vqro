"""Queue-first composer regressions: fake public core and explicit event barriers only."""
import copy
import threading
import unittest
from unittest import mock

import test_agent_pane as pane
from vqro_ext import VqroError


class SendQueueTests(unittest.TestCase):
    def setUp(self):
        pane.AgentPane.setUp(self)
        self.resource = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        self.resource['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live', 'epoch': 'e1',
            'caps': {'rev': 7, 'agent.send': {'modes': {'start': {}, 'boundary': {'point': 'tool_boundary'}}},
                     'agent.command': {}}, 'commands': []}
        self.feed(pane.snapshot({}))

    feed = pane.AgentPane.feed

    def args(self, text='private queue fixture', **extra):
        row = next(r for r in self.agents.bottom_rows(self.resource) if r.get('type') == 'composer')
        return dict(row['args'], text=text, mode='auto', **extra)

    def queue(self):
        return [row for group in self.core.live['agents-r2']['items'] if group.get('id') == 'send-queue'
                for row in group['children'] if row.get('id', '').startswith('send:')]

    def test_queue_state_column_leaves_the_message_room_at_forty_columns(self):
        # relay-105 follow-up (c): a fixed 16-cell State column starved the message preview at 40
        # columns. State sizes to its (short, plain) captions and never exceeds the longest one
        # a pinned row can show; the message keeps its min_width.
        import agent_send_queue as queue
        rows = [{'columns': [caption, 'preview', '—']} for caption in ('Queued', 'Waiting')]
        columns = queue.queue_columns(rows)
        self.assertEqual(columns[0]['width'], len('Waiting'), 'State fits the widest shown caption, no wider')
        self.assertEqual(queue.queue_columns([{'columns': ['Not confirmed', 'p', '—']}])[0]['width'],
                         len('Not confirmed'), 'a plain state word is never truncated')
        self.assertEqual(queue.queue_columns([])[0]['width'], len('State'))
        self.assertEqual(columns[1]['width'], 'fill')
        self.assertGreaterEqual(columns[1]['min_width'], 8)
        self.assertEqual(queue.QUEUE_COLUMNS[0]['width'], 16, 'the module default is not mutated')

    def test_relay100_unmatched_acceptance_uses_plain_words_without_claiming_delivery(self):
        record = self.agents.send_queue.admit(self.resource, 'private queue fixture', 'start', principal='owner')
        self.agents.send_queue.update(record, 'admitted')
        self.agents.publish_panel(self.resource)
        shown = str(self.queue()[0])
        self.assertIn('not yet seen in conversation', shown)
        self.assertNotIn('placement unconfirmed', shown)
        self.assertNotIn('Delivered', shown)

    def test_relay100_lost_control_inventory_does_not_hide_an_exact_current_message(self):
        record = self.agents.send_queue.admit(self.resource, 'private queue fixture', 'start', principal='owner')
        delivery = record['delivery']
        self.agents.send_queue.update(record, 'admitted')
        values = {('message', 'native-user'): {'position': 1, 'role': 'user', 'final': True,
                  'delivery': delivery, 'content': pane.text('private queue fixture')}}
        values.update({('task', 'task-' + str(i)): {'title': 'private control', 'status': 'completed'} for i in range(40)})
        self.feed(pane.snapshot(values))
        conversation = self.agents.conversations['r2']
        self.assertFalse(self.agents.view_ready(conversation, self.resource), 'native controls remain fenced')
        self.assertTrue(conversation.reconstruction_ready, 'clean matching snapshot was reconstructed')
        self.assertEqual(record['stage'], 'inserted', 'exact current message proves placement without complete control inventory')
        self.assertTrue(record['echoed'])
        self.assertEqual(self.queue(), [])

    def test_relay100_partial_inventory_still_requires_a_matching_clean_stream(self):
        for mismatch in ('epoch', 'ended', 'pending', 'invalid'):
            with self.subTest(mismatch=mismatch):
                self.setUp()
                record = self.agents.send_queue.admit(self.resource, 'private queue fixture', 'start', principal='owner')
                self.agents.send_queue.update(record, 'admitted')
                values = {('message', 'native-user'): {'position': 1, 'role': 'user', 'final': True,
                          'delivery': record['delivery'], 'content': pane.text('private queue fixture')}}
                values.update({('task', 'task-' + str(i)): {'title': 'private control', 'status': 'completed'} for i in range(40)})
                if mismatch == 'epoch':
                    self.resource['data']['agent']['epoch'] = 'other'
                self.feed(pane.snapshot(values))
                if mismatch == 'ended':
                    self.agents.conversations['r2'].ended('closed', {})
                elif mismatch == 'pending':
                    self.feed(pane.line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'tail'}))
                elif mismatch == 'invalid':
                    self.feed(pane.line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'tail'}) + b'bad json\n')
                # The admission was matched before the end/pending event; a fresh unresolved row must not reuse it.
                record.pop('echoed', None)
                record['stage'] = 'admitted'
                self.agents.bottom_rows(self.resource)
                self.assertEqual(record['stage'], 'admitted')
                self.assertFalse(record.get('echoed', False))

    def test_entry_published_before_blocked_native_ack_and_identity_reused(self):
        entered, release = threading.Event(), threading.Event()
        original = self.core.call
        deliveries, result = [], []
        def call(method, args):
            if method == 'resource.invoke':
                rows = self.queue()
                self.assertEqual(len(rows), 1)
                self.assertIn('Queued', rows[0]['text'])
                self.assertEqual(rows[0]['id'], 'send:' + args['args']['delivery'])
                deliveries.append(args['args']['delivery'])
                entered.set()
                self.assertTrue(release.wait(2))
                return {'outcome': 'dispatched', 'data': {'receipt': {'stage': 'recorded'}}}
            return original(method, args)
        with mock.patch.object(self.core, 'call', side_effect=call):
            thread = threading.Thread(target=lambda: result.append(self.agents.compose(self.args())))
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(len(self.queue()), 1)
            finally:
                release.set()
                thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result[0]['delivery'], deliveries[0])
        self.assertEqual(len(deliveries), 1)

    def test_unknown_then_late_inserted_changes_same_visible_row_no_sticky_toast(self):
        original = self.core.call
        def uncertain(method, args):
            if method == 'resource.invoke':
                raise VqroError('fixture lost reply', 'timeout')
            return original(method, args)
        with mock.patch.object(self.core, 'call', side_effect=uncertain):
            reply = self.agents.compose(self.args())
        delivery = reply['delivery']
        before = self.queue()[0]
        self.assertIn('Not confirmed', before['text'])
        self.assertNotIn('notice', reply)
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': delivery, 'rev': 1,
                             'value': {'delivery': delivery, 'stage': 'inserted'}}))
        after = self.queue()[0]
        self.assertEqual(after['id'], before['id'])
        self.assertIn('Delivered', after['text'])
        self.assertNotIn('unknown', after['text'])
        self.assertFalse(any('fixture lost reply' in text for text, _ in self.core.notices))

    def test_rejected_retry_is_new_delivery_edit_does_not_send(self):
        original = self.core.call
        with mock.patch.object(self.core, 'call', side_effect=lambda m, a: {'outcome': 'rejected',
                'error': {'kind': 'busy', 'message': 'fixture busy'}} if m == 'resource.invoke' else original(m, a)):
            first = self.agents.compose(self.args())
        row = self.queue()[0]
        self.assertIn('Failed', row['text'])
        self.assertEqual([a['text'] for a in row['actions']], ['Send again…', 'Edit'])
        before = len([1 for m, _ in self.core.calls if m == 'resource.invoke'])
        edited = self.core.handlers['agents.send_edit']({'resource': 'r2', 'delivery': first['delivery']})
        self.assertEqual(edited['client']['composer']['text'], 'private queue fixture')
        composer = next(row for row in self.agents.bottom_rows(self.resource) if row.get('type') == 'composer')
        self.assertEqual(edited['client']['composer']['row'], composer['id'])
        self.assertEqual(len([1 for m, _ in self.core.calls if m == 'resource.invoke']), before)
        confirmation = self.core.handlers['agents.send_retry']({'resource': 'r2', 'delivery': first['delivery']})
        self.assertIn('popup', confirmation['client'])
        self.assertEqual(len([1 for m, _ in self.core.calls if m == 'resource.invoke']), before)
        second = self.core.handlers['agents.send_retry']({'resource': 'r2', 'delivery': first['delivery'], 'value': True})
        self.assertNotEqual(first['delivery'], second['delivery'])

    def test_edit_cannot_target_a_retired_stream_composer(self):
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.compose(self.args())
        self.feed(pane.snapshot({}).replace(b'"epoch": "e1"', b'"epoch": "e2"'))
        with self.assertRaises(VqroError):
            self.agents.send_edit({'resource': 'r2', 'delivery': reply['delivery']})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_busy_choice_keeps_one_queue_entry_and_never_sends_before_choice(self):
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.compose(self.args())
        delivery = reply['delivery']
        row = self.queue()[0]
        self.assertIn('Waiting', row['text'])
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))
        choice = next(action for action in row['menu'] if action.get('args', {}).get('mode') == 'boundary')['args']
        self.core.handlers['agents.send_choose'](choice)
        self.assertEqual(len(self.queue()), 1)
        native = [a for m, a in self.core.calls if m == 'resource.invoke']
        self.assertEqual(native[0]['args']['delivery'], delivery)
        with self.assertRaises(VqroError):
            self.core.handlers['agents.send_choose']({'resource': 'r2', 'delivery': delivery, 'mode': 'boundary'})

    def test_restart_discards_live_ledger_and_discloses_the_gap_without_replay(self):
        reply = self.agents.compose(self.args())
        saved = copy.deepcopy(self.core.live)
        from agents import Agents
        self.core.calls.clear()
        recovered = Agents(self.core)
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))
        self.assertEqual(self.queue(), [])
        self.assertIn(reply['delivery'], str(saved))
        self.assertFalse(any(row.get('text') == 'earlier sends before the restart are not shown'
                             for row in self.core.live['agents-r2']['items']))
        self.resource['data']['agent']['epoch'] = 'e2'
        recovered.publish_panel(self.resource)
        self.assertEqual(self.queue(), [])

    def test_correlated_native_item_is_insertion_evidence_but_similar_text_is_not(self):
        reply = self.agents.compose(self.args())
        delivery = reply['delivery']
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'message', 'id': 'native', 'rev': 1,
            'value': {'position': 1, 'role': 'user', 'final': True,
                      'content': [{'type': 'text', 'text': 'private queue fixture'}]}}))
        self.assertNotIn('Delivered', self.queue()[0]['text'])
        self.feed(pane.line({'op': 'put', 'seq': 2, 'kind': 'message', 'id': 'native', 'rev': 2,
            'value': {'position': 1, 'role': 'user', 'final': True, 'delivery': delivery,
                      'content': [{'type': 'text', 'text': 'private queue fixture'}]}}))
        self.assertEqual(self.queue(), [], 'the exactly matched native message replaces its queue entry')

    def test_matched_send_stays_out_of_queue_after_native_history_is_dropped(self):
        self.core.apply([{'op': 'set', 'key': 'view/queue-alias',
                          'value': {'owner': 'agents', 'kind': 'panel'}}], 'queue alias fixture')
        self.agents.bind({'view': 'queue-alias', 'resource': 'r2'})
        reply = self.agents.compose(self.args())
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'message', 'id': 'native', 'rev': 1,
            'value': {'position': 1, 'role': 'user', 'final': True, 'delivery': reply['delivery'],
                      'content': [{'type': 'text', 'text': 'private queue fixture'}]}}))
        self.assertEqual(self.queue(), [])
        self.assertFalse(any(row.get('id') == 'send:' + reply['delivery']
                             for row in self.agents.queue_panel(self.resource)['items']))
        self.feed(pane.line({'op': 'remove', 'seq': 2, 'kind': 'message', 'id': 'native', 'rev': 2}))
        self.assertEqual(self.queue(), [], 'dropping old transcript history must not resurrect Delivered')
        self.assertFalse(any(row.get('id', '').startswith('send:')
                             for row in self.core.live['queue-alias']['items']))

    def test_only_final_user_message_with_exact_delivery_and_current_target_removes_entry(self):
        reply = self.agents.compose(self.args())
        record = self.agents.send_queue.records[reply['delivery']]
        self.agents.send_queue.update(record, 'unknown')
        for role, final, delivery in (('assistant', True, reply['delivery']),
                                      ('user', False, reply['delivery']), ('user', True, 'd:other')):
            with self.subTest(role=role, final=final, delivery=delivery):
                value = {'position': 1, 'role': role, 'final': final, 'delivery': delivery,
                         'content': [{'type': 'text', 'text': 'private queue fixture'}]}
                self.agents.send_queue.reconcile(self.resource, {('message', 'native'): (1, value)}, True)
                self.assertFalse(record.get('echoed'))
                self.assertEqual(record['stage'], 'unknown')
        value.update(role='user', final=True, delivery=reply['delivery'])
        entities = {('message', 'native'): (1, value)}
        self.agents.send_queue.reconcile(self.resource, entities, False)
        self.assertFalse(record.get('echoed'))
        other = copy.deepcopy(self.resource)
        other['data']['agent']['epoch'] = 'e2'
        self.agents.send_queue.reconcile(other, entities, True)
        self.assertFalse(record.get('echoed'))
        self.agents.send_queue.reconcile(self.resource, entities, True)
        self.assertTrue(record.get('echoed'))
        self.assertEqual(self.agents.send_queue.rows('r2', {}), [])

    def test_delivery_without_transcript_match_is_retained_with_disclosed_bound(self):
        reply = self.agents.compose(self.args())
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': reply['delivery'], 'rev': 1,
            'value': {'delivery': reply['delivery'], 'stage': 'inserted'}}))
        self.assertIn('Delivered', self.queue()[0]['text'])
        details = self.agents.gear_panel(self.resource)
        self.assertIn('until matched', str(details))
        self.assertIn('32', str(details))
        self.assertIn('256 KiB', str(details))

    def test_unknown_or_failed_entry_keeps_controls_until_exact_late_message_replaces_it(self):
        # Retry is offered only while native admission is NOT known (relay-97): a rejected send, or an unknown one
        # whose native outcome is itself indeterminate. Once admission is known, only Edit remains.
        # Send again… is declared FIRST on those rows: narrow clients inline only the first action (relay-105 c).
        for stage, native, expected in (('unknown', 'indeterminate', ['Send again…', 'Edit']), ('rejected', 'rejected', ['Send again…', 'Edit']),
                                        ('unknown', 'accepted', ['Edit'])):
            with self.subTest(stage=stage, native=native):
                self.setUp()
                reply = self.agents.compose(self.args())
                record = self.agents.send_queue.records[reply['delivery']]
                self.agents.send_queue.update(record, stage)
                record['native_outcome'] = native
                self.agents.publish_panel(self.resource)
                self.assertEqual([a['text'] for a in self.queue()[0]['actions']], expected)
                calls = len([1 for method, _ in self.core.calls if method == 'resource.invoke'])
                self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'message', 'id': 'native', 'rev': 1,
                    'value': {'position': 1, 'role': 'user', 'final': True, 'delivery': reply['delivery'],
                              'origin': {'principal': 'owner'},
                              'content': [{'type': 'text', 'text': 'private queue fixture'}]}}))
                self.assertEqual(self.queue(), [])
                self.assertIn('You', str(self.core.live['agents-r2']['items']))
                self.assertEqual(len([1 for method, _ in self.core.calls if method == 'resource.invoke']), calls)

    def test_completed_receipt_is_stronger_delivery_evidence(self):
        reply = self.agents.compose(self.args())
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': reply['delivery'], 'rev': 1,
            'value': {'delivery': reply['delivery'], 'stage': 'completed'}}))
        self.assertIn('Delivered', self.queue()[0]['text'])

    def test_unknown_retry_requires_explicit_duplicate_warning_confirmation(self):
        original = self.core.call
        with mock.patch.object(self.core, 'call', side_effect=lambda m, a: {'outcome': 'dispatched',
                'data': {'receipt': {'stage': 'unknown'}}} if m == 'resource.invoke' else original(m, a)):
            first = self.agents.compose(self.args())
        before = len([1 for m, _ in self.core.calls if m == 'resource.invoke'])
        reply = self.agents.send_retry({'resource': 'r2', 'delivery': first['delivery']})
        self.assertIn('twice', str(self.core.live[reply['client']['popup']['view']]))
        self.assertEqual(before, len([1 for m, _ in self.core.calls if m == 'resource.invoke']))
        second = self.agents.send_retry({'resource': 'r2', 'delivery': first['delivery'], 'confirm': True})
        self.assertNotEqual(first['delivery'], second['delivery'])

    def test_capacity_never_evicts_unresolved_messages_and_session_change_never_sends(self):
        from agent_send_queue import SendQueue, MAX_ENTRIES
        queue = SendQueue({}, {})
        for index in range(MAX_ENTRIES):
            queue.admit(self.resource, str(index), 'start')
        with self.assertRaises(VqroError):
            queue.admit(self.resource, 'overflow', 'start')
        self.assertEqual(len(queue.records), MAX_ENTRIES)
        record = next(iter(queue.records.values()))
        queue.update(record, 'unknown')
        queue.update(record, 'recorded')
        self.assertEqual(record['stage'], 'unknown')
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.compose(self.args())
        self.resource['data']['agent']['epoch'] = 'e2'
        with self.assertRaises(VqroError):
            self.agents.send_choose({'resource': 'r2', 'delivery': reply['delivery'], 'mode': 'boundary'})
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_composer_explicitly_opts_into_clear_on_submit(self):
        row = next(r for r in self.agents.bottom_rows(self.resource) if r.get('type') == 'composer')
        self.assertTrue(row['clear_on_submit'])


if __name__ == '__main__':
    unittest.main()
