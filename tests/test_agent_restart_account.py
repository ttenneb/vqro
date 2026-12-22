"""Account selection is a new explicit preview, never a hidden retargeted confirmation."""
import unittest
import test_agent_restart as fixture
from vqro_ext import VqroError


class AccountPopup(unittest.TestCase):
    def setUp(self):
        self.f=fixture.Bulk();self.f.setUp();invoke=self.f.ext.invoke
        self.uncertain_cancel=False
        def current(name,args):
            if name=='pi.restart.cancel' and self.uncertain_cancel:raise VqroError('cancel ACK lost','indeterminate')
            reply=invoke(name,args)
            if name=='pi.restart.prepare':
                reply.update(path='native guarded',current_model={'id':'custom','effort':'high'},
                             account_choices=[{'label':'B','value':'b'}],account_revision=7)
                if args.get('target_account'):reply['restart_account']={'id':args['target_account'],'label':'B'}
            return reply
        self.f.ext.invoke=current

    def test_select_replaces_unstarted_job_and_stale_button_cannot_confirm_b(self):
        first=self.f.flow.prepare({'resource':'r1'})
        second=self.f.flow.select_account({'job':first['job'],'value':'b','_account_revision':7})
        self.assertNotEqual(first['job'],second['job'])
        self.assertEqual(self.f.executed,[])
        with self.assertRaises(VqroError):self.f.flow.confirm({'job':first['job']})
        prepared=[args for name,args in self.f.calls if name=='pi.restart.prepare']
        self.assertEqual(prepared[-1]['target_account'],'b')
        self.assertEqual(prepared[-1]['_account_revision'],7)
        popup=self.f.ext.live['agents-restart-confirm']
        buttons=[row for row in popup['items'] if row.get('command') and row.get('type')!='select']
        self.assertEqual(len(buttons),2)
        self.assertEqual(buttons[0]['command'],'agents.restart.cancel')
        self.assertEqual(second['client']['popup']['reveal'], buttons[0]['id'])
        self.assertEqual(buttons[1]['command'],'agents.restart.confirm')
        self.assertEqual(buttons[1]['text'],'Restart with account B')
        self.f.flow.confirm({'job':second['job']})
        self.assertEqual(self.f.executed,['r1'])

    def test_bulk_with_one_agent_still_does_not_offer_account_selection(self):
        self.f.ext.resources={key:value for key,value in self.f.ext.resources.items() if key=='r1'}
        self.f.flow.prepare({})
        self.assertFalse(any(row.get('type')=='select' for row in self.f.ext.live['agents-restart-confirm']['items']))

    def test_unknown_cancel_cannot_prepare_another_target(self):
        first=self.f.flow.prepare({'resource':'r1'});self.uncertain_cancel=True
        with self.assertRaises(VqroError):self.f.flow.select_account({'job':first['job'],'value':'b','_account_revision':7})
        self.assertEqual(sum(name=='pi.restart.prepare' for name,_ in self.f.calls),1)
        self.assertEqual(self.f.executed,[])

    def test_unknown_selection_revision_and_bulk_target_are_refused(self):
        first=self.f.flow.prepare({'resource':'r1'})
        for value,revision in [('b',6),('normal',7),('unlisted',7)]:
            with self.subTest(value=value),self.assertRaises(VqroError):
                self.f.flow.select_account({'job':first['job'],'value':value,'_account_revision':revision})
        with self.assertRaises(VqroError):self.f.flow.prepare({'target_account':'b','_account_revision':7})
        self.assertEqual(self.f.executed,[])
