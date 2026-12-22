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

    def two_requesters(self):
        self.states.update(r1='waiting', r2='waiting')
        expected = {}
        self.scoped_attempts = []
        invoke = self.ext.invoke
        def scoped(name, args):
            self.scoped_attempts.append((name, dict(args)))
            caller = self.ext.caller()
            principal = (caller or {}).get('principal')
            if name == 'pi.restart.prepare':
                expected[args['resource']] = principal
            if name in ('pi.restart.inspect', 'pi.restart.authorize', 'pi.restart.cancel'):
                target = expected[args['ticket']]
                owner_cancel = name == 'pi.restart.cancel' and principal == 'owner'
                # Caller None is the real SDK's documented standing-worker
                # context. Its outgoing Core call is stamped extension:agents;
                # Pi independently consumes the existing protected intent.
                if caller is not None and principal != target and not owner_cancel:
                    raise VqroError('ticket belongs to another requester', 'forbidden')
            return invoke(name, args)
        self.ext.invoke = scoped
        jobs = {}
        # Only suppress pumping WHILE arranging two confirmed waiting jobs.
        # The test below exercises the real pump and real mutation/cancel path.
        with patch.object(self.flow, 'pump'):
            for principal, rid in (('owner', 'r1'), ('p:lead', 'r2')):
                self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), principal)
                prepared = self.flow.prepare({'resource': rid})
                self.flow.confirm({'job': prepared['job']})
                jobs[principal] = prepared['job']
        self.calls.clear()
        self.scoped_attempts.clear()
        return jobs

    def test_live_callback_never_inspects_cancels_or_blocks_other_requesters_wait(self):
        import copy
        for principal in ('owner', 'p:lead'):
            for in_callback in (False, True):  # async immediate pump still has live attribution
                with self.subTest(principal=principal, in_callback=in_callback):
                    self.setUp()
                    jobs = self.two_requesters()
                    other = 'p:lead' if principal == 'owner' else 'owner'
                    other_job = jobs[other]
                    other_rid = 'r2' if other == 'p:lead' else 'r1'
                    before = copy.deepcopy(self.flow.jobs[other_job])
                    reservation = self.flow.reservations[other_rid]
                    self.states.update(r1='ready', r2='ready')
                    self.ext.caller_record = dict.fromkeys(('actor', 'principal', 'initiator'), principal)
                    self.flow.pump(in_callback=in_callback)
                    self.assertEqual(self.flow.jobs[other_job], before)
                    self.assertEqual(self.flow.reservations[other_rid], reservation)
                    self.assertNotIn(other_rid, self.flow.blocked)
                    self.assertEqual(self.executed, ['r1' if principal == 'owner' else 'r2'])
                    self.assertFalse(any(args.get('ticket') == other_rid for name, args in self.scoped_attempts
                                         if name in ('pi.restart.inspect', 'pi.restart.cancel')))

    def test_standing_worker_continues_both_requesters_existing_exact_attempts(self):
        self.two_requesters()
        self.states.update(r1='ready', r2='ready')
        self.ext.caller_record = None  # actual SDK caller() outside a command, not borrowed owner
        self.flow.pump()
        self.assertEqual(self.executed, ['r1', 'r2'])
        self.assertFalse(self.flow.blocked)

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
