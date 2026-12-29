"""Local queue dismissal is never the native queue-clear effect."""
import copy
import unittest
from unittest import mock

import test_agent_send_queue as queue_tests
from vqro_ext import VqroError


class QueueDismiss(unittest.TestCase):
    def setUp(self):
        self.fixture = queue_tests.SendQueueTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.agents, self.core, self.resource = self.fixture.agents, self.fixture.core, self.fixture.resource

    def record(self, stage, principal='owner'):
        row = self.agents.send_queue.admit(self.resource, 'private ' + stage, 'start', principal=principal)
        self.agents.send_queue.update(row, stage)
        return row

    def dismiss(self, **args):
        return self.agents.queue_dismiss(dict(resource='r2', **args))

    def no_native_effect(self):
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def command_control(self, **fields):
        self.fixture.feed(queue_tests.pane.snapshot({('_control', 'command-compact'):
            self.fixture.command_control(**fields)}))

    def test_failed_command_without_native_acceptance_can_be_cleared(self):
        row = self.fixture.command_record()
        self.command_control(native_success=False, error={'message': 'private native refusal'})
        self.assertEqual(row['stage'], 'rejected')
        preview = self.dismiss(states=['failed'], preview=True)
        self.assertEqual(preview['selection'][0]['delivery'], row['delivery'])
        result = self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual([entry['delivery'] for entry in result['removed']], [row['delivery']])
        self.no_native_effect()

    def test_no_answer_command_without_native_acceptance_can_be_cleared(self):
        row = self.fixture.command_record()
        self.command_control(outcome='unknown', reporting_deadline=True)
        preview = self.dismiss(states=['unconfirmed'], preview=True)
        self.assertTrue(preview['confirmation_required'])
        result = self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual([entry['delivery'] for entry in result['removed']], [row['delivery']])
        self.no_native_effect()

    def test_command_ok_results_can_be_explicitly_cleared_into_history(self):
        for success, fields in [(True, {}), (False, {'error': {'message': 'Already compacted'}})]:
            with self.subTest(native_success=success):
                row = self.fixture.command_record()
                self.command_control(native_success=success, **fields)
                preview = self.dismiss(states=['settled'], preview=True)
                self.assertIn(row['delivery'], [entry['delivery'] for entry in preview['selection']])
                result = self.agents.queue_dismiss(preview['apply_args'])
                self.assertIn(row['delivery'], [entry['delivery'] for entry in result['removed']])
                self.assertTrue(row['command_cleared'])
                self.assertIn('send:' + row['delivery'], [entry['id'] for entry in self.agents.send_queue.rows('r2', [])])
                self.assertNotIn('send:' + row['delivery'], [entry['id'] for entry in self.fixture.queue()])
        self.no_native_effect()

    def test_accepted_no_answer_requires_confirmation_and_late_result_stays_in_history(self):
        row = self.fixture.command_record()
        self.command_control(phase='running')
        self.command_control(outcome='unknown', reporting_deadline=True)
        self.assertEqual(row['native_outcome'], 'accepted')
        question = self.dismiss()
        self.assertEqual(question['removed'], [])
        self.assertFalse(row.get('command_cleared'))
        popup = self.core.live[question['client']['popup']['view']]
        self.assertIn('may still finish', popup['title'])
        self.assertEqual(popup['items'][0]['text'], 'Cancel')
        self.assertIs(popup['items'][0]['args']['value'], False)
        self.agents.queue_dismiss(popup['items'][0]['args'])
        self.assertFalse(row.get('command_cleared'))
        self.agents.queue_dismiss(popup['items'][-1]['args'])
        self.assertTrue(row['command_cleared'])
        self.assertEqual(row['native_outcome'], 'accepted', 'clearing reporting cannot erase native evidence')
        self.assertTrue(self.agents.send_queue.prunable(row), 'audit P1: uncertain history may be evicted with a gap; Clear still does not cancel')
        self.assertNotIn('send:' + row['delivery'], [entry['id'] for entry in self.agents.send_queue.rows('r2', [])])
        self.command_control(native_success=True)
        self.assertEqual(row['stage'], 'handled')
        self.assertIn('send:' + row['delivery'], [entry['id'] for entry in self.agents.send_queue.rows('r2', [], section='settled')])
        self.assertNotIn('send:' + row['delivery'], [entry['id'] for entry in self.fixture.queue()])
        self.assertTrue(self.agents.send_queue.prunable(row))
        self.no_native_effect()

    def test_settled_failed_command_with_acceptance_can_be_cleared_without_pending_warning(self):
        row = self.fixture.command_record()
        self.command_control(phase='running')
        self.command_control(native_success=False, error={'message': 'private failure after start'})
        self.assertEqual(row['native_outcome'], 'accepted')
        self.assertTrue(self.agents.send_queue.prunable(row))  # reporting retention, not Clear permissions
        preview = self.dismiss(states=['failed'], preview=True)
        self.assertFalse(preview['confirmation_required'])
        result = self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual([entry['delivery'] for entry in result['removed']], [row['delivery']])
        self.assertTrue(row['command_cleared'])
        self.assertTrue(self.agents.send_queue.prunable(row))
        self.no_native_effect()

    def test_settled_filter_is_command_only_and_cannot_clear_message_acceptance(self):
        failed_message = self.record('rejected')
        handled_message = self.record('handled')
        accepted_message = self.record('accepted')
        self.agents.send_queue.update(accepted_message, 'unknown')
        before = copy.deepcopy(self.agents.send_queue.records)
        preview = self.dismiss(states=['settled'], preview=True)
        self.assertEqual(preview['selection'], [])
        self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual(set(self.agents.send_queue.records), set(before), 'the settled filter removes no message rows')
        self.assertEqual(handled_message['native_outcome'], 'observed')
        self.assertEqual(accepted_message['native_outcome'], 'accepted')
        self.assertFalse(self.agents.send_queue.dismissible(handled_message))
        self.assertFalse(self.agents.send_queue.dismissible(accepted_message))
        self.assertTrue(self.agents.send_queue.dismissible(failed_message))
        self.no_native_effect()

    def test_cleared_uncertain_command_can_leave_history_but_is_never_replayed(self):
        row = self.fixture.command_record()
        self.command_control(phase='running')
        self.command_control(outcome='unknown', reporting_deadline=True)
        preview = self.dismiss(preview=True)
        self.agents.queue_dismiss(preview['apply_args'])
        # Audit P1: a cleared uncertain report must not veto future work.
        with mock.patch('agent_send_queue.MAX_ENTRIES', 1):
            self.agents.send_queue.admit(self.resource, 'new submission', 'start')
        self.assertTrue(row['command_cleared'])
        self.assertNotIn(row['delivery'], self.agents.send_queue.records)
        self.assertEqual(self.agents.send_queue.pruned['r2'], 1)
        self.assertEqual(self.dismiss(preview=True)['selection'], [])
        self.no_native_effect()

    def test_command_reporting_metadata_changes_invalidate_exact_revision_preview(self):
        row = self.fixture.command_record()
        self.command_control(outcome='unknown')
        preview = self.dismiss(preview=True)
        revision = row['revision']
        self.command_control(outcome='unknown')
        self.assertEqual(row['revision'], revision, 'identical native reporting is stable')
        self.command_control(outcome='unknown', reporting_deadline=True)
        self.assertGreater(row['revision'], revision, 'No answer rendering changed without a stage change')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'queue list changed'):
            self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual(self.agents.send_queue.records, before)
        self.no_native_effect()

    def test_failed_command_is_evicted_with_gap_without_requiring_a_clear(self):
        row = self.fixture.command_record()
        self.command_control(native_success=False, error={'message': 'private native refusal'})
        self.assertTrue(self.agents.send_queue.prunable(row))
        # Audit P1: failed reporting is disposable; user Clear remains separate.
        with mock.patch('agent_send_queue.MAX_ENTRIES', 1):
            self.agents.send_queue.admit(self.resource, 'next submission', 'start')
        self.assertNotIn(row['delivery'], self.agents.send_queue.records)
        self.assertFalse(row.get('command_cleared'))
        self.assertEqual(self.agents.send_queue.pruned['r2'], 1)
        self.no_native_effect()

    def test_late_compacted_result_invalidates_an_unconfirmed_command_clear_preview(self):
        row = self.fixture.command_record()
        self.command_control(outcome='unknown', reporting_deadline=True)
        preview = self.dismiss(preview=True)
        self.command_control(native_success=True)
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'queue list changed'):
            self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual(self.agents.send_queue.records, before)
        self.assertEqual(row['stage'], 'handled')
        self.assertTrue(self.agents.send_queue.prunable(row), 'bounded history pruning is not user dismissal')
        self.no_native_effect()

    def test_same_pane_pin_retirement_invalidates_settled_clear_preview_once(self):
        row = self.fixture.command_record()
        self.command_control(native_success=True)
        preview = self.dismiss(states=['settled'], preview=True)
        revision = row['revision']
        self.agents.send_queue.admit(self.resource, 'next submission', 'start', panel=row['panel'])
        self.assertTrue(row['pin_retired'])
        self.assertGreater(row['revision'], revision)
        retired_revision = row['revision']
        self.agents.send_queue.admit(self.resource, 'another submission', 'start', panel=row['panel'])
        self.assertEqual(row['revision'], retired_revision, 'already retired pin does not churn revisions')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'queue list changed'):
            self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual(self.agents.send_queue.records, before)
        self.no_native_effect()

    def test_timed_pin_retirement_invalidates_settled_clear_preview_once(self):
        with mock.patch('agents.threading.Timer'), mock.patch('agent_send_queue.time.monotonic_ns', return_value=1000000000) as clock:
            row = self.fixture.command_record()
            self.command_control(native_success=True)
            preview = self.dismiss(states=['settled'], preview=True)
            revision = row['revision']
            clock.return_value += 600 * 1000000000
            self.assertEqual(self.agents.send_queue.retire_due(), {'r2'})
            self.assertTrue(row['pin_retired'])
            self.assertGreater(row['revision'], revision)
            retired_revision = row['revision']
            self.assertEqual(self.agents.send_queue.retire_due(), set())
            self.assertEqual(row['revision'], retired_revision)
            before = copy.deepcopy(self.agents.send_queue.records)
            with self.assertRaisesRegex(VqroError, 'queue list changed'):
                self.agents.queue_dismiss(preview['apply_args'])
            self.assertEqual(self.agents.send_queue.records, before)
        self.no_native_effect()

    def test_failed_filter_removes_only_failed_local_rows(self):
        failed = self.record('rejected')
        others = [self.record(stage) for stage in ('unknown', 'inserted', 'choosing', 'admitted')]
        result = self.dismiss(states=['failed'])
        self.assertEqual([row['delivery'] for row in result['removed']], [failed['delivery']])
        self.assertEqual(set(self.agents.send_queue.records), {row['delivery'] for row in others})
        self.assertIn('— next:', result['message'])
        self.no_native_effect()

    def test_preview_and_cancel_do_not_remove_anything(self):
        self.record('rejected'); self.record('unknown')
        before = copy.deepcopy(self.agents.send_queue.records)
        preview = self.dismiss(preview=True)
        self.assertEqual(preview['removed'], [])
        self.assertEqual(len(preview['would_remove']), 2)
        self.assertTrue(preview['confirmation_required'])
        self.assertEqual(self.agents.send_queue.records, before)
        question = self.dismiss()
        popup = self.core.live[question['client']['popup']['view']]
        self.assertIn('1 message may have arrived', popup['title'])
        self.assertEqual(popup['items'][0]['text'], 'Cancel')
        cancel = self.agents.queue_dismiss(popup['items'][0]['args'])
        self.assertEqual(cancel['removed'], [])
        self.assertEqual(self.agents.send_queue.records, before)
        self.no_native_effect()

    def test_confirmation_is_snapshot_scoped_and_never_removes_delivered_rows(self):
        old = self.record('unknown')
        delivered = self.record('inserted')
        question = self.dismiss()
        popup = self.core.live[question['client']['popup']['view']]
        new = self.record('unknown')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, '— next:'):
            self.agents.queue_dismiss(popup['items'][-1]['args'])
        self.assertEqual(self.agents.send_queue.records, before)
        preview = self.dismiss(preview=True)
        result = self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual({row['delivery'] for row in result['removed']}, {old['delivery'], new['delivery']})
        self.assertIn(delivered['delivery'], self.agents.send_queue.records)
        self.no_native_effect()

    def test_delivered_meanwhile_is_kept_and_new_risk_refuses(self):
        failed, unknown = self.record('rejected'), self.record('unknown')
        question = self.dismiss()
        confirm = self.core.live[question['client']['popup']['view']]['items'][-1]['args']
        self.agents.send_queue.update(failed, 'unknown')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, '— next:'):
            self.agents.queue_dismiss(confirm)
        self.assertEqual(self.agents.send_queue.records, before)
        self.agents.send_queue.update(unknown, 'inserted')
        preview = self.dismiss(preview=True)
        result = self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual([row['delivery'] for row in result['removed']], [failed['delivery']])
        self.assertIn(unknown['delivery'], self.agents.send_queue.records)
        self.no_native_effect()

    def test_not_sent_includes_rejected_and_cancelled_but_not_waiting(self):
        rejected, cancelled, waiting = self.record('rejected'), self.record('cancelled'), self.record('choosing')
        result = self.dismiss(states=['not_sent'])
        self.assertEqual({row['delivery'] for row in result['removed']}, {rejected['delivery'], cancelled['delivery']})
        self.assertIn(waiting['delivery'], self.agents.send_queue.records)
        self.no_native_effect()

    def test_invalid_state_filters_are_atomic(self):
        self.record('unknown')
        before = copy.deepcopy(self.agents.send_queue.records)
        for states in ([], 'failed', ['delivered'], ['failed', 1], [True]):
            with self.subTest(states=states), self.assertRaises(VqroError):
                self.dismiss(states=states, confirm=True)
            self.assertEqual(self.agents.send_queue.records, before)
        self.no_native_effect()

    def test_only_submitter_or_current_owner_can_clear_a_row(self):
        own, other = self.record('rejected', 'p:self'), self.record('rejected', 'p:other')
        self.core.caller_record = {'principal': 'p:self', 'actor': 'p:self', 'initiator': 'p:self'}
        result = self.dismiss(states=['failed'])
        self.assertEqual([row['delivery'] for row in result['removed']], [own['delivery']])
        self.assertIn(other['delivery'], self.agents.send_queue.records)
        self.core.caller_record = {'principal': 'undeclared', 'actor': 'undeclared', 'initiator': 'undeclared'}
        with self.assertRaises(VqroError):
            self.dismiss(confirm=True)
        self.assertIn(other['delivery'], self.agents.send_queue.records)
        self.core.caller_record = {'principal': 'owner', 'actor': 'owner', 'initiator': 'owner'}
        self.assertEqual([row['delivery'] for row in self.dismiss()['removed']], [other['delivery']])
        self.no_native_effect()

    def test_explicit_resource_never_follows_a_rebound_view(self):
        old = self.record('rejected')
        self.core.resources['r8'] = copy.deepcopy(self.resource)
        self.core.resources['r8']['id'] = 'r8'
        other = self.agents.send_queue.admit(self.core.resources['r8'], 'other target', 'start', principal='owner')
        self.agents.send_queue.update(other, 'rejected')
        self.core.entries['view/alias'] = {'version': 1, 'value': {'owner': 'agents', 'kind': 'panel',
            'agent_binding': True, 'resource': 'r8'}}
        result = self.dismiss(states=['failed'], context={'view': 'alias', 'resource': 'r8', 'resource_kind': 'agent'})
        self.assertEqual([row['delivery'] for row in result['removed']], [old['delivery']])
        self.assertIn(other['delivery'], self.agents.send_queue.records)
        self.no_native_effect()

    def test_positive_ack_is_never_dismissible_after_placement_loss(self):
        for stage in ('admitted', 'accepted', 'queued'):
            with self.subTest(stage=stage):
                self.resource['available'] = True
                row = self.record(stage)
                self.resource['available'] = False
                self.agents.send_queue.reconcile(self.resource, {}, True)
                self.assertEqual((row['stage'], row['native_outcome']), ('unknown', 'accepted'))
                preview = self.dismiss(preview=True)
                self.assertEqual(preview['would_remove'], [])
                self.agents.queue_dismiss(preview['apply_args'])
                self.assertIn(row['delivery'], self.agents.send_queue.records)
                self.assertEqual(self.agents.delivery_status({'resource': 'r2', 'delivery': row['delivery']})['outcome'], 'accepted')
        self.no_native_effect()

    def test_script_apply_requires_snapshot_and_refuses_new_rows(self):
        self.record('unknown')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'preview is required'):
            self.dismiss(confirm=True)
        self.assertEqual(self.agents.send_queue.records, before)
        preview = self.dismiss(preview=True)
        self.assertIsInstance(preview['apply_args']['selection'][0]['revision'], str)
        self.record('unknown')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'queue list changed'):
            self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual(self.agents.send_queue.records, before)
        self.no_native_effect()

    def test_confirm_refuses_delivered_member_atomically(self):
        unknown, failed = self.record('unknown'), self.record('rejected')
        question = self.dismiss()
        apply = self.core.live[question['client']['popup']['view']]['items'][-1]['args']
        self.agents.send_queue.update(unknown, 'inserted')
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'queue list changed'):
            self.agents.queue_dismiss(apply)
        self.assertEqual(self.agents.send_queue.records, before)
        self.assertIn(failed['delivery'], self.agents.send_queue.records)
        self.no_native_effect()

    def test_revision_refuses_aba_but_identical_observations_are_stable(self):
        row = self.record('unknown')
        preview = self.dismiss(preview=True)
        revision = row['revision']
        self.agents.send_queue.update(row, 'unknown')
        self.assertEqual(row['revision'], revision)
        self.agents.send_queue.update(row, 'rejected')
        self.agents.send_queue.update(row, 'unknown')
        self.assertGreater(row['revision'], revision)
        before = copy.deepcopy(self.agents.send_queue.records)
        with self.assertRaisesRegex(VqroError, 'queue list changed'):
            self.agents.queue_dismiss(preview['apply_args'])
        self.assertEqual(self.agents.send_queue.records, before)
        self.no_native_effect()

    def test_header_clear_is_failed_only_and_confirmation_view_is_predeclared(self):
        unknown = self.record('unknown')
        self.agents.publish_panel(self.resource)
        group = next(row for row in self.core.live['agents-r2']['items'] if row.get('id') == 'send-queue')
        self.assertTrue(all(a.get('command') == 'agents.send_queue' for a in group.get('actions', [])),
                        'unknown-row group may open History, never bulk-dismiss an uncertain effect')
        first, second = self.record('rejected'), self.record('rejected')
        self.agents.publish_panel(self.resource)
        group = next(row for row in self.core.live['agents-r2']['items'] if row.get('id') == 'send-queue')
        self.assertEqual([a['text'] for a in group['actions'] if a.get('command') == 'agents.queue_dismiss'], ['Clear failed'])
        self.assertEqual(group['menu'][0]['label'], 'Clear failed')
        action = group['actions'][0]
        self.assertEqual(action['command'], 'agents.queue_dismiss')
        self.assertEqual(action['args']['states'], ['failed'])
        self.assertEqual({row['delivery'] for row in action['args']['selection']},
                         {first['delivery'], second['delivery']})
        self.assertNotIn(unknown['delivery'], {row['delivery'] for row in action['args']['selection']})
        self.assertEqual(self.core.value('view/agents-queue-dismiss-r2')['kind'], 'panel')
        self.no_native_effect()
