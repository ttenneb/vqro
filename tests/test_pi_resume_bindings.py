"""Public account continuation presenter; no native process or model calls."""
import copy
import unittest
from unittest.mock import patch
import test_pi_resume_consumption as consumption
from account_credentials import fact
import test_accounts_pi as pi_fixture
from agent_restart import AgentRestarts
from pi import Pi
from vqro_ext import VqroError


class ResumeBindings(unittest.TestCase):
    def fixture(self, automatic=False, dispatch=True, testing=None, global_on=False):
        core,journal,frontend,token=consumption.ResumeConsumption().fixture(automatic=automatic)
        source=core.resources['r1']
        source.update(available=True);source.pop('exit');source['data']['agent']['lifecycle']='live'
        for view in ('selected','alias'):
            core.entries['view/'+view]={'version':1,'value':{'owner':'agents','kind':'panel','resource':'r1','title':view}}
            core.entries['doc/agent-restore/views/'+view]={'version':1,'value':{'runtime':'pi','resource':'r1','host':'terminal-1','title':view}}
        core.entries['extension/test-unit'] = {'version': 1, 'value': {'enabled': global_on}}
        if testing is not None:
            for view in ('selected', 'alias'):
                core.entries['doc/agent-restore/views/' + view]['value']['testing_enabled'] = testing
        core.entries['layout/main']={'version':1,'value':{'tabs':[
            {'title':view,'node':{'view':view}} for view in ('selected','alias')]}}
        if dispatch:
            frontend.claim_resume({'_claim':token});frontend.dispatch_resume({'_claim':token})
        source.update(available=False,exit={'code':0,'success':True});source['data']['agent']['lifecycle']='ended'
        return core,journal,frontend,token

    def native(self,core,source):
        new=copy.deepcopy(source);new.update(id='new',host='new-host',provider='new-runtime',available=True)
        new.pop('exit');native=new['data']['agent'];native.update(epoch='new-epoch',lifecycle='live',completion=None)
        setup=pi_fixture.PiPrepare();setup.setUp();native['account']=fact(setup.b)
        native['session']['model']['native']['provider']='alias-b'
        core.resources['new']=new
        core.providers['new-runtime']={'role':'runtime','host':'new-host','capabilities':{'agent.command':{}}}
        core.resources['new-host']={'id':'new-host','provider':'mux','kind':'terminal'}
        return new

    def launch(self,core,**kwargs):
        kwargs['before_spawn']()
        self.native(core,core.resources['r1'])
        shown=kwargs['show_agent']('new')
        return dict(outcome='observed',agent='new',host='new-host',**kwargs['setup_fields'](),client=(shown or {}).get('client',{}))

    def run_resume(self,core,frontend,token):
        with patch('pi.launch',side_effect=lambda _ext,_params,**kw:self.launch(core,**kw)) as launch:
            answer=frontend.resume({'_claim':token})
        self.assertEqual(launch.call_count,1)
        return answer

    def test_error_continuation_rebinds_selected_and_alias_in_one_transaction(self):
        core,journal,frontend,token=self.fixture()
        answer=self.run_resume(core,frontend,token)
        self.assertTrue(answer['bound'])
        for view in ('selected','alias'):
            self.assertEqual(core.value('view/'+view)['resource'],'new')
            self.assertEqual(core.value('doc/agent-restore/views/'+view)['account']['account'],'b')
        batches=[ops for ops in core.transactions if any(op['key']=='view/selected' for op in ops)]
        self.assertEqual(len(batches),1)
        self.assertIn('view/alias',{op['key'] for op in batches[0]})
        self.assertFalse(any(name=='agents.show' for name,_ in core.calls))

    def test_account_switch_never_injects_testing_and_keeps_the_saved_selection(self):
        note = 'Testing hooks are not restored on an account switch'
        for on, saved in ((on, saved) for on in (True, False) for saved in (True, False, None)):
            with self.subTest(global_on=on, saved=saved):
                core, journal, frontend, token = self.fixture(testing=saved, global_on=on)
                with patch('pi.launch', side_effect=lambda _ext, _params, **kw: self.launch(core, **kw)) as launch:
                    frontend.resume({'_claim': token})
                params = launch.call_args.args[1]
                self.assertNotIn('--testing-plugin', params['argv'])
                self.assertFalse(any(key.startswith('VQRO_TESTING_') for key in params['env']))
                for view in ('selected', 'alias'):
                    record = core.value('doc/agent-restore/views/' + view)
                    self.assertEqual(record.get('testing_enabled'), saved)
                    self.assertEqual('testing_enabled' in record, saved is not None)
                    notices = core.value('view/' + view).get('agent_notice', [])
                    self.assertEqual(any(note in row.get('text', '') for row in notices), on and saved is True)

    def test_stale_alias_refuses_whole_set(self):
        core,journal,frontend,token=self.fixture()
        core.entries['view/alias']['version']+=1
        with patch('pi.launch') as launch,self.assertRaises(VqroError):frontend.resume({'_claim':token})
        launch.assert_not_called()
        self.assertEqual(core.value('view/selected')['resource'],'r1')

    def test_changed_alias_after_claim_refuses_dispatch_before_stop(self):
        core,journal,frontend,token=self.fixture(dispatch=False)
        source=core.resources['r1'];source.update(available=True);source.pop('exit');source['data']['agent']['lifecycle']='live'
        frontend.claim_resume({'_claim':token})
        core.entries['view/alias']['version']+=1
        with self.assertRaises(VqroError):frontend.dispatch_resume({'_claim':token})
        self.assertFalse(any(name=='resource.invoke' for name,_ in core.calls))

    def test_layout_cleanup_and_read_only_layout_fences_are_whole_set(self):
        for conflict in (False,True):
            with self.subTest(conflict=conflict):
                core,journal,frontend,token=self.fixture()
                core.entries['layout/dirty']={'version':1,'value':{'tabs':[
                    {'title':'Old','state':'ended','node':{'view':'selected'}},
                    {'title':'Unrelated','state':'gone','node':{'view':'unrelated'}}],'active':0}}
                core.entries['layout/clean']={'version':2,'value':{'view':'alias'}}
                apply=core.apply
                def cut(ops,note,**kw):
                    if conflict and any(op['key']=='view/selected' for op in ops):
                        self.assertIn({'key':'layout/clean','expect':2},kw['preconditions'])
                        core.entries['layout/clean']['version']+=1
                    return apply(ops,note,**kw)
                core.apply=cut
                if conflict:
                    with self.assertRaises(VqroError):self.run_resume(core,frontend,token)
                    self.assertEqual(core.value('view/alias')['resource'],'r1')
                    self.assertEqual(core.value('view/selected')['resource'],'r1')
                else:
                    self.run_resume(core,frontend,token)
                    tabs=core.value('layout/dirty')['tabs']
                    self.assertNotIn('state',tabs[0]);self.assertEqual(tabs[1]['state'],'gone')
                    for view in ('selected','alias'):
                        self.assertEqual(core.value('doc/agent-restore/views/'+view)['title'],view)

    def test_late_alias_disclosed_and_status_clears_only_when_removed(self):
        core,journal,frontend,token=self.fixture();apply=core.apply
        def late(ops,note,**kw):
            result=apply(ops,note,**kw)
            if any(op['key']=='view/selected' and op['value'].get('resource')=='new' for op in ops):
                core.entries['view/late']={'version':1,'value':{'owner':'agents','kind':'panel','resource':'r1'}}
                core.entries['layout/late']={'version':1,'value':{'view':'late'}}
            return result
        core.apply=late
        answer=self.run_resume(core,frontend,token)
        self.assertFalse(answer['bound']);self.assertEqual(answer['remaining_views'],['late'])
        core.live.pop('agent-resume-bindings')
        Pi(core)  # reconstruct discovery from the protected journal after launcher loss
        flow=AgentRestarts(core,asynchronous=False)
        self.assertEqual(flow.pane_warning('new')[0]['short'],'1 stale pane')
        core.entries.pop('view/late')
        self.assertEqual(flow.pane_warning('new'),[])

    def test_lost_write_reply_recovery_reads_all_proofs_never_writes_or_launches(self):
        core,journal,frontend,token=self.fixture();apply=core.apply
        def lost(ops,note,**kw):
            result=apply(ops,note,**kw)
            if any(op['key']=='view/selected' and op['value'].get('resource')=='new' for op in ops):
                raise VqroError('lost workspace reply','disconnected')
            return result
        core.apply=lost
        answer=self.run_resume(core,frontend,token)
        core.caller_record={'actor':'owner','principal':'owner','initiator':'owner'}
        replacement=Pi(core)
        before=copy.deepcopy(core.transactions)
        with patch('pi.launch') as launch:
            result=replacement.resume_presentations.finish({'attempt':answer['binding_attempt']})
        self.assertTrue(result['bound']);self.assertEqual(core.transactions,before)
        launch.assert_not_called()
        core.entries['view/alias']['value']['resource']='r1'
        result=replacement.resume_presentations.finish({'attempt':answer['binding_attempt']})
        self.assertFalse(result['bound']);self.assertEqual(result['remaining_views'],['alias'])

    def test_unknown_presentation_claim_reply_never_dispatches_binding(self):
        core,journal,frontend,token=self.fixture();call=core.call
        def lost(method,params=None):
            answer=call(method,params)
            if method=='operational.apply' and params.get('domain')=='pi-restart' and params['ops'][0]['value'].get('binding_attempted'):
                raise VqroError('lost presentation claim reply','disconnected')
            return answer
        core.call=lost
        with self.assertRaises(VqroError):self.run_resume(core,frontend,token)
        self.assertEqual(core.value('view/selected')['resource'],'r1')
        core.call=call;core.caller_record={'actor':'owner','principal':'owner','initiator':'owner'}
        key=next(iter(core.physical_entries));before=copy.deepcopy(core.transactions)
        result=frontend.resume_presentations.finish({'attempt':key})
        self.assertFalse(result['bound']);self.assertEqual(core.transactions,before)

    def test_public_error_callback_auto_and_offer_rebind_without_replaying_input(self):
        from accounts_pi import PiCutover
        for automatic in (True,False):
            with self.subTest(automatic=automatic):
                core,journal,frontend,token=self.fixture(automatic=automatic,dispatch=False)
                source=core.resources['r1'];source.update(available=True);source.pop('exit')
                source['data']['agent']['lifecycle']='live'
                call,invoke=core.call,core.invoke;stops=[]
                def public_call(method,params=None):
                    if method=='resource.invoke' and params.get('op')=='agent.command':
                        stops.append(copy.deepcopy(params));source.update(available=False,exit={'code':0,'success':True})
                        source['data']['agent']['lifecycle']='ended'
                        return {'outcome':'accepted'}
                    return call(method,params)
                def public_invoke(name,args=None):
                    return frontend.resume(args) if name=='pi.resume' else invoke(name,args)
                core.call,core.invoke=public_call,public_invoke
                setup=pi_fixture.PiPrepare();setup.setUp()
                with patch('pi.launch',side_effect=lambda _ext,_params,**kw:self.launch(core,**kw)) as launch:
                    answer=PiCutover(core).restart(dict(setup.args(automatic),_claim=token))
                self.assertTrue(answer['bound']);self.assertEqual(len(stops),1);self.assertEqual(launch.call_count,1)
                self.assertTrue(answer['affected'][0]['session_confirmed'])
                self.assertEqual(core.value('view/alias')['resource'],'new')
                self.assertFalse(any(name=='resource.invoke' and p.get('op')=='agent.send' for name,p in core.calls))

    def test_presentation_rechecks_native_successor_before_binding(self):
        for field in ('principal','account','model','history','epoch','session'):
            with self.subTest(field=field):
                core,journal,frontend,token=self.fixture()
                original=self.native
                def changed(core,source):
                    new=original(core,source);native=new['data']['agent']
                    if field=='principal':native['tool_principal']='p:someone-else'
                    if field=='account':native['account']['id']='a'
                    if field=='model':native['session']['model']['effort']='low'
                    if field=='history':native['session']['native']['file']='/different/history.jsonl'
                    if field=='epoch':native['epoch']='epoch-1'
                    if field=='session':native['session']['id']='other-session'
                    return new
                with patch.object(self,'native',side_effect=changed),self.assertRaises(VqroError):
                    self.run_resume(core,frontend,token)
                self.assertEqual(core.value('view/selected')['resource'],'r1')
                self.assertFalse(next(iter(core.physical_entries.values()))['value'].get('binding_attempted'))

    def test_finish_is_owner_only_and_whole_set_readback_cannot_repair(self):
        core,journal,frontend,token=self.fixture();answer=self.run_resume(core,frontend,token)
        core.caller_record={'actor':'extension:accounts','principal':'extension:accounts','initiator':'extension:accounts'}
        result=frontend.resume_presentations.finish({'attempt':answer['binding_attempt']})
        self.assertFalse(result['available'])
        self.assertEqual(core.live['pi-resume-presentation-details']['items'][0]['text'],
                         'Details are no longer available. Use Restart to reconnect the remaining panes.')
        core.caller_record={'actor':'owner','principal':'owner','initiator':'owner'}
        core.entries['doc/agent-restore/views/alias']['value']['account']['account']='a'
        before=copy.deepcopy(core.transactions)
        result=frontend.resume_presentations.finish({'attempt':answer['binding_attempt']})
        self.assertFalse(result['bound']);self.assertEqual(core.transactions,before)

    def test_details_wording_bound_one_two_remaining_and_unavailable(self):
        core,journal,frontend,token=self.fixture();answer=self.run_resume(core,frontend,token)
        core.caller_record={'actor':'owner','principal':'owner','initiator':'owner'}
        frontend.resume_presentations.finish({'attempt':answer['binding_attempt']})
        self.assertEqual(core.live['pi-resume-presentation-details']['items'][0]['text'],
                         'All its panes now show the resumed agent.')
        for names in (['selected'],['alias','selected']):
            for view in names:core.entries['view/'+view]['value']['resource']='r1'
            result=frontend.resume_presentations.finish({'attempt':answer['binding_attempt']})
            self.assertFalse(result['bound'])
            items=core.live['pi-resume-presentation-details']['items']
            self.assertEqual(items[1]['text'],'Panes still showing the old agent: ' + ', '.join(names))
        core.epoch='another-core'
        result=frontend.resume_presentations.finish({'attempt':answer['binding_attempt']})
        self.assertFalse(result['available'])
        self.assertEqual(len(core.live['pi-resume-presentation-details']['items']),1)

    def test_alias_publication_hold_and_missing_restore_record_are_preserved(self):
        core,journal,frontend,token=self.fixture(dispatch=False)
        core.entries['view/alias']['value']['publication_paused']=True
        core.entries.pop('doc/agent-restore/views/alias')
        source=core.resources['r1'];source.update(available=True);source.pop('exit');source['data']['agent']['lifecycle']='live'
        frontend.claim_resume({'_claim':token});frontend.dispatch_resume({'_claim':token})
        source.update(available=False,exit={'code':0,'success':True});source['data']['agent']['lifecycle']='ended'
        self.run_resume(core,frontend,token)
        self.assertTrue(core.value('view/alias')['publication_paused'])
        self.assertNotIn('doc/agent-restore/views/alias',core.entries)

    def test_hidden_canonical_pruned_after_spawn_is_not_a_binding_or_metadata_source(self):
        core,journal,frontend,token=self.fixture(dispatch=False)
        core.entries['view/agents-r1']=copy.deepcopy(core.entries['view/selected'])
        hidden=copy.deepcopy(core.entries['doc/agent-restore/views/selected'])
        hidden['value'].update(configuration='unverified-hidden',testing_enabled=True)
        core.entries['doc/agent-restore/views/agents-r1']=hidden
        source=core.resources['r1'];source.update(available=True);source.pop('exit');source['data']['agent']['lifecycle']='live'
        frontend.claim_resume({'_claim':token});frontend.dispatch_resume({'_claim':token})
        self.assertEqual(set(next(iter(core.physical_entries.values()))['value']['bindings']),{'selected','alias'})
        source.update(available=False,exit={'code':0,'success':True});source['data']['agent']['lifecycle']='ended'
        native=self.native
        def pruned(core,source):
            result=native(core,source);core.entries.pop('view/agents-r1')
            return result
        with patch.object(self,'native',side_effect=pruned):answer=self.run_resume(core,frontend,token)
        self.assertTrue(answer['bound'],answer)
        for view in ('selected','alias'):
            saved=core.value('doc/agent-restore/views/'+view)
            self.assertNotEqual(saved['configuration'],'unverified-hidden')
            self.assertNotIn('testing_enabled',saved)
        self.assertEqual(core.value('doc/agent-restore/views/agents-r1'),hidden['value'])
        self.assertNotIn('view/agents-r1',core.entries)

    def test_manual_choice_parity_control(self):
        import test_pi_restart_manual_account as manual
        manual.ManualAccount().test_account_b_is_frozen_in_owner_claim_and_exact_successor_record()


if __name__=='__main__':unittest.main()
