"""Agents-side requester scope and owner-only continuation; native authorization tested separately."""
import unittest
from unittest.mock import patch
import test_agent_restart as existing
from vqro_ext import VqroError


class AgentLauncherRestart(unittest.TestCase):
    execute = existing.Bulk.execute

    def setUp(self):
        existing.Bulk.setUp(self)
        self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'p:lead')

    def test_launcher_can_confirm_its_request_without_becoming_owner(self):
        prepared = self.flow.prepare({'resource': 'r1'})
        answer = self.flow.confirm({'job': prepared['job']})
        self.assertEqual(self.executed, ['r1'])
        self.assertEqual(answer['agents'][0]['state'], 'restarted')
        self.assertEqual(self.flow.jobs[prepared['job']]['requester'], 'p:lead')

    def test_other_principal_cannot_confirm_cancel_or_read_copied_job(self):
        prepared = self.flow.prepare({'resource': 'r1'})
        self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'p:other')
        for method in (self.flow.confirm, self.flow.cancel, self.flow.report):
            with self.subTest(method=method.__name__), self.assertRaises(VqroError):
                method({'job': prepared['job']})
        self.assertFalse(self.executed)

    def test_live_launcher_callback_cannot_implicitly_move_inbox_or_configuration(self):
        row = {'resource': 'r1', 'requester': 'p:lead', 'in_callback': True}
        result = {'agent': 'new'}
        with patch('agent_restart_inbox.pending', return_value=[]), \
                patch('agent_restart_inbox.finish') as finish, \
                patch.object(self.flow, 'pane_notice'):
            answer = self.flow.after_resume(row, result, {})
        finish.assert_not_called()
        self.assertNotIn('inbox_result', answer)

    def test_owner_cannot_upgrade_launcher_waiting_scope_to_human_idle(self):
        prepared = self.flow.prepare({'resource': 'r2'})
        self.flow.confirm({'job': prepared['job']})
        row = self.flow.jobs[prepared['job']]['agents'][0]
        row['human_available'] = True
        self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), 'owner')
        with self.assertRaises(VqroError):
            self.flow.confirm_idle({'job': prepared['job'], 'resource': 'r2'})
        self.assertFalse(self.executed)


if __name__ == '__main__':
    unittest.main()
