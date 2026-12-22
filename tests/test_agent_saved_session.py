import unittest
import agent_saved_session as saved
from vqro_ext import VqroError


def resource(state='stale', queued=None):
    return {'id':'r1','data':{'agent':{'native':{'saved_session':{
        'v':1,'source':'native.input_guard','state':state,'reason':'saved_records_not_loaded',
        'queued_before_change':0,'pending_at_observation':queued}}}}}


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

    def test_adapter_blocked_read_stays_dim_unconfirmed_not_a_native_cache_claim(self):
        value=resource('unconfirmed')
        fact=value['data']['agent']['native']['saved_session']
        fact.update(source='adapter.saved_session_guard', reason='saved_read_in_flight')
        row=saved.rows(value)[0]
        self.assertEqual(row['style'],'dim')
        self.assertIn('unconfirmed',row['text'])
        self.assertNotIn('changed',row['text'])
        self.assertNotIn('has not loaded',row['text'])
        with self.assertRaisesRegex(VqroError,'check unconfirmed'):
            saved.guard(value,'agent.send')
        fact['source']='unknown.future.source'
        self.assertIsNone(saved.fact(value))

    def test_current_pending_boolean_is_not_a_historical_count(self):
        text = str(saved.rows(resource(queued=False)))
        self.assertNotIn('0 messages were already queued',text)
        self.assertIn('unknown',text)
        self.assertIn('no queued messages at observation',text)
        self.assertIn('queued messages at observation',str(saved.rows(resource(queued=True))))
        self.assertEqual(saved.rows(resource('current')),[])


if __name__=='__main__':unittest.main()
