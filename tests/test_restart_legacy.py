"""Capability-routed old bridge observations; real admission policy, no native effects."""
import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'extensions'))
from agent_fixture import FakeCore
from agent_restart import AgentRestarts
from pi_restart import identity
from vqro_ext import VqroError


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
        return self.flow.admission({'action':'arm','resource':'old','reservation':'R','identity':identity(self.source),'after_seq':0})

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

    def test_pi_current_core_baseline_prevents_reusing_a_lagging_agent_publication(self):
        self.flow.admission({'action':'arm','resource':'old','reservation':'R','identity':identity(self.source),'after_seq':1})
        self.publication(1); self.assertEqual(self.inspect()['state'],'armed')
        self.assertNotIn('old',self.flow.blocked)
        self.publication(2); self.assertEqual(self.inspect()['state'],'observed')

    def test_owned_inflight_input_waits_for_another_boundary_without_a_timer(self):
        self.arm(); self.flow.in_flight['old']=1; self.publication(1)
        self.assertIn('old',self.flow.blocked)
        self.assertEqual(self.inspect()['state'],'armed')
        self.flow.in_flight.pop('old')
        self.publication(1); self.assertEqual(self.inspect()['state'],'armed')
        self.publication(2); self.assertEqual(self.inspect()['state'],'observed')

    def test_undeclared_settlement_data_does_not_supply_a_capability(self):
        self.source['data']['agent']['caps']={}; self.ext.resources['old']=copy.deepcopy(self.source)
        self.arm(); self.publication(1)
        self.assertEqual(self.inspect()['state'],'armed')
        self.assertNotIn('old',self.flow.blocked)

    def test_gap_after_observation_cannot_reclose_admission_or_reuse_the_proof(self):
        self.arm(); self.publication(1); self.flow.event('missed',{})
        from vqro_ext import VqroError
        with self.assertRaises(VqroError):
            self.flow.admission({'resource':'old','reservation':'R','event':True})
        self.assertNotIn('old',self.flow.blocked)

    def test_released_reservation_cannot_be_resurrected_by_a_later_event(self):
        self.arm(); self.flow.release('old','R'); self.publication(1)
        self.assertNotIn('old',self.flow.blocked)
        self.assertNotIn('old',self.flow.reservations)
        self.assertEqual(self.inspect()['state'],'cancelled')

    def test_arm_refuses_the_whole_pending_sdk_replacement_then_uses_replaced_baseline(self):
        import threading
        from vqro_ext import Extension
        invalidated=threading.Event(); release=threading.Event(); errors=[]
        row=copy.deepcopy(self.source)
        row['data']['agent'].update(queue=[{'pending':'native'}],settled={
            'seq':1,'run':'run1','session':'session','state':'idle','native':'agent_settled'})
        def pause(_metadata):
            invalidated.set()
            if not release.wait(2):raise AssertionError('replacement barrier timed out')
        self.ext.on_snapshot(pause)
        def reload():
            try:
                with self.ext.cache_lock:Extension._load(self.ext,{'epoch':'core','seq':2,
                    'entries':self.ext.entries,'resources':[row],'providers':self.ext.providers})
            except Exception as error:errors.append(error)
        thread=threading.Thread(target=reload); thread.start()
        self.assertTrue(invalidated.wait(2))
        try:
            with self.assertRaises(VqroError):self.arm()
        finally:release.set(); thread.join(2)
        self.assertFalse(thread.is_alive()); self.assertFalse(errors)
        self.arm(); self.assertEqual(self.inspect()['last_seq'],1)
        self.publication(1); self.assertEqual(self.inspect()['state'],'armed')
        self.publication(2); self.assertEqual(self.inspect()['state'],'observed')

    def test_snapshot_callback_cannot_reentrantly_arm_against_pre_replacement_cache(self):
        from vqro_ext import Extension
        refused=[]
        def try_arm(_metadata):
            with self.assertRaises(VqroError):self.arm()
            refused.append(True)
        self.ext.on_snapshot(try_arm)
        with self.ext.cache_lock:Extension._load(self.ext,{'epoch':'core','seq':2,
            'entries':self.ext.entries,'resources':[self.source],'providers':self.ext.providers})
        self.assertEqual(refused,[True]); self.assertFalse(self.flow.legacy.rows)
        self.assertFalse(self.ext._snapshot_replacing)

    def test_consumed_watch_still_revokes_before_native_dispatch(self):
        for kind,data in [('missed',{}),('resource.removed',{'id':'old'}),('snapshot',{})]:
            with self.subTest(kind=kind):
                self.setUp(); self.arm(); self.publication(1)
                closed=self.flow.admission({'resource':'old','reservation':'R','event':True})
                self.assertTrue(closed['closed']); self.assertEqual(self.inspect()['state'],'consumed')
                self.flow.event(kind,data)
                self.assertEqual(self.inspect()['state'],'disarmed')
                self.assertNotIn('old',self.flow.blocked)

    def test_review_overlap_control_repeated_publication_reopens_after_reply_drained(self):
        self.arm(); self.flow.in_flight['old']=1; self.publication(1)
        self.assertIn('old',self.flow.blocked)
        self.flow.in_flight.clear(); self.publication(1)
        self.assertEqual(self.inspect()['state'],'armed')
        self.assertNotIn('old',self.flow.blocked)
        self.publication(2); self.assertEqual(self.inspect()['state'],'observed')

    def test_actual_sdk_snapshot_replacement_disarms_a_swallowed_nonempty_publication(self):
        from vqro_ext import Extension
        self.arm()
        row=copy.deepcopy(self.source)
        row['data']['agent'].update(queue=[{'native':'pending'}],settled={'seq':1,'run':'run1',
            'session':'session','state':'idle','native':'agent_settled','reason':'end_turn'})
        Extension._load(self.ext,{'epoch':'core','seq':2,'entries':self.ext.entries,
            'resources':[row],'providers':self.ext.providers})
        self.assertEqual(self.inspect()['state'],'disarmed')
        self.assertIn('snapshot',self.inspect()['reason'].lower())
        self.assertIsNone(Extension._notification(self.ext,'event',{'epoch':'core','seq':2,'type':'resource','data':row}))
        row=copy.deepcopy(row); row['data']['agent']['queue']=[]
        event=Extension._notification(self.ext,'event',{'epoch':'core','seq':3,'type':'resource','data':row})
        self.flow.event(*event)
        self.assertEqual(self.inspect()['state'],'disarmed')
        self.assertNotIn('old',self.flow.blocked)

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
