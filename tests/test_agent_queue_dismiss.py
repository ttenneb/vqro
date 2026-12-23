"""Local queue dismissal is never the native queue-clear effect."""
import copy
import unittest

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

    def test_header_uses_one_existing_action_and_confirmation_view_is_predeclared(self):
        self.record('unknown')
        self.agents.publish_panel(self.resource)
        group = next(row for row in self.core.live['agents-r2']['items'] if row.get('id') == 'send-queue')
        self.assertEqual([action['text'] for action in group['actions']], ['Clear'])
        self.assertEqual(group['menu'][0]['label'], 'Clear failed and unconfirmed…')
        self.assertEqual(group['actions'][0]['command'], 'agents.queue_dismiss')
        self.assertEqual(self.core.value('view/agents-queue-dismiss-r2')['kind'], 'panel')
        self.no_native_effect()
