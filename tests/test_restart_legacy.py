"""Capability-routed old bridge observations; real admission policy, no native effects."""
import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'extensions'))
from agent_fixture import FakeCore
from agent_restart import AgentRestarts
from pi_restart import identity


class LegacyWatch(unittest.TestCase):
    def setUp(self):
        self.ext=FakeCore('agents'); self.ext.epoch='core'
        self.source={'id':'old','kind':'agent','available':True,'state':'live','provider':'pi-old',
                     'provider_generation':1,'incarnation':'i','instance':'instance','host':'host','principal':'p:old',
                     'data':{'agent':{'lifecycle':'live','epoch':'native','state':'idle','queue':[],'requests':[],
                                     'session':{'id':'session'},'tool_principal':'p:old','caps':{'agent.settled':{'v':0}}}}}
        self.ext.resources={'old':copy.deepcopy(self.source)}
        self.ext.providers={'pi-old':{'connected':True,'synced':True,'generation':1}}
        self.flow=AgentRestarts(self.ext,asynchronous=False)
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')

    def inspect(self):
        return self.flow.admission({'action':'inspect','resource':'old','reservation':'R'})

    def arm(self):
        return self.flow.admission({'action':'arm','resource':'old','reservation':'R','identity':identity(self.source)})

    def publication(self,seq,queue=None):
        row=copy.deepcopy(self.source)
        row['data']['agent'].update(queue=[] if queue is None else queue,
            settled={'seq':seq,'run':'run'+str(seq),'session':'session','state':'idle','native':'agent_settled','reason':'end_turn'})
        self.ext.resources['old']=copy.deepcopy(row)
        self.flow.event('resource',row)

    def test_arm_does_not_reuse_an_idle_snapshot_and_next_event_blocks_immediately(self):
        self.arm(); self.assertEqual(self.inspect()['state'],'armed'); self.assertNotIn('old',self.flow.blocked)
        self.publication(1)
        self.assertIn('old',self.flow.blocked)
        proof=self.inspect(); self.assertEqual(proof['state'],'observed'); self.assertEqual(proof['settlement']['seq'],1)
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_later_empty_snapshot_of_same_settlement_is_not_a_fresh_transition(self):
        self.arm(); self.publication(1,[{'native':'pending'}]); self.publication(1)
        self.assertEqual(self.inspect()['state'],'armed'); self.assertNotIn('old',self.flow.blocked)
        self.publication(2); self.assertEqual(self.inspect()['state'],'observed')

    def test_gap_reconnect_and_identity_change_disarm_instead_of_reusing_evidence(self):
        for change in ('missed','provider','identity','sequence gap'):
            with self.subTest(change=change):
                self.setUp(); self.arm()
                if change=='missed':self.flow.event('missed',{})
                elif change=='provider':
                    self.ext.providers['pi-old']['generation']=2
                    self.flow.event('provider',{'id':'pi-old','generation':2,'connected':True})
                elif change=='identity':
                    changed=copy.deepcopy(self.source); changed['data']['agent']['epoch']='other'
                    self.flow.event('resource',changed)
                else:self.publication(2)
                self.assertEqual(self.inspect()['state'],'disarmed')
                self.assertNotIn('old',self.flow.blocked)
                self.publication(3); self.assertEqual(self.inspect()['state'],'disarmed')


if __name__=='__main__':unittest.main()
