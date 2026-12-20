"""Human-approved legacy policies composed with actual Pi and admission services."""
import copy
import unittest
import test_pi_restart as base
from agent_restart import AgentRestarts
from vqro_ext import VqroError


class LegacyPi(unittest.TestCase):
    setUp=base.Restart.setUp
    launch=base.Restart.launch
    execute=base.Restart.execute

    def legacy(self):
        self.ext.epoch='fixture-core'; self.native['commands']=[]
        self.native['caps'].update({'agent.stop':{},'agent.settled':{'v':0}})
        self.source['provider_generation']=1; self.ext.providers['pi-native']['generation']=1
        self.agents=AgentRestarts(self.ext,asynchronous=False)
        invoke=self.ext.invoke
        def route(name,args):
            if name=='agents.restart.admission':
                before=self.ext.caller_record
                self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
                try:return self.agents.admission(args)
                finally:self.ext.caller_record=before
            return invoke(name,args)
        self.ext.invoke=route
        return self.flow.prepare({'resource':'old','view':'pane','allow_older':True,'allow_legacy':True})

    def test_live_bridge_publication_authorizes_one_stop_but_idle_snapshot_does_not(self):
        plan=self.legacy(); self.flow.arm({'ticket':plan['ticket']})
        self.assertEqual(self.flow.inspect({'ticket':plan['ticket']})['state'],'waiting')
        self.assertNotIn('old',self.agents.blocked)
        self.native['settled']={'seq':1,'run':'run1','session':base.SESSION,'state':'idle','native':'agent_settled','reason':'end_turn'}
        self.agents.event('resource',copy.deepcopy(self.source))
        self.assertIn('old',self.agents.blocked)
        self.assertEqual(self.flow.inspect({'ticket':plan['ticket']})['state'],'ready')
        result=self.execute(plan['ticket']); self.assertEqual(result['state'],'restarted')
        self.assertEqual(result['stop_actor'],'extension:agents')
        invokes=[args for method,args in self.ext.calls if method=='resource.invoke']
        self.assertEqual([args['op'] for args in invokes],['agent.stop'])
        journal=next(iter(self.operational.values()))['value']
        self.assertEqual(journal['stop_actor'],'extension:agents')
        self.assertEqual(journal['authorization']['kind'],'bridge_publication')
        self.assertEqual(journal['authorization']['settlement']['source'],'coalesced_bridge_publication')
        self.assertEqual(journal['authorization']['settlement']['seq'],1)
        with self.assertRaises(VqroError):self.execute(plan['ticket'])

    def test_human_confirmation_cannot_outlive_gap_reconnect_or_identity_change(self):
        for loss in ('missed','generation','identity','snapshot'):
            with self.subTest(loss=loss):
                self.setUp(); plan=self.legacy(); self.flow.arm({'ticket':plan['ticket']})
                self.flow.confirm_idle({'ticket':plan['ticket']})
                if loss=='generation':
                    self.ext.providers['pi-native']['generation']=2; self.agents.event('provider',{})
                elif loss=='identity':
                    row=copy.deepcopy(self.source); row['instance']='changed'; self.agents.event('resource',row)
                else:self.agents.event(loss,{})
                with self.assertRaises(VqroError):self.execute(plan['ticket'])
                self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))
                self.assertNotIn('old',self.agents.blocked)

    def test_loss_at_the_physical_dispatch_cut_aborts_both_authorities_without_stop(self):
        for human in (False,True):
            for loss in ('missed','generation_without_event','identity_without_event','queued_without_event'):
                with self.subTest(human=human,loss=loss):
                    self.setUp(); plan=self.legacy(); self.flow.arm({'ticket':plan['ticket']})
                    if human:self.flow.confirm_idle({'ticket':plan['ticket']})
                    else:
                        self.native['settled']={'seq':1,'run':'run1','session':base.SESSION,'state':'idle','native':'agent_settled'}
                        self.agents.event('resource',copy.deepcopy(self.source))
                    guarded=self.ext.guarded_call
                    def race(method,params,guard):
                        if loss=='missed':self.agents.event('missed',{})
                        elif loss=='generation_without_event':self.ext.providers['pi-native']['generation']=2
                        elif loss=='identity_without_event':self.source['instance']='other'
                        else:self.native['queue']=[{'pending':'native'}]
                        return guarded(method,params,guard)
                    self.ext.guarded_call=race
                    result=self.execute(plan['ticket'])
                    self.assertFalse(result.get('stop_requested'))
                    self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))
                    self.assertNotIn('old',self.agents.blocked)

    def test_direct_human_confirmation_arms_a_revocable_watch_too(self):
        plan=self.legacy(); self.flow.confirm_idle({'ticket':plan['ticket']})
        self.agents.event('missed',{})
        with self.assertRaises(VqroError):self.execute(plan['ticket'])
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_pi_only_fixed_stop_is_single_use_and_post_write_loss_keeps_uncertainty_fenced(self):
        plan=self.legacy(); self.flow.arm({'ticket':plan['ticket']})
        self.flow.confirm_idle({'ticket':plan['ticket']})
        args={'action':'stop','resource':'old','reservation':self.flow.tickets[plan['ticket']]['reservation']}
        with self.assertRaises(VqroError):self.agents.admission(args)  # actual owner is not managed Pi
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        with self.assertRaises(VqroError):self.agents.admission(dict(args,op='agent.send'))
        call=self.ext.call
        def uncertain(method,params):
            if method=='resource.invoke':
                self.ext.calls.append((method,copy.deepcopy(params)))
                self.assertEqual(params['op'],'agent.stop')
                self.assertEqual(set(params['args']),{'v','caps_rev','epoch','guard','covers'})
                self.assertEqual(params['args']['covers'],['foreground','queued'])
                self.agents.event('missed',{})
                self.assertIn('old',self.agents.blocked)
                return {'outcome':'indeterminate'}
            return call(method,params)
        self.ext.call=uncertain
        self.assertEqual(self.agents.admission(args)['outcome'],'indeterminate')
        with self.assertRaises(VqroError) as repeat:self.agents.admission(args)
        self.assertEqual(repeat.exception.data['outcome'],'indeterminate')
        self.assertIn('old',self.agents.blocked)
        self.assertEqual(sum(method=='resource.invoke' for method,_ in self.ext.calls),1)

    def test_cancellation_during_arm_releases_only_its_known_no_effect_watch(self):
        plan=self.legacy(); invoke=self.ext.invoke
        def cancel_after_arm(name,args):
            answer=invoke(name,args)
            if name=='agents.restart.admission' and args.get('action')=='arm':
                self.flow.cancel({'ticket':plan['ticket']})
            return answer
        self.ext.invoke=cancel_after_arm
        with self.assertRaises(VqroError):self.flow.arm({'ticket':plan['ticket']})
        self.assertNotIn('old',self.agents.reservations)
        self.assertNotIn('old',self.agents.blocked)
        self.native['settled']={'seq':1,'run':'run1','session':base.SESSION,'state':'idle','native':'agent_settled'}
        self.agents.event('resource',copy.deepcopy(self.source))
        self.assertNotIn('old',self.agents.blocked)
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_only_live_human_confirmation_is_recorded_not_bulk_or_worker_identity(self):
        plan=self.legacy(); self.flow.arm({'ticket':plan['ticket']})
        with self.assertRaises(VqroError):self.flow.restart({'ticket':plan['ticket'],'human_confirmed':True})
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:agents')
        with self.assertRaises(VqroError):self.flow.confirm_idle({'ticket':plan['ticket']})
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'owner')
        self.flow.confirm_idle({'ticket':plan['ticket']})
        self.assertIn('old',self.agents.blocked)
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:agents')
        result=self.execute(plan['ticket']); self.assertEqual(result['state'],'restarted')
        journal=next(iter(self.operational.values()))['value']; authority=journal['authorization']
        self.assertEqual(authority['kind'],'human_confirmation'); self.assertEqual(authority['principal'],'owner')
        self.assertEqual(authority['resource'],'old'); self.assertIs(type(authority['at_ms']),int)
        self.assertEqual(len([args for method,args in self.ext.calls if method=='resource.invoke']),1)


if __name__=='__main__':unittest.main()
