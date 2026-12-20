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
        invokes=[args for method,args in self.ext.calls if method=='resource.invoke']
        self.assertEqual([args['op'] for args in invokes],['agent.stop'])
        journal=next(iter(self.operational.values()))['value']
        self.assertEqual(journal['authorization']['kind'],'bridge_publication')
        self.assertEqual(journal['authorization']['settlement']['source'],'coalesced_bridge_publication')
        self.assertEqual(journal['authorization']['settlement']['seq'],1)
        with self.assertRaises(VqroError):self.execute(plan['ticket'])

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
