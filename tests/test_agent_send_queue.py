"""Queue-first composer regressions: fake public core and explicit event barriers only."""
import copy
import threading
import types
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
        # Inspect visible waiting rows AND unpinned command feedback. Positive
        # handoffs remain independently inspectable in history, not Queue counts.
        pinned = [row for group in self.core.live['agents-r2']['items'] if group.get('id') == 'send-queue'
                  for row in group['children'] if row.get('id', '').startswith('send:')]
        pinned += [row for row in self.core.live['agents-r2']['items'] if row.get('id', '').startswith('send:')]
        handed_off = {'send:' + r.get('row_id', r['delivery']) for r in self.agents.send_queue.records.values()
                      if not r.get('command') and (r.get('native_outcome') in ('accepted', 'observed')
                          or r['stage'] in ('admitted', 'accepted', 'queued', 'inserted', 'read', 'completed'))}
        history = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))
        return pinned + [row for row in history if row.get('id') in handed_off]

    def details(self, row):
        action = next(a for a in row.get('menu', []) if a.get('label') == 'Details')
        result = self.core.handlers[action['command']](action['args'])
        return self.core.live[result['client']['popup']['view']]

    def test_relay126_immediately_observed_command_is_done_without_waiting_for_an_operation(self):
        self.resource['data']['agent']['commands'] = [{'name': 'get_state'}]
        original = self.core.call
        def observed(method, args):
            if method == 'resource.invoke':
                self.assertEqual(args['op'], 'agent.command')
                return {'outcome': 'observed', 'data': {'idle': True}}
            return original(method, args)
        with mock.patch.object(self.core, 'call', side_effect=observed):
            reply = self.agents.compose(self.args('/get_state'))
        record = self.agents.send_queue.records[reply['delivery']]
        self.assertEqual(record['stage'], 'handled')
        self.assertEqual(record['command'], 'get_state')
        self.assertEqual(len(self.queue()), 1)
        self.assertIn('Done', self.queue()[0]['text'])
        self.assertFalse(any(row.get('type') == 'notice' for row in self.queue()))

    def command_record(self, operation='command-compact'):
        record = self.agents.send_queue.admit(self.resource, '/compact', 'start', principal='owner')
        self.agents.send_queue.set_operation(record, operation)
        self.agents.send_queue.update(record, 'dispatched')
        return record

    def command_control(self, **fields):
        return {'command': 'compact', 'source_epoch': 'e1', **fields}

    def test_unknown_compact_guidance_and_notice_precede_collapsed_technical_details(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            outcome='unknown', error={'message': 'exact compact diagnostic'})}))
        before = copy.deepcopy(record)
        self.assertEqual(self.queue(), [], 'unknown /compact is History-only, never an automatic No answer row')
        row = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))[0]
        self.assertTrue(row['columns'][1].endswith("/compact: no progress — don't resend"))
        self.assertEqual(row['columns'][1].count('/compact:'), 1, 'do not duplicate the command prefix')
        self.assertFalse(row['expanded'])
        self.assertEqual(row['children'][0], {'type': 'text', 'wrap': True,
            'text': 'Check the conversation first; do not send it again.'})
        self.assertEqual(row['children'][1], {'type': 'text', 'style': 'dim', 'wrap': True,
            'text': "Agents started on an older vqro version can't report it; restarting the agent enables it."})
        details = row['children'][2]
        self.assertEqual(details['text'], 'Details')
        self.assertFalse(details['expanded'])
        self.assertIn('exact compact diagnostic', str(details))
        self.assertIn('do not resend', str(details), 'unknown outcome safety remains in the technical disclosure')
        self.assertEqual(record, before)

    def test_relay126_observed_compaction_progress_replaces_sending(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(phase='running')}))
        self.assertEqual(record['stage'], 'running')
        self.assertEqual(self.queue(), [], '/compact is native activity, not a queued message')
        self.assertNotIn('Compacting', self.agents.frame(self.resource)['title_right'],
                         'a retained command phase alone is not current typed native compaction evidence')

    def test_relay126_success_is_one_retained_settled_line_not_missing_or_sending(self):
        record = self.command_record()
        control = self.command_control(native_success=True, native={'result': {
            'summary': 'Local summary', 'firstKeptEntryId': 'entry', 'tokensBefore': 1024}})
        self.feed(pane.snapshot({('_control', 'command-compact'): control}))
        self.assertEqual(record['stage'], 'handled')
        self.assertEqual(len(self.queue()), 1, 'one command result remains visible without requiring another popup')
        self.assertIn('Compacted', self.queue()[0]['text'])
        self.assertFalse(self.queue()[0]['children'])
        self.assertEqual(self.queue()[0]['actions'][0]['text'], 'Details')
        self.assertFalse(self.queue()[0]['expanded'])
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(phase='running')}))
        self.assertEqual(record['stage'], 'handled', 'late progress cannot reopen a settled result')
        self.assertEqual(len(self.queue()), 1)

    def test_relay126_native_failure_has_reason_and_next_step_without_duplicate_notice(self):
        record = self.command_record()
        reason = 'private summarizer failure: ' + 'native context ' * 12
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            native_success=False, error={'message': reason})}))
        self.assertEqual(record['stage'], 'rejected')
        self.assertIn('private summarizer failure', record.get('error', ''))
        self.assertEqual(len(self.queue()), 1)
        self.assertNotIn('private summarizer failure', self.queue()[0]['text'])
        self.assertIn('See Details.', self.queue()[0]['text'])
        self.assertIn('private summarizer failure', str(self.queue()[0]['children']))
        self.assertEqual(self.agents.send_queue.status_rows('r2'), [], 'the result row is the only settled notice')
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(phase='running')}))
        self.assertEqual(record['stage'], 'rejected', 'late progress cannot erase a native command failure')

    def test_startup_command_control_refusal_keeps_one_plain_not_sent_row(self):
        record = self.command_record()
        message = 'Not sent: Pi was still starting. Send again.'
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            outcome='rejected', error={'kind': 'starting', 'message': message})}))
        self.assertEqual(record['stage'], 'rejected')
        self.assertEqual(record['error_kind'], 'starting')
        self.assertEqual(len(self.queue()), 1)
        self.assertIn('Not sent', self.queue()[0]['text'])
        self.assertIn(message, str(self.queue()[0]))
        self.assertEqual(self.agents.send_queue.status_rows('r2'), [])
        revision = record['revision']
        self.agents.send_queue.update(record, 'rejected', message)
        self.assertGreater(record['revision'], revision, 'changing only the refusal kind invalidates old row actions')
        self.assertNotIn('error_kind', record)

    def test_relay126_exact_final_result_settles_even_when_other_control_inventory_is_partial(self):
        record = self.command_record()
        values = {('task', 'task-' + str(i)): {'title': 'Native task', 'status': 'completed'} for i in range(40)}
        values[('_control', 'command-compact')] = self.command_control(native_success=True)
        self.feed(pane.snapshot(values))
        conversation = self.agents.conversations['r2']
        self.assertFalse(self.agents.view_ready(conversation, self.resource))
        self.assertIn(('_control', 'command-compact'), conversation.view.entities, 'the result itself is retained')
        self.assertEqual(record['stage'], 'handled', 'a matching retained result must not remain Sending behind unrelated inventory limits')
        self.assertEqual(len(self.queue()), 1)

    def test_relay126_broken_stream_does_not_refresh_stale_progress_but_can_keep_exact_result(self):
        record = self.command_record()
        self.agents.send_queue.reconcile(self.resource, {('_control', 'command-compact'):
            (1, self.command_control(phase='running'))}, False)
        self.assertEqual(record['stage'], 'dispatched')
        self.agents.send_queue.reconcile(self.resource, {('_control', 'command-compact'):
            (2, self.command_control(native_success=True))}, False)
        self.assertEqual(record['stage'], 'handled', 'a witnessed exact result remains historical fact, not control authority')

    def test_relay126_unconfirmed_command_does_not_claim_success_or_automatically_replay(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            outcome='unknown', error={'message': 'Native connection failed before result'})}))
        self.assertEqual(record['stage'], 'unknown')
        self.assertEqual(self.queue(), [])
        history = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))
        self.assertIn("/compact: no progress — don't resend", history[0]['text'])
        self.assertNotIn('Compacted', history[0]['text'])

    def test_relay126_previously_running_command_becomes_unconfirmed_after_stream_loss(self):
        record = self.command_record()
        entities = {('_control', 'command-compact'): (1, self.command_control(phase='running'))}
        self.agents.send_queue.reconcile(self.resource, entities, True)
        self.assertEqual(record['stage'], 'running')
        self.agents.send_queue.reconcile(self.resource, entities, False)
        self.assertEqual(record['stage'], 'unknown')
        row = self.agents.send_queue.rows('r2', [])[0]
        self.assertNotIn('Compacting', row['text'])
        self.assertIn('Check the conversation; do not resend.', row['text'])
        self.agents.send_queue.reconcile(self.resource, entities, True)
        self.assertEqual(record['stage'], 'running', 'a fresh current stream may restore its native witness')

    def test_relay126_command_details_never_use_message_delivery_or_edit_hints(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(phase='running')}))
        self.assertEqual(self.queue(), [], 'pending compact does not manufacture a queue item')
        row = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))[0]
        shown = str(row['children'])
        self.assertIn('Pi is compacting the conversation.', shown)
        self.assertNotIn('waiting for delivery', shown.lower())
        self.assertNotIn('waiting to confirm it arrived', shown.lower())
        self.assertNotIn('edit opens', shown.lower())
        self.assertFalse(self.agents.send_queue.editable(record))
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            native_success=False, error={'message': 'private summarizer failed'})}))
        row = self.queue()[0]
        self.assertEqual(row['columns'][0], 'Failed')
        self.assertNotIn('— next: review Details', row['text'], 'the full reason already fits in the line')
        self.assertFalse(any(action['text'] == 'Edit' for action in row['actions']))

    def test_relay126_already_compacted_is_dim_no_change_without_retry_or_next(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            native_success=False, error={'message': 'Already compacted'})}))
        row = self.queue()[0]
        self.assertEqual(record['stage'], 'rejected', 'the actual native failure is not rewritten as success')
        self.assertEqual(row['columns'][0], 'No change')
        self.assertEqual(row['style'], 'dim')
        self.assertEqual(row['columns'][1], '/compact', 'No change already conveys the result at forty columns')
        self.assertNotIn('nothing new', row['text'])
        self.assertIn('Nothing new to compact.', str(row['children']))
        self.assertIn('Already compacted', str(row['children']))
        self.assertNotIn('— next:', row['text'])
        self.assertEqual(row['actions'], [])

    def test_relay126_reporting_deadline_is_one_unconfirmed_line_and_accepts_late_result(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            outcome='unknown', reporting_deadline=True, error={'message': 'No answer from Pi yet.'})}))
        self.assertEqual(self.queue(), [], 'a reporting deadline alone does not make an automatic warning')
        row = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))[0]
        self.assertEqual(record['stage'], 'unknown')
        self.assertIn("/compact: no progress — don't resend", row['text'])
        self.assertIn('Pi has not confirmed the result. It may still be running.', str(row['children']))
        self.assertNotIn('Compacting', row['text'])
        self.assertEqual([action['text'] for action in row['actions']], ['Dismiss'],
                         'local Dismiss is not a resend or native cancellation')
        self.assertEqual(len(self.queue()), 0)
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(native_success=True)}))
        self.assertEqual(record['stage'], 'handled')
        self.assertIn('Compacted', self.queue()[0]['text'])
        self.assertEqual(len(self.queue()), 1)

    def test_relay126_wrong_epoch_command_progress_does_not_claim_native_work(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): {
            'command': 'compact', 'source_epoch': 'other', 'phase': 'running'}}))
        self.assertEqual(record['stage'], 'dispatched')
        self.assertNotIn('Compacting', str(self.queue()))

    def test_relay126_finished_command_is_feedback_not_an_empty_action_table(self):
        self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(native_success=True)}))
        self.assertFalse(any(row.get('id') == 'send-queue' for row in self.core.live['agents-r2']['items']))
        row = self.queue()[0]
        self.assertNotIn('pin', row)
        self.assertTrue(all(a.get('text') == 'Details' and a.get('command') == 'agents.send_queue' for a in row['actions']))
        self.assertFalse(row.get('spinner'))

    def test_relay126_next_submit_retires_only_ok_result_from_the_same_pane(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(native_success=True)}))
        self.agents.send_queue.admit(self.resource, 'other pane submission', 'start', panel='other-pane')
        self.agents.publish_panel(self.resource)
        self.assertIn('send:' + record['delivery'], [row['id'] for row in self.queue()])
        self.agents.send_queue.admit(self.resource, 'next submission', 'start', panel=record['panel'])
        self.agents.publish_panel(self.resource)
        self.assertNotIn('send:' + record['delivery'], [row['id'] for row in self.queue()])
        self.assertEqual(record['stage'], 'handled')
        self.assertIn('send:' + record['delivery'], [row['id'] for row in self.agents.send_queue.rows('r2', [], section='settled')])

    def test_relay126_ok_result_retires_at_ten_minutes_but_stays_in_history(self):
        with mock.patch('agent_send_queue.time.monotonic_ns', return_value=1000000000) as clock:
            record = self.command_record()
            self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(native_success=True)}))
            clock.return_value += 599 * 1000000000
            self.agents.publish_panel(self.resource)
            self.assertIn('send:' + record['delivery'], [row['id'] for row in self.queue()])
            clock.return_value += 1000000000
            self.agents.publish_panel(self.resource)
            self.assertNotIn('send:' + record['delivery'], [row['id'] for row in self.queue()])
            self.assertEqual(record['stage'], 'handled')
            self.assertTrue(self.agents.send_queue.rows('r2', [], section='settled'))

    def test_relay126_failed_command_is_not_retired_by_next_submit_or_ten_minutes(self):
        with mock.patch('agent_send_queue.time.monotonic_ns', return_value=1000000000) as clock:
            record = self.command_record()
            self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
                native_success=False, error={'message': 'private genuine failure'})}))
            self.agents.send_queue.admit(self.resource, 'next submission', 'start', panel=record['panel'])
            clock.return_value += 1000 * 1000000000
            self.agents.publish_panel(self.resource)
            self.assertIn('send:' + record['delivery'], [row['id'] for row in self.queue()])

    def test_relay126_one_shot_expiry_republishes_without_a_workspace_event(self):
        # Keep Restore's real retry timers outside this queue-only constructor mock.
        with mock.patch('agents.threading', types.SimpleNamespace(**vars(threading))), \
                mock.patch('agents.threading.Timer') as timer, mock.patch('agent_send_queue.time.monotonic_ns', return_value=1000000000) as clock:
            record = self.command_record()
            self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(native_success=True)}))
            self.assertEqual(timer.call_args.args[0], 600)
            callback = timer.call_args.args[1]
            clock.return_value += 600 * 1000000000
            callback()
            self.assertNotIn('send:' + record['delivery'], [row['id'] for row in self.queue()])
            self.assertIsNone(self.agents.queue_retire_at)
            self.assertEqual(record['stage'], 'handled')

    def test_relay126_cancelled_expiry_cannot_clear_a_newer_result_timer(self):
        with mock.patch('agents.threading', types.SimpleNamespace(**vars(threading))), \
                mock.patch('agents.threading.Timer') as timer, mock.patch('agent_send_queue.time.monotonic_ns', return_value=1000000000) as clock:
            self.command_record()
            self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(native_success=True)}))
            old_callback = timer.call_args.args[1]
            clock.return_value += 1000000000
            newest = self.command_record(operation='new-operation')
            self.feed(pane.snapshot({('_control', 'new-operation'): self.command_control(native_success=True)}))
            new_due = self.agents.queue_retire_at
            old_callback()
            self.assertEqual(self.agents.queue_retire_at, new_due)
            self.assertIn('send:' + newest['delivery'], [row['id'] for row in self.queue()])

    def test_relay126_no_change_is_ok_and_retires_on_next_submit(self):
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            native_success=False, error={'message': 'Already compacted'})}))
        self.agents.send_queue.admit(self.resource, 'next submission', 'start', panel=record['panel'])
        self.agents.publish_panel(self.resource)
        self.assertNotIn('send:' + record['delivery'], [row['id'] for row in self.queue()])
        self.assertEqual(record['stage'], 'rejected')
        self.assertTrue(self.agents.send_queue.rows('r2', [], section='settled'))

    def test_relay126_failed_command_can_leave_bounded_history_with_counted_gap(self):
        # Audit P1: reporting eviction is not Clear and grants no native retry.
        record = self.command_record()
        self.feed(pane.snapshot({('_control', 'command-compact'): self.command_control(
            native_success=False, error={'message': 'private genuine failure'})}))
        with mock.patch('agent_send_queue.MAX_ENTRIES', 1):
            self.agents.send_queue.admit(self.resource, 'next submission', 'start')
        self.assertNotIn(record['delivery'], self.agents.send_queue.records)
        self.assertEqual(self.agents.send_queue.pruned['r2'], 1)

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

    def test_pre_admission_startup_refusal_keeps_plain_headline_for_outcome_and_error(self):
        message = 'Not sent: Pi was still starting. Send again.'
        for exception in (False, True):
            with self.subTest(exception=exception):
                self.setUp()
                original = self.core.call
                invokes = []
                def call(method, args):
                    if method != 'resource.invoke':
                        return original(method, args)
                    invokes.append(args)
                    if exception:
                        raise VqroError(message, 'starting', data={'sent': False, 'outcome': 'rejected'})
                    return {'outcome': 'rejected', 'error': {'kind': 'starting', 'message': message}}
                with mock.patch.object(self.core, 'call', side_effect=call):
                    if exception:
                        with self.assertRaises(VqroError):
                            self.agents.compose(self.args())
                    else:
                        self.agents.compose(self.args())
                record = next(iter(self.agents.send_queue.records.values()))
                self.assertEqual(record['stage'], 'rejected')
                self.assertEqual(record['error_kind'], 'starting')
                self.assertEqual(self.agents.send_queue.status_rows('r2')[0]['text'], message)
                self.assertEqual(len(invokes), 1, 'no implicit retry after pre-admission refusal')

    def test_explicit_command_starting_error_requires_the_same_no_write_proof_as_literal_send(self):
        for data, proven in ((None, False), ({'sent': False}, False),
                             ({'sent': True, 'outcome': 'indeterminate'}, False),
                             ({'sent': False, 'outcome': 'rejected'}, True),
                             ({'outcome': 'rejected'}, True)):
            with self.subTest(data=data):
                case = pane.AgentPane()
                case.setUp()
                resource, args = case.invocation_fixture()
                original = case.core.call
                invokes = []
                def call(method, params):
                    if method != 'resource.invoke':
                        return original(method, params)
                    invokes.append(params)
                    raise VqroError('unconfirmed startup response', 'starting', data=data)
                with mock.patch.object(case.core, 'call', side_effect=call):
                    try:
                        case.agents.compose(args)
                    except VqroError:
                        pass
                record = next(iter(case.agents.send_queue.records.values()))
                self.assertEqual(invokes[0]['op'], 'agent.command')
                self.assertEqual(len(invokes), 1, 'no implicit retry')
                self.assertEqual(record['stage'], 'rejected' if proven else 'unknown')
                self.assertEqual(case.agents.send_queue.status_rows(resource['id']), [],
                                 'command result is the only status; do not duplicate it as a send warning')
                rows = case.agents.send_queue.rows(resource['id'], case.agents.modes(resource))
                self.assertEqual(len(rows), 1)
                if proven:
                    self.assertEqual(record.get('error_kind'), 'starting')
                    self.assertIn('Not sent', rows[0]['text'])
                    self.assertIn('Nothing was sent', str(rows[0]))
                else:
                    self.assertNotIn('error_kind', record)
                    self.assertIn('Not confirmed', rows[0]['text'])
                    self.assertNotIn('Not sent', str(rows[0]))

    def test_non_startup_command_refusal_keeps_input_only_with_explicit_rejection_proof(self):
        for data, proven in ((None, False), ({'sent': False}, False),
                             ({'outcome': 'rejected'}, True),
                             ({'sent': False, 'outcome': 'rejected'}, True)):
            with self.subTest(data=data):
                case = pane.AgentPane()
                case.setUp()
                resource, args = case.invocation_fixture()
                original = case.core.call
                attempts = []
                def call(method, params):
                    if method != 'resource.invoke':
                        return original(method, params)
                    attempts.append(params)
                    raise VqroError('command is no longer advertised', 'unsupported', data=data)
                with mock.patch.object(case.core, 'call', side_effect=call):
                    if proven:
                        with self.assertRaises(VqroError) as caught:
                            case.agents.compose(args)
                        self.assertIn('Not sent:', str(caught.exception))
                        self.assertIn('— next:', str(caught.exception))
                    else:
                        case.agents.compose(args)
                self.assertEqual(len(attempts), 1, 'refusal or uncertainty never authorizes a replay')
                self.assertEqual(attempts[0]['op'], 'agent.command')
                self.assertEqual(case.agents.send_queue.status_rows(resource['id']), [])
                if proven:
                    self.assertFalse(case.agents.send_queue.records, 'ordinary no-effect refusal stays at input')
                else:
                    record = next(iter(case.agents.send_queue.records.values()))
                    self.assertEqual(record['stage'], 'unknown')
                    self.assertNotIn('error_kind', record)

    def test_starting_kind_without_explicit_no_write_proof_stays_unknown(self):
        record = self.agents.send_queue.admit(self.resource, 'unconfirmed message', 'start', principal='owner')
        self.agents.send_failure(record, VqroError('unconfirmed startup response', 'starting'))
        self.assertEqual(record['stage'], 'unknown')
        self.assertNotIn('error_kind', record)
        self.assertEqual(self.agents.send_queue.status_rows('r2')[0]['text'], '1 unconfirmed')

    def test_async_startup_rejection_retains_plain_reason_and_never_replays(self):
        record = self.agents.send_queue.admit(self.resource, 'first ordinary message', 'start', principal='owner')
        message = 'Not sent: Pi was still starting. Send again.'
        entities = {('receipt', record['delivery']): (1, {'delivery': record['delivery'], 'stage': 'rejected',
                    'error': {'kind': 'starting', 'message': message, 'source': 'adapter'}})}
        self.agents.send_queue.reconcile(self.resource, entities, True)
        self.assertEqual(record['stage'], 'rejected')
        self.assertEqual(record.get('error'), message)
        self.assertEqual(record.get('error_kind'), 'starting')
        status = self.agents.send_queue.status_rows('r2')[0]
        self.assertEqual(status['text'], message)
        self.assertEqual(status['short'], 'Not sent')
        self.assertLessEqual(len(status['short']), 16)
        self.assertTrue(self.agents.send_queue.retryable(record))
        self.assertEqual(len(self.agents.send_queue.records), 1, 'only an explicit retry may create another delivery')

    def test_relay100_unmatched_acceptance_uses_plain_words_without_claiming_delivery(self):
        record = self.agents.send_queue.admit(self.resource, 'private queue fixture', 'start', principal='owner')
        self.agents.send_queue.update(record, 'admitted')
        self.agents.publish_panel(self.resource)
        shown = str(self.queue()[0])
        self.assertEqual(self.queue()[0]['badges'][0]['text'], 'with Pi')
        self.assertNotIn('not yet seen in conversation', shown, 'provenance is behind Details, not an extra normal-state sentence')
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
        self.assertEqual(self.agents.send_queue.rows('r2', {}, section='settled'), [],
                         'exact placement removes the duplicate from history UI too')
        retained = self.agents.send_queue.status(record)
        self.assertEqual((retained['delivery'], retained['stage']), (delivery, 'inserted'))
        self.assertTrue(any(row['delivery'] == delivery and row['echoed']
                            for row in self.agents.send_queue.export('r2')),
                        'UI suppression is not deletion of the bounded retained status')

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
                self.assertEqual(rows[0]['badges'][0]['text'], 'sending')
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
        self.assertEqual(before['badges'][0]['text'], 'unconfirmed')
        self.assertNotIn('notice', reply)
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'receipt', 'id': delivery, 'rev': 1,
                             'value': {'delivery': delivery, 'stage': 'inserted'}}))
        after = self.queue()[0]
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(after['badges'][0]['text'], 'with Pi')
        self.assertNotEqual(after['badges'][0]['text'], 'unconfirmed')
        self.assertFalse(any('fixture lost reply' in text for text, _ in self.core.notices))

    def test_path_starting_send_rejection_is_failed_not_unconfirmed(self):
        original = self.core.call
        text = '/srv/example/project/file.py needs review'
        reason = 'text starting with /srv/example/project/file.py may run as a Pi command or template'
        attempts = []

        def refused(method, args):
            if method == 'resource.invoke':
                attempts.append(args)
                # Core provider rejections prove no effect with outcome alone; sent is absent.
                raise VqroError(reason, 'unsupported', data={'outcome': 'rejected'})
            return original(method, args)

        with mock.patch.object(self.core, 'call', side_effect=refused):
            with self.assertRaises(VqroError) as caught:
                self.agents.compose(self.args(text))
        record = self.agents.send_queue.get('r2', caught.exception.data['queue_entry'])
        self.assertEqual(record['stage'], 'rejected')
        self.assertEqual(self.agents.send_queue.status(record)['outcome'], 'rejected')
        self.assertEqual(len(attempts), 1, 'a refusal must not trigger replay')
        self.assertEqual(attempts[0]['args']['content'][0]['text'], text)
        row = self.queue()[0]
        self.assertEqual(row['badges'][0]['text'], 'not sent')
        self.assertNotIn('unconfirmed', str(row))
        self.assertIn(reason, str(self.details(row)))

    def test_error_kind_or_sent_flag_without_rejection_is_still_unconfirmed(self):
        original = self.core.call
        for data in ({}, {'sent': False}, {'outcome': 'indeterminate', 'sent': True}):
            with self.subTest(data=data):
                def uncertain(method, args):
                    if method == 'resource.invoke':
                        raise VqroError('unsupported after uncertain dispatch', 'unsupported', data=data)
                    return original(method, args)
                with mock.patch.object(self.core, 'call', side_effect=uncertain):
                    reply = self.agents.compose(self.args('/srv/example/project'))
                record = self.agents.send_queue.get('r2', reply['delivery'])
                self.assertEqual(record['stage'], 'unknown')

    def test_rejected_retry_is_fresh_delivery_in_same_row_and_edit_does_not_send(self):
        original = self.core.call
        with mock.patch.object(self.core, 'call', side_effect=lambda m, a: {'outcome': 'rejected',
                'error': {'kind': 'busy', 'message': 'fixture busy'}} if m == 'resource.invoke' else original(m, a)):
            first = self.agents.compose(self.args())
        row = self.queue()[0]
        self.assertEqual(row['badges'][0]['text'], 'not sent')
        self.assertEqual([a['text'] for a in row['actions']], ['Retry…', 'Edit'])
        self.assertTrue(any(a['command'] == 'agents.queue_dismiss' for a in row['menu']))
        before = len([1 for m, _ in self.core.calls if m == 'resource.invoke'])
        edited = self.core.handlers['agents.send_edit']({'resource': 'r2', 'delivery': first['delivery']})
        popup = self.core.live[edited['client']['popup']['view']]
        composer = next(row for row in popup['items'] if row.get('type') == 'composer')
        self.assertEqual(composer['prefill'], 'private queue fixture')
        self.assertEqual(composer['args']['replace_delivery'], first['delivery'])
        self.assertTrue(composer.get('autofocus'), 'edit opens in the text box')
        self.assertIn('Failed', popup['title'])
        self.assertEqual(len([1 for m, _ in self.core.calls if m == 'resource.invoke']), before)
        confirmation = self.core.handlers['agents.send_retry']({'resource': 'r2', 'delivery': first['delivery']})
        self.assertIn('popup', confirmation['client'])
        self.assertEqual(len([1 for m, _ in self.core.calls if m == 'resource.invoke']), before)
        second = self.core.handlers['agents.send_retry']({'resource': 'r2', 'delivery': first['delivery'], 'value': True})
        self.assertNotEqual(first['delivery'], second['delivery'])
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(self.queue()[0]['id'], row['id'])
        self.assertNotIn(first['delivery'], self.agents.send_queue.records)

    def test_edit_submission_replaces_one_row_without_reusing_native_delivery(self):
        with mock.patch.object(self.core, 'call', wraps=self.core.call) as call:
            first = self.agents.compose(self.args())
            old = self.agents.send_queue.get('r2', first['delivery'])
            self.agents.send_queue.update(old, 'unknown')
            old['native_outcome'] = 'indeterminate'
            self.agents.publish_panel(self.resource)  # publish the deliberately changed fixture evidence
            row_id = self.queue()[0]['id']
            popup = self.agents.send_edit({'resource': 'r2', 'delivery': first['delivery']})
            editor = next(row for row in self.core.live[popup['client']['popup']['view']]['items'] if row.get('type') == 'composer')
            second = self.agents.compose(dict(editor['args'], text='revised queue fixture'))
            self.assertNotEqual(first['delivery'], second['delivery'])
            self.assertEqual(len(self.queue()), 1)
            self.assertEqual(self.queue()[0]['id'], row_id)
            self.assertIn('revised queue fixture', self.queue()[0]['text'])
            sent = [args[1] for args, _ in call.call_args_list if args[0] == 'resource.invoke']
            self.assertEqual(len(sent), 2)
            self.assertNotEqual(sent[0]['args']['delivery'], sent[1]['args']['delivery'])
            with self.assertRaises(VqroError):
                self.agents.compose(dict(editor['args'], text='stale edit'))
            self.assertEqual(len([args for args, _ in call.call_args_list if args[0] == 'resource.invoke']), 2)

    def test_replaced_submission_cannot_recreate_itself_before_native_dispatch(self):
        entered, release = threading.Event(), threading.Event()
        original = self.agents._compose
        failures = []
        def held(args, timing):
            if args.get('text') == 'old draft':
                entered.set()
                self.assertTrue(release.wait(2))
            return original(args, timing)
        def submit():
            try:
                self.agents.compose(self.args('old draft'))
            except VqroError as error:
                failures.append(error)
        with mock.patch.object(self.agents, '_compose', side_effect=held):
            thread = threading.Thread(target=submit)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                old = next(iter(self.agents.send_queue.records))
                self.agents.send_queue.update(self.agents.send_queue.records[old], 'unknown')
                reply = self.agents.compose(self.args('replacement', replace_delivery=old))
            finally:
                release.set()
                thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertEqual(list(self.agents.send_queue.records), [reply['delivery']])
        native = [args for method, args in self.core.calls if method == 'resource.invoke']
        self.assertEqual(len(native), 1)
        self.assertEqual(native[0]['args']['content'][0]['text'], 'replacement')

    def test_locally_waiting_edit_saves_without_native_send_and_cancel_changes_nothing(self):
        self.resource['data']['agent']['state'] = 'running'
        first = self.agents.compose(self.args())
        row_id = self.queue()[0]['id']
        popup = self.agents.send_edit({'resource': 'r2', 'delivery': first['delivery']})
        content = self.core.live[popup['client']['popup']['view']]
        editor = next(row for row in content['items'] if row.get('type') == 'composer')
        self.assertIn('Waiting', content['title'])
        self.assertTrue(editor['autofocus'])
        self.assertEqual(editor['controls'][0]['text'], 'Save')
        self.assertEqual(editor['send_label'], 'Save')
        before = copy.deepcopy(self.agents.send_queue.records)
        self.agents.send_edit_cancel({})
        self.assertEqual(self.agents.send_queue.records, before)
        reply = self.agents.send_edit_save(dict(editor['args'], text='saved draft'))
        self.assertEqual(reply['stage'], 'choosing')
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(self.queue()[0]['id'], row_id)
        self.assertIn('saved draft', self.queue()[0]['text'])
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_handed_off_rows_have_no_edit_and_late_delivery_refuses_without_replacement(self):
        first = self.agents.compose(self.args())
        self.assertNotIn('Edit', [action['text'] for action in self.queue()[0]['actions']])
        with self.assertRaisesRegex(VqroError, '— next:'):
            self.agents.send_edit({'resource': 'r2', 'delivery': first['delivery']})
        record = self.agents.send_queue.records[first['delivery']]
        record.update(stage='unknown', native_outcome='indeterminate')
        popup = self.agents.send_edit({'resource': 'r2', 'delivery': first['delivery']})
        editor = next(row for row in self.core.live[popup['client']['popup']['view']]['items'] if row.get('type') == 'composer')
        self.assertEqual(editor['controls'][0]['text'], 'Send again')
        self.assertEqual(editor['send_label'], 'Send again')
        self.assertNotIn('clear_on_submit', editor, 'failed submission retains edited draft in popup')
        self.agents.send_queue.update(record, 'inserted')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'delivered — next:'):
            self.agents.compose(dict(editor['args'], text='must stay in popup'))
        self.assertEqual(self.agents.send_queue.records, before)

    def test_invalid_edit_preserves_original_and_does_not_send(self):
        first = self.agents.compose(self.args())
        original = copy.deepcopy(self.agents.send_queue.records)
        args = self.args(text='x' * 65537, replace_delivery=first['delivery'])
        before = len([1 for method, _ in self.core.calls if method == 'resource.invoke'])
        with self.assertRaises(VqroError):
            self.agents.compose(args)
        self.assertEqual(self.agents.send_queue.records, original)
        self.assertEqual(len([1 for method, _ in self.core.calls if method == 'resource.invoke']), before)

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
        self.assertEqual(row['badges'][0]['text'], 'choose')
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
        saved = copy.deepcopy(self.agents.send_queue.export('r2'))
        from agents import Agents
        self.core.calls.clear()
        recovered = Agents(self.core)
        self.agents = recovered
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))
        self.assertEqual(recovered.send_queue.records, {})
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
        self.assertEqual(self.queue()[0]['badges'][0]['text'], 'with Pi')
        self.assertEqual(self.agents.send_queue.records[reply['delivery']]['stage'], 'inserted')
        details = self.agents.gear_panel(self.resource)
        self.assertIn('last 32 messages per agent', str(details))  # audit P1: ACKs cannot pin reporting forever
        self.assertIn('32', str(details))
        self.assertIn('256 KiB', str(details))

    def test_unknown_or_failed_entry_keeps_controls_until_exact_late_message_replaces_it(self):
        # Retry is offered only while native admission is NOT known (relay-97): a rejected send, or an unknown one
        # whose native outcome is itself indeterminate. Once admission is known, only Edit remains.
        # Retry remains first among available actions; unknown-row controls live in its opened body/menu (mock 05).
        for stage, native, expected in (('unknown', 'indeterminate', ['Send again…', 'Edit', 'Dismiss']), ('rejected', 'rejected', ['Retry…', 'Edit']),
                                        ('unknown', 'accepted', [])):
            with self.subTest(stage=stage, native=native):
                self.setUp()
                reply = self.agents.compose(self.args())
                record = self.agents.send_queue.records[reply['delivery']]
                self.agents.send_queue.update(record, stage)
                record['native_outcome'] = native
                self.agents.publish_panel(self.resource)
                row = self.queue()[0]
                available = row['actions'] + [action for child in row.get('children', [])
                    if child.get('type') == 'chips' and child.get('requires_absent') != ['actions']
                    for action in child.get('chips', [])]
                self.assertEqual([a['text'] for a in available], expected)
                if stage == 'unknown':
                    self.assertEqual(row['actions'], [])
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
        self.assertEqual(self.queue()[0]['badges'][0]['text'], 'with Pi')
        self.assertEqual(self.agents.send_queue.records[reply['delivery']]['stage'], 'completed')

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
