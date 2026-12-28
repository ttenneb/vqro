"""relay-154: clean only complete, historically generated display banners."""
import copy
import unittest
from unittest.mock import patch

import agent_restart_text as text
from agents import Agents
import pi_testing
import test_pi_restart as native_fixture
import test_agent_restart as ui_fixture

HELD = ' Old launch-notice routing and inbox rows remain held; nothing transferred.'
TESTING = (
    'Testing is off; hooks not restored',
    'Testing was off when this launch was prepared; restart to load testing hooks.',
    'testing hooks not restored: original setting unknown',
)


class HistoricalBanner(unittest.TestCase):
    def test_known_restore_notice_spellings_match_actual_producer(self):
        with patch('pi_testing.testing_enabled', return_value=False):
            self.assertEqual(pi_testing.restore_notice(None, {}, {'argv': []}), TESTING[0])
        with patch('pi_testing.testing_enabled', return_value=True):
            self.assertEqual(pi_testing.restore_notice(None, {'testing_enabled': True}, {'argv': []}, prepared_testing=False), TESTING[1])
            self.assertEqual(pi_testing.restore_notice(None, {}), TESTING[2])

    def test_complete_historical_forms_disappear_from_display_and_successor(self):
        # The old writer appended '.' even when restore_notice already had one.
        forms = [text._OLD_PANE_NOTICE, text._OLD_PANE_NOTICE + HELD]
        forms += [text._OLD_PANE_NOTICE + ' ' + testing + '.' + ending
                  for testing in TESTING for ending in ('', HELD)]
        for composite in forms:
            with self.subTest(composite=composite):
                other = {'type': 'text', 'style': 'warn', 'text': 'Keep this warning'}
                entry = {'resource': 'r1', 'agent_notice': [
                    {'type': 'text', 'style': 'warn', 'text': composite}, other]}
                before = copy.deepcopy(entry)
                displayed = Agents.binding_content({'items': [{'text': 'Native reply'}]}, entry)
                self.assertNotIn(text._OLD_PANE_NOTICE, str(displayed))
                self.assertIn(other, displayed['items'])
                self.assertEqual(text.successor_notices(entry['agent_notice']), [other])
                self.assertEqual(entry, before, 'display cleanup is not a workspace mutation')

    def test_unknown_extensions_and_near_matches_remain_exactly_unchanged(self):
        live = text._OLD_PANE_NOTICE + ' ' + TESTING[0] + '.' + HELD
        values = [live + ' Extra fact.', live + ' ', live[:-1],
                  text._OLD_PANE_NOTICE + ' Unknown fact.',
                  text._OLD_PANE_NOTICE + HELD + ' ' + TESTING[0] + '.',
                  text._OLD_PANE_NOTICE + ' ' + TESTING[1],
                  text._OLD_PANE_NOTICE + ' ' + TESTING[0] + '. ' + TESTING[2] + '.',
                  'Prefix ' + live, TESTING[0] + '.', HELD, None]
        for value in values:
            with self.subTest(value=value):
                notices = [{'type': 'text', 'text': value, 'style': 'warn', 'id': 'unrelated'}]
                self.assertEqual(text.pane_notices(notices), notices)
                self.assertEqual(text.successor_notices(notices), notices)

    def test_view_entry_change_triggers_existing_agents_republish_path(self):
        case = ui_fixture.Bulk(); case.setUp()
        policy = Agents(case.ext)
        policy.conversations = {'r1': object()}
        with patch.object(policy, 'refresh'), patch.object(policy, 'publish_panels') as redraw:
            policy.event('entries', {'changes': [{'key': 'view/restored-fixture', 'version': 2}]})
        redraw.assert_called_once_with([case.ext.resources['r1']])

    def test_current_recovery_writes_no_composite_to_any_pane(self):
        for testing in TESTING:
            with self.subTest(testing=testing):
                case = native_fixture.Restart(); case.setUp()
                self.addCleanup(case.doCleanups)
                case.paused_restore()
                with patch('pi_testing.restore_notice', return_value=testing):
                    plan = case.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
                    result = case.execute(plan['ticket'])
                self.assertEqual(result['state'], 'restarted')
                for key, row in case.ext.entries.items():
                    if key.startswith('view/'):
                        self.assertNotIn(text._OLD_PANE_NOTICE, str(row['value'].get('agent_notice', [])))
                self.assertNotIn(text._OLD_PANE_NOTICE, result['notice'])


if __name__ == '__main__':
    unittest.main()
