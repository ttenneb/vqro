"""Manual healthy-Pi account choice: only public fake facts and native launch."""
import copy
import json
import unittest
from unittest.mock import patch
import test_pi_restart as fixture
from agent_restart_text import compact_panel
from vqro_ext import VqroError


class ManualAccount(unittest.TestCase):
    def fixture(self):
        case = fixture.Restart()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.a = {'id':'a','label':'A','runtime':'pi','kind':'subscription','provider':'fake-provider','native_provider':'alias-a'}
        self.b = dict(self.a,id='b',label='B',native_provider='alias-b')
        rows = [self.a,self.b,dict(self.b,id='duplicate',label='Same B'),
                dict(self.b,id='other',provider='other-provider',native_provider='alias-other'),
                dict(self.b,id='api',kind='api_key',secret_ref='opaque-fixture-ref')]
        case.ext.entries['doc/settings/accounts'] = {'version':7,'value':{'accounts':rows}}
        case.ext.entries['doc/settings/accounts-policy'] = {'version':1,'value':{'blocked':'notify'}}
        case.native['account'] = {'id':'a','provider':'fake-provider','native_provider':'alias-a'}
        case.native['session']['model']['native']['provider'] = 'alias-a'
        case.record.update(account={'account':'a','ref':{'native_provider':'alias-a'},'revision':7},
                           session=copy.deepcopy(case.native['session']),model=copy.deepcopy(case.native['session']['model']))
        return case

    def prepare(self, case, **updates):
        return case.flow.prepare(dict(resource='old',view='pane',target_account='b',_account_revision=7,**updates))

    def test_healthy_preview_ignores_auto_policy_and_lists_only_distinct_same_provider_subscriptions(self):
        case=self.fixture()
        result=self.prepare(case)
        self.assertEqual(result['restart_account'], {'id':'b','label':'B'})
        self.assertEqual({row['value'] for row in result['account_choices']}, {'b'})
        self.assertEqual(result['current_model'], case.native['session']['model'])
        self.assertEqual(result['current_account'], 'a')
        self.assertFalse(case.operational)
        self.assertFalse(any(name=='resource.invoke' for name,_ in case.ext.calls))

    def test_target_revision_and_excluded_modes_fail_before_effects(self):
        for target,revision in [('normal',7),('api',7),('other',7),('a',7),('b',6)]:
            with self.subTest(target=target,revision=revision):
                case=self.fixture()
                with self.assertRaises(VqroError):
                    case.flow.prepare({'resource':'old','view':'pane','target_account':target,'_account_revision':revision})
                self.assertFalse(case.operational)
                self.assertFalse(any(name=='resource.invoke' for name,_ in case.ext.calls))

    def test_account_choice_never_overrides_unverifiable_source(self):
        case=self.fixture();case.native['account']['id']='not-registered'
        with self.assertRaises(VqroError) as caught:self.prepare(case)
        self.assertEqual(caught.exception.data['restart_reason'],'account_changed')
        self.assertFalse(case.operational)

    def test_manual_switch_requires_native_guard_and_known_api(self):
        for change in ('guard','api','busy'):
            with self.subTest(change=change):
                case=self.fixture()
                if change=='guard':case.native['commands']=[{'name':'get_state'}]
                elif change=='api':case.native['session']['model']['native'].pop('api')
                else:case.native['state']='running'
                with self.assertRaises(VqroError):self.prepare(case,allow_older=True)
                self.assertFalse(case.operational)

    def test_account_b_is_frozen_in_owner_claim_and_exact_successor_record(self):
        case=self.fixture();prepared=self.prepare(case)
        original=case.launch
        def launch(ext,params,**kwargs):
            answer=original(ext,params,**kwargs)
            native=ext.resources['new']['data']['agent']
            native['account']={'id':'b','provider':'fake-provider','native_provider':'alias-b'}
            native['session']['model']['native']['provider']='alias-b'
            return answer
        with patch('pi_restart.launch',side_effect=launch):result=case.flow.restart({'ticket':prepared['ticket']})
        self.assertEqual(result['state'],'restarted',result)
        params=next(args for name,args in case.ext.calls if name=='fake.launch')
        self.assertEqual(json.loads(params['env']['VQRO_PI_ACCOUNT'])['id'],'b')
        self.assertEqual(params['argv'][params['argv'].index('--thinking')+1],'high')
        saved=case.ext.entries['doc/agent-restore/views/pane']['value']
        self.assertEqual(saved['account']['account'],'b')
        self.assertEqual(saved['model']['native']['provider'],'alias-b')
        self.assertTrue(saved['resume_current_model'])
        value=next(iter(case.operational.values()))['value']
        self.assertEqual(value['purpose'],'manual_account')
        self.assertEqual(value['effective_account']['account'],'b')
        self.assertEqual(value['source']['account']['id'],'a')
        self.assertEqual(value['expected_model']['native']['provider'],'alias-b')

    def test_ordinary_same_account_readback_is_not_relaxed(self):
        case=self.fixture();prepared=case.prepare()
        original=case.launch
        def wrong(ext,params,**kwargs):
            answer=original(ext,params,**kwargs)
            ext.resources['new']['data']['agent']['account']['id']='b'
            return answer
        with patch('pi_restart.launch',side_effect=wrong):result=case.flow.restart({'ticket':prepared['ticket']})
        self.assertFalse(result.get('bound'));self.assertFalse(result.get('resumed'))

    def test_popup_has_selector_one_named_account_button_and_collapsed_details(self):
        row={'resource':'old','state':'waiting','path':'native guarded','current_model':{'id':'custom','effort':'high'},
             'restart_account':{'id':'b','label':'B'},'account_choices':[{'label':'B','value':'b'}],'account_revision':7}
        job={'job':'selection-b','agents':[row]}
        panel=compact_panel(job,[{'text':'Confirm','command':'agents.restart.confirm','args':{'job':'selection-b'}}],confirmation=True)
        selects=[item for item in panel['items'] if item.get('type')=='select']
        self.assertEqual(len(selects),1)
        buttons=[item for item in panel['items'] if item.get('command') and item.get('type')!='select']
        self.assertEqual(len(buttons),1)
        self.assertEqual(buttons[0]['text'],'Restart with account B')
        self.assertFalse(next(item for item in panel['items'] if item.get('text')=='Details')['expanded'])
        self.assertNotIn('normal',[option['value'] for option in selects[0]['options']])
