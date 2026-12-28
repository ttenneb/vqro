import unittest
import agent_saved_session as saved
from vqro_ext import VqroError


def resource(state='stale', queued=None):
    return {'id':'r1','name':'Helper','data':{'agent':{'native':{'saved_session':{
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

    def test_loud_truthful_warning_single_primary_and_collapsed_limits(self):
        rows=saved.rows(resource())
        self.assertEqual(len(rows),1)
        row=rows[0]
        self.assertEqual(row['style'],'warn')
        self.assertEqual(row['pin'],'bottom')
        self.assertTrue(row['wrap'])
        self.assertEqual(row['text'], "Can't send to Helper: its saved conversation changed — next: restart safely; the conversation is kept")
        self.assertEqual(row['actions'][0]['text'], 'Restart safely')
        self.assertFalse(row['expanded'])
        self.assertEqual(len(row['actions']),1)
        self.assertEqual(row['actions'][0]['command'],'agents.restart')
        text=str(row)
        self.assertNotIn('continued in another Pi',text)
        self.assertIn('unknown',text)
        self.assertIn('native context',text)
        self.assertIn('agents.reload_saved_history',text)
        self.assertIn('Quit',text)

    def test_adapter_checking_has_no_fence_line_and_does_not_claim_a_change(self):
        value=resource('pending')
        fact=value['data']['agent']['native']['saved_session']
        fact.update(source='adapter.saved_session_guard', reason='saved_read_in_flight')
        self.assertEqual(saved.rows(value), [])
        saved.guard(value,'agent.send')  # Native admission still requires a current observation.
        fact['source']='unknown.future.source'
        self.assertIsNone(saved.fact(value))

    def test_legacy_latched_unavailable_check_does_not_claim_positive_change(self):
        value=resource('unconfirmed')
        value['data']['agent']['native']['saved_session']['reason']='observation_budget'
        row=saved.rows(value)[0]
        self.assertIn("couldn't be checked", row['text'])
        self.assertNotIn('changed', row['text'])
        with self.assertRaisesRegex(VqroError, "couldn't be checked"):
            saved.guard(value, 'agent.send')

    def test_transient_native_status_has_no_warning(self):
        for reason in ('observation_budget','file_racing','saved_observation_unavailable'):
            value=resource('pending')
            value['data']['agent']['native']['saved_session']['reason']=reason
            self.assertEqual(saved.rows(value), [])

    def test_refused_send_uses_plain_final_copy(self):
        with self.assertRaisesRegex(VqroError, 'Not sent: the saved conversation changed — next: restart safely; the conversation is kept'):
            saved.guard(resource(), 'agent.send')

    def test_current_pending_boolean_is_not_a_historical_count(self):
        text = str(saved.rows(resource(queued=False)))
        self.assertNotIn('0 messages were already queued',text)
        self.assertIn('unknown',text)
        self.assertIn('no queued messages at observation',text)
        self.assertIn('queued messages at observation',str(saved.rows(resource(queued=True))))
        self.assertEqual(saved.rows(resource('current')),[])


if __name__=='__main__':unittest.main()
