"""Joint-render corrections: real producer declarations, fake Core, no renderer/runtime claim."""
import copy
import unittest
import test_agent_pane as pane
import test_relay172_producers as contract


class JointProducerContract(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed
    make_v0 = pane.AgentPane.make_v0
    target = contract.ConciseProducerContract.target
    admit = contract.ConciseProducerContract.admit
    local_row = contract.ConciseProducerContract.local_row

    def test_definite_rejection_has_retry_edit_inline_and_dismiss_only_in_menu(self):
        record = self.admit('rejected')
        before = copy.deepcopy(record)
        row = self.local_row(record)
        self.assertEqual([a['text'] for a in row['actions']], ['Retry…', 'Edit'])
        self.assertTrue(any(a['command'] == 'agents.queue_dismiss' for a in row['menu']))
        legacy = next(child for child in row['children'] if child.get('requires_absent') == ['actions'])
        self.assertEqual(legacy['chips'], row['actions'])
        for action in row['actions']:
            self.assertEqual(action['args'], {'resource': 'r2', 'delivery': record['delivery']})
        self.assertEqual(record, before)

    def test_definite_retry_confirmation_does_not_claim_an_unconfirmed_delivery(self):
        record = self.admit('rejected')
        action = self.agents.send_queue.retry_action(record)
        self.assertEqual(action['text'], 'Retry…')
        self.assertIn('not sent', action['options_description'])
        self.assertNotIn('may already', action['options_description'])
        self.assertNotIn('duplicate', str(action['options']))
        self.assertEqual([option['value'] for option in action['options']], [False, True])
        self.assertFalse(action['value'])
        self.assertEqual(action['command'], 'agents.send_retry')

    def test_rejection_details_do_not_repeat_the_unconfirmed_edit_warning(self):
        record = self.admit('rejected')
        panel = self.agents.send_queue.message_panel('r2', record['delivery'], self.agents.modes(self.target()), 'Pi')
        self.assertNotIn('may duplicate an earlier attempt', str(panel))
        self.agents.send_queue.update(record, 'unknown')
        unknown = self.agents.send_queue.message_panel('r2', record['delivery'], self.agents.modes(self.target()), 'Pi')
        self.assertIn('may duplicate an earlier attempt', str(unknown))

    def test_unconfirmed_retry_keeps_duplicate_confirmation_and_hidden_inline_actions(self):
        record = self.admit('unknown')
        action = self.agents.send_queue.retry_action(record)
        self.assertEqual(action['text'], 'Send again…')
        self.assertEqual(action['options_description'], 'It may already have arrived. Sending again may run it twice.')
        self.assertIn('may duplicate', str(action['options']))
        self.assertEqual(self.local_row(record)['actions'], [])
        self.assertEqual(action['args'], {'resource': 'r2', 'delivery': record['delivery']})

    def restore_notice(self):
        import test_agent_restore_recovery_card as fixture
        case = fixture.RecoveryCard(); case.setUp(); self.addCleanup(case.doCleanups)
        return case.policy.notice_items(case.view, {'linked': False})[0]

    def test_actual_restore_publication_precedes_composer_and_footer(self):
        self.make_v0(queue=[])
        notice = self.restore_notice()
        self.core.entries['view/agents-r2'] = {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'r2', 'agent_binding': True,
            'agent_notice': [notice]}}
        self.agents.publish_panel(self.target())
        rows = self.core.live['agents-r2']['items']
        restored = next(i for i, row in enumerate(rows) if row.get('id') == 'restart-unpause')
        composer = next(i for i, row in enumerate(rows) if row.get('type') == 'composer')
        self.assertLess(restored, composer)
        self.assertEqual(rows[restored]['hint'], 'Subagents unpause separately.')
        self.assertEqual(notice, self.restore_notice(), 'binding does not mutate persisted notice declarations')

    def test_restore_notice_precedes_footer_even_without_a_composer(self):
        from agents import Agents
        notice = self.restore_notice()
        content = {'items': [{'id': 'body', 'text': 'body'}, {'id': 'gear', 'type': 'chips', 'pin': 'bottom'}]}
        before = copy.deepcopy(content)
        result = Agents.binding_content(content, {'agent_notice': [notice]})
        self.assertEqual([row.get('id') for row in result['items']], ['body', 'restart-unpause', 'gear'])
        self.assertEqual(content, before)

    def test_restore_unpause_is_right_side_action_with_identical_legacy_fallback(self):
        row = self.restore_notice()
        self.assertEqual(row['type'], 'item')
        self.assertEqual(row['actions'], [{'text': 'Unpause', 'command': 'agent-restore.unpause', 'args': {'view': 'agents-r2'}}])
        self.assertEqual(row['fallback']['type'], 'chips')
        self.assertEqual(row['fallback']['chips'], row['actions'])
        self.assertEqual(row['menu'], row['fallback']['menu'])

    def test_restart_only_when_existing_exact_held_target_supports_it(self):
        import test_agent_restore_recovery_card as fixture
        case = fixture.RecoveryCard(); case.setUp(); self.addCleanup(case.doCleanups)
        def actions():return case.policy.card(case.view, case.record, 'Not confirmed')['items'][0]['actions']
        self.assertFalse(any(a['command'] == 'agent-restore.restart_paused' for a in actions()))
        case.held_rescue()
        action = next(a for a in actions() if a['command'] == 'agent-restore.restart_paused')
        self.assertEqual(action['text'], 'Restart…')
        self.assertEqual(action['label'], action['text'])
        self.assertEqual(action['args'], {'view': case.view, 'target_view': 'restored-rescue', 'resource': 'r3'})


class JointRestartDetails(unittest.TestCase):
    def test_restart_details_first_line_is_a_complete_no_resend_fact(self):
        import test_agent_restart as fixture
        case = fixture.Bulk(); case.setUp(); self.addCleanup(case.doCleanups)
        plan = case.flow.prepare({'resource': 'r1'}); case.flow.confirm({'job': plan['job']})
        panel = case.ext.live['agents-restart-report']
        details = next(row for row in panel['items'] if row.get('text') == 'Details')
        self.assertEqual(details['children'][0]['text'], 'Re-sent: nothing')
        self.assertEqual(panel['items'][0]['text'], '✓ Restarted · same conversation')
        self.assertEqual(case.executed, ['r1'])
