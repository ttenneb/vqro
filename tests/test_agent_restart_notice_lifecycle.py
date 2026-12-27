"""A completed restart leaves no generic warning strip in the live agent pane."""
import copy
import unittest

import test_pi_restart as native_fixture
import test_agent_restart as ui_fixture
import agent_restart_text as text
from agents import Agents

OLD_NOTICE = ('Protected launch-notice links follow only an attested same-session successor; Off and pause still win. '
              'Notice and ordinary inbox outcomes are reported separately. Earlier input is never replayed.')


class RestartNoticeLifecycle(unittest.TestCase):
    def test_finished_native_restart_does_not_bind_the_disclosure_to_the_pane(self):
        for recovery in (False, True):
            with self.subTest(paused_recovery=recovery):
                case = native_fixture.Restart(); case.setUp()
                case.record['testing_enabled'] = False  # no unrelated testing warning in this case
                if recovery: case.paused_restore()
                plan = case.flow.prepare({'resource': 'old', 'view': 'pane', **({'recover_paused': True} if recovery else {})})
                result = case.execute(plan['ticket'])
                self.assertEqual(result['state'], 'restarted')
                self.assertTrue(result['resumed'] and result['bound'])
                self.assertEqual(case.ext.value('view/pane').get('agent_notice'), [], 'completed restart must leave no strip')
                self.assertIn('notice', result, 'disclosures remain in the diagnostic result, not the pane')

    def test_initial_bind_preserves_each_panes_notices_in_both_restart_modes(self):
        for recovery in (False, True):
            with self.subTest(paused_recovery=recovery):
                case = native_fixture.Restart(); case.setUp()
                case.record['testing_enabled'] = False
                if recovery: case.paused_restore()
                primary = {'id': 'unrelated-review', 'text': 'Testing hooks need attention',
                           'expanded': False, 'children': [{'text': 'Preserve this separate warning.'}]}
                alias = {'id': 'alias-warning', 'text': 'Separate alias fact', 'expanded': False,
                         'children': [{'text': 'Alias-specific warning, not the primary warning.'}]}
                extended = {'text': OLD_NOTICE + ' Extra historical fact.', 'style': 'warn'}
                case.ext.entries['view/pane']['value']['agent_notice'] = [
                    {'text': OLD_NOTICE, 'style': 'warn'}, copy.deepcopy(primary), copy.deepcopy(extended)]
                case.ext.entries['view/alias'] = copy.deepcopy(case.ext.entries['view/pane'])
                case.ext.entries['view/alias']['value']['agent_notice'] = [
                    {'text': OLD_NOTICE, 'style': 'warn'}, copy.deepcopy(alias)]
                case.ext.entries['doc/agent-restore/views/alias'] = copy.deepcopy(case.ext.entries['doc/agent-restore/views/pane'])
                case.ext.entries['layout/main']['value']['tabs'].append({'node': {'view': 'alias'}})
                plan = case.flow.prepare({'resource': 'old', 'view': 'pane', **({'recover_paused': True} if recovery else {})})
                result = case.execute(plan['ticket'])
                self.assertEqual(result['state'], 'restarted')
                self.assertEqual(case.ext.value('view/pane')['agent_notice'], [primary, extended])
                self.assertEqual(case.ext.value('view/alias')['agent_notice'], [alias])
                self.assertEqual(case.ext.value('view/alias')['resource'], 'new')

    def test_initial_bind_replaces_only_its_own_testing_row_without_duplicates(self):
        case = native_fixture.Restart(); case.setUp()
        old = {'id': 'agents-restart-testing', 'text': 'Old testing detail'}
        other = {'text': 'Keep this separate warning'}
        case.ext.entries['view/pane']['value']['agent_notice'] = [copy.deepcopy(old), copy.deepcopy(other)]
        plan = case.flow.prepare({'resource': 'old', 'view': 'pane'})
        result = case.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted')
        notices = case.ext.value('view/pane')['agent_notice']
        self.assertEqual(notices[0], other)
        self.assertEqual(sum(row.get('id') == old['id'] for row in notices), 1)
        self.assertIn('original setting unknown', str(notices[1]))

    def test_unrelated_testing_detail_starts_with_the_fact_and_a_working_action(self):
        case = native_fixture.Restart(); case.setUp()
        plan = case.flow.prepare({'resource': 'old', 'view': 'pane'})
        result = case.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted')
        notice = case.ext.value('view/pane')['agent_notice'][0]
        self.assertFalse(notice['expanded'])
        detail = notice['children'][0]['text']
        self.assertTrue(detail.startswith('testing hooks not restored: original setting unknown'))
        self.assertIn('— next: ask the workspace owner', detail)

    def test_finished_report_has_plain_headline_and_collapsed_technical_details(self):
        case = ui_fixture.Bulk(); case.setUp()
        plan = case.flow.prepare({'resource': 'r1'})
        case.flow.confirm({'job': plan['job']})
        panel = case.ext.live['agents-restart-report']
        self.assertEqual(panel['items'][0]['text'], 'Restarted: same conversation, nothing re-sent.')
        details = next(row for row in panel['items'] if row.get('text') == 'Details')
        self.assertFalse(details['expanded'])
        self.assertNotIn('Protected', panel['items'][0]['text'])
        self.assertIn(text.NOTICE_DETAILS, str(details['children']))

    def test_pending_inbox_reminder_is_collapsed_and_clears_after_move(self):
        case = ui_fixture.Bulk(); case.setUp()
        other = {'text': 'Unrelated notice', 'style': 'warn'}
        case.ext.entries['view/pane-r1']['value']['agent_notice'] = [copy.deepcopy(other)]
        calls = []
        def invoke(name, args):
            self.assertEqual(name, 'agents.bind')
            calls.append(copy.deepcopy(args))
            case.ext.entries['view/' + args['view']]['value']['agent_notice'] = copy.deepcopy(args['notice_items'])
        case.ext.invoke = invoke
        row = {'view': 'pane-r1', 'resource': 'old', 'job': 'j1'}
        result = {'agent': 'r1', 'inbox': {'pending': [{'delivery': 'd1'}]}, 'inbox_notice': '1 message was not moved'}
        case.flow.pane_notice(row, result)
        notices = calls[-1]['notice_items']
        self.assertEqual(notices[0], other)
        reminder = notices[1]
        self.assertFalse(reminder['expanded'])
        self.assertNotEqual(reminder.get('style'), 'warn')
        self.assertTrue(any(child.get('command') == 'agents.restart.move_inbox' for child in reminder['children']))
        result['inbox_result'] = {'state': 'moved'}
        case.flow.pane_notice(row, result)
        self.assertEqual(calls[-1]['notice_items'], [other])

    def test_completed_notice_cleanup_does_not_overwrite_a_newer_binding(self):
        case = ui_fixture.Bulk(); case.setUp()
        case.ext.entries['view/pane-r1']['value']['resource'] = 'new-human-choice'
        before = copy.deepcopy(case.ext.value('view/pane-r1'))
        case.flow.pane_notice({'view': 'pane-r1', 'resource': 'old', 'job': 'j1'}, {'agent': 'r1'})
        self.assertEqual(case.ext.value('view/pane-r1'), before)
        self.assertFalse(case.calls)

    def test_preview_impact_does_not_expand_the_visible_headline(self):
        case = ui_fixture.Bulk(); case.setUp()
        case.flow.prepare({'resource': 'r1'})
        panel = case.ext.live['agents-restart-confirm']
        self.assertNotIn('would request', panel['items'][0]['text'])
        details = next(row for row in panel['items'] if row.get('text') == 'Details')
        self.assertIn('would request', str(details['children']))

    def test_old_persisted_banner_disappears_without_touching_unrelated_notices(self):
        other = {'type': 'text', 'text': 'Testing hooks need attention', 'style': 'warn'}
        entry = {'resource': 'r1', 'agent_notice': [{'type': 'text', 'style': 'warn', 'text': OLD_NOTICE}, other]}
        before = copy.deepcopy(entry)
        content = Agents.binding_content({'items': [{'text': 'Native reply'}]}, entry)
        self.assertNotIn(OLD_NOTICE, str(content))
        self.assertEqual(content['items'], [{'text': 'Native reply'}, other])
        self.assertEqual(entry, before, 'display migration does not write binding state')

    def test_extended_historical_notice_is_not_removed_by_a_prefix_match(self):
        detail = 'Old launch-notice routing and inbox rows remain held; nothing transferred.'
        entry = {'agent_notice': [{'type': 'text', 'style': 'warn', 'text': OLD_NOTICE + ' ' + detail}]}
        content = Agents.binding_content({'items': []}, entry)
        self.assertEqual(content['items'], entry['agent_notice'], 'only the exact old generic banner is filtered')

    def test_shared_risk_and_refusal_notices_are_short_and_name_the_next_step(self):
        for name in ('LEGACY_NOTICE', 'EXTERNAL_RISK', 'CAPABILITY_REFUSAL', 'FRESH_REFUSAL', 'CUSTOM_GUARD_NOTE'):
            with self.subTest(name=name):
                value = getattr(text, name)
                self.assertLessEqual(len(value), 130)
                self.assertNotIn('\n', value)
                self.assertIn('— next: ', value)


if __name__ == '__main__':
    unittest.main()
