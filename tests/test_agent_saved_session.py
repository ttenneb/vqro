import unittest
import agent_saved_session as saved
from vqro_ext import VqroError


def resource(state='stale', queued=None):
    return {'id':'r1','data':{'agent':{'native':{'saved_session':{
        'v':1,'source':'native.input_guard','state':state,'reason':'saved_records_not_loaded',
        'queued_before_change':queued}}}}}


class SavedSessionPane(unittest.TestCase):
    def test_new_sends_refuse_but_readonly_restart_controls_are_available(self):
        for op in ('agent.send','agent.prompt','agent.steer','agent.follow_up'):
            with self.assertRaises(VqroError):
                saved.guard(resource(), op)
        for op in ('agent.receipt','agent.interrupt','agent.stop','agent.command'):
            saved.guard(resource(), op)
        saved.guard(resource('current'), 'agent.send')

    def test_dim_truthful_warning_single_primary_and_collapsed_limits(self):
        rows=saved.rows(resource())
        self.assertEqual(len(rows),1)
        row=rows[0]
        self.assertEqual(row['style'],'dim')
        self.assertFalse(row['expanded'])
        self.assertEqual(len(row['actions']),1)
        self.assertEqual(row['actions'][0]['command'],'agents.restart')
        text=str(row)
        self.assertNotIn('continued in another Pi',text)
        self.assertIn('unknown',text)
        self.assertIn('native context',text)
        self.assertIn('agents.reload_saved_history',text)
        self.assertIn('Quit',text)

    def test_zero_is_known_but_nonzero_count_is_not_invented(self):
        self.assertIn('0 messages were already queued in Pi',str(saved.rows(resource(queued=0))))
        self.assertIn('unknown',str(saved.rows(resource(queued=4))))
        self.assertEqual(saved.rows(resource('current')),[])


if __name__=='__main__':unittest.main()
