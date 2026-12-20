"""One bounded owned-send lease; no core/native effects or real clients."""
import copy
import unittest
import test_restart_legacy as fixture
from vqro_ext import VqroError


class Admission(unittest.TestCase):
    setUp=fixture.LegacyWatch.setUp
    arm=fixture.LegacyWatch.arm
    def inspect(self):
        before=self.ext.caller_record
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        try:return self.flow.admission({'action':'inspect','resource':'old','reservation':'R'})
        finally:self.ext.caller_record=before
    publication=fixture.LegacyWatch.publication

    def caller(self,author):
        self.ext.caller_record={'author':author,'principal':'extension:coord','actor':'extension:coord','initiator':'extension:coord'}

    def enter(self):
        self.caller('client:coord')
        return self.flow.admission({'action':'enter','resource':'old','lease_ms':1000})

    def test_coordination_and_local_dispatch_share_the_same_cut(self):
        self.arm(); self.publication(1)
        with self.assertRaises(VqroError):self.enter()
        with self.assertRaises(VqroError):self.flow.dispatch({'resource':'old','op':'agent.send','args':{}})
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_overlap_drain_reopens_sends_and_stays_armed_for_a_new_publication(self):
        self.arm(); lease=self.enter(); self.publication(1)
        self.assertIn('old',self.flow.blocked)
        self.flow.admission({'action':'leave','resource':'old','lease':lease['lease']})
        self.assertNotIn('old',self.flow.blocked)
        self.assertEqual(self.inspect()['state'],'armed')
        self.publication(1); self.assertNotIn('old',self.flow.blocked)
        self.publication(2); self.assertIn('old',self.flow.blocked)

    def test_deadline_or_disconnect_releases_counter_but_never_supplies_restart_proof(self):
        for why in ('deadline','disconnect'):
            with self.subTest(why=why):
                self.setUp(); self.arm(); lease=self.enter(); self.publication(1)
                if why=='deadline':self.flow.leases.reap(now=float('inf'))
                else:self.flow.leases.reap(alive_authors=set())
                self.assertFalse(self.flow.in_flight)
                self.assertNotIn('old',self.flow.blocked)
                self.assertEqual(self.inspect()['state'],'disarmed')
                self.assertIn('A send to this agent did not report back',self.inspect()['reason'])
                self.publication(2); self.assertEqual(self.inspect()['state'],'disarmed')
                self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_expired_unreported_sender_blocks_later_arm_but_not_other_sends(self):
        lease=self.enter(); self.flow.leases.reap(now=float('inf'))
        self.assertFalse(self.flow.in_flight)
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        with self.assertRaisesRegex(VqroError,'did not report back'):self.arm()
        another=self.enter()
        self.flow.admission({'action':'leave','resource':'old','lease':another['lease']})
        self.assertTrue(self.flow.leases.leave(lease['lease'],'client:coord')['released'])
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        self.arm(); self.publication(1); self.assertEqual(self.inspect()['state'],'observed')

    def test_only_new_live_idle_settlement_resolves_an_unreported_sender_not_snapshot_or_old_seq(self):
        from vqro_ext import Extension
        self.enter(); self.flow.leases.reap(now=float('inf'))
        row=copy.deepcopy(self.source)
        row['data']['agent'].update(settled={'seq':1,'run':'run1','session':'session','state':'idle','native':'agent_settled'})
        with self.ext.cache_lock:Extension._load(self.ext,{'epoch':'core','seq':2,'entries':self.ext.entries,
            'resources':[row],'providers':self.ext.providers})
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        with self.assertRaisesRegex(VqroError,'did not report back'):self.arm()
        self.publication(1)
        with self.assertRaisesRegex(VqroError,'did not report back'):self.arm()
        self.publication(2)
        self.arm(); self.assertEqual(self.inspect()['last_seq'],2)
        self.publication(2); self.assertEqual(self.inspect()['state'],'armed')
        self.publication(3); self.assertEqual(self.inspect()['state'],'observed')

    def test_failed_human_close_clears_marker_and_reopens_after_known_reply(self):
        from unittest.mock import patch
        for failure in ('timeout','wait failure'):
            with self.subTest(failure=failure):
                self.setUp(); self.arm(); self.ext.caller_record['author']='client:coord'
                self.ext.command_deadline=lambda **_:40
                with patch('time.monotonic',return_value=10):
                    lease=self.flow.admission({'action':'enter','resource':'old','lease_ms':30000})
                self.publication(1); self.ext.command_deadline=lambda **_:11
                wait={} if failure=='timeout' else {'side_effect':VqroError('wait failed','unavailable')}
                with patch('time.monotonic',side_effect=[10,12]),patch.object(self.flow.admissions,'wait',**wait):
                    with self.assertRaises(VqroError):
                        self.flow.admission({'resource':'old','reservation':'R','human_confirmed':True})
                with patch('time.monotonic',return_value=12):
                    left=self.flow.admission({'action':'leave','resource':'old','lease':lease['lease']})
                self.assertFalse(left['expired']); self.assertFalse(self.flow.in_flight)
                self.assertFalse(self.flow.leases.rows); self.assertFalse(self.flow.leases.unknown)
                self.assertFalse(self.inspect().get('closing',False))
                self.assertNotIn('old',self.flow.blocked)
                self.assertEqual(self.inspect()['state'],'disarmed')
                self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_overlap_reply_during_human_close_never_reopens_its_owned_cut(self):
        from unittest.mock import patch
        self.arm(); lease=self.enter(); self.publication(1)
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        self.ext.caller_record['author']='client:coord'
        def reported_leave(_remaining):
            self.flow.admission({'action':'leave','resource':'old','lease':lease['lease']})
            self.assertIn('old',self.flow.blocked,'no reopen window is permitted inside a human close')
        with patch.object(self.flow.admissions,'wait',side_effect=reported_leave):
            closed=self.flow.admission({'resource':'old','reservation':'R','human_confirmed':True})
        self.assertTrue(closed['closed']); self.assertIn('old',self.flow.blocked)
        self.assertEqual(self.flow.block_owners.get('old'),'R')
        self.assertEqual(self.inspect()['state'],'consumed')

    def test_absolute_expiry_on_leave_is_not_drain_when_cleanup_timer_has_not_run(self):
        from unittest.mock import patch
        self.arm()
        with patch('agent_restart_admission.time.monotonic',return_value=10):lease=self.enter()
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        self.ext.caller_record['author']='client:coord'
        def late_leave(_remaining):
            with patch('agent_restart_admission.time.monotonic',return_value=12):
                self.flow.admission({'action':'leave','resource':'old','lease':lease['lease']})
        with patch.object(self.flow.admissions,'wait',side_effect=late_leave):
            with self.assertRaisesRegex(VqroError,'A send to this agent did not report back'):
                self.flow.admission({'resource':'old','reservation':'R','human_confirmed':True})
        self.assertEqual(self.inspect()['state'],'disarmed')
        self.assertNotIn('old',self.flow.blocked)
        self.assertFalse(self.flow.in_flight)

    def test_expiry_during_human_close_is_not_a_drained_reply(self):
        from unittest.mock import patch
        self.arm(); self.enter()
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        with patch.object(self.flow.admissions,'wait',side_effect=lambda _remaining:self.flow.leases.reap(now=float('inf'))):
            with self.assertRaisesRegex(VqroError,'A send to this agent did not report back'):
                self.flow.admission({'resource':'old','reservation':'R','human_confirmed':True})
        self.assertFalse(self.flow.in_flight)
        self.assertNotIn('old',self.flow.blocked)
        self.assertEqual(self.inspect()['state'],'disarmed')
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_actual_coordination_producer_cannot_write_after_absolute_deadline_even_after_new_settlement(self):
        from unittest.mock import patch
        import test_coordination_service as coord_fixture
        from coordination_engine import NativeNotInvoked
        ext=coord_fixture.FakeExtension(); service=coord_fixture.CoordinationService(ext); rpc=ext.vqro.call
        def route(method,args=None):
            if method=='command.invoke' and (args or {}).get('name')=='agents.restart.admission':
                self.caller('client:coord'); return self.flow.admission(args['args'])
            if method=='resource.invoke':
                with patch('time.monotonic',return_value=12):
                    self.flow.leases.reap(now=12)
                    self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
                    with self.assertRaises(VqroError):self.arm()
                    self.publication(1)  # a later settlement resolves unknown, never authorizes old consent
                    self.arm(); self.publication(2)
                    self.assertEqual(self.inspect()['state'],'observed')
                    self.assertIn('old',self.flow.blocked)
                    return rpc(method,args)  # model the physical transport write after suspension
            return rpc(method,args)
        ext.vqro.call=route
        with patch('time.monotonic',return_value=10):
            with self.assertRaises(NativeNotInvoked):service.invoke('old','agent.send',{},1000)
        self.assertFalse(any(method=='resource.invoke' for method,_ in ext.vqro.calls))

    def test_local_dispatch_absolute_budget_also_rejects_a_delayed_physical_write(self):
        from unittest.mock import patch
        call=self.ext.call
        def delayed(method,args):
            if method=='resource.invoke':
                with patch('time.monotonic',return_value=12):return call(method,args)
            return call(method,args)
        self.ext.call=delayed
        with patch('time.monotonic',return_value=10):
            with self.assertRaises(VqroError) as error:
                self.flow.dispatch({'resource':'old','op':'agent.send','args':{},'deadline_ms':1000})
        self.assertEqual(error.exception.data['outcome'],'rejected')
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_actual_coordination_producer_joins_gate_without_proxying_its_effect_identity(self):
        import test_coordination_service as coord_fixture
        ext=coord_fixture.FakeExtension(); service=coord_fixture.CoordinationService(ext)
        rpc=ext.vqro.call
        def route(method,args=None):
            if method=='command.invoke' and (args or {}).get('name')=='agents.restart.admission':
                self.caller('client:coord')
                return self.flow.admission(args['args'])
            return rpc(method,args)
        ext.vqro.call=route
        sent=service.invoke('old','agent.send',{'origin':{},'content':[{'type':'text','text':'owned'}]},1000)
        self.assertEqual(sent['outcome'],'accepted')
        native=next(args for method,args in ext.vqro.calls if method=='resource.invoke')
        self.assertEqual(native['args']['origin']['actor'],ext.info['actor'])
        self.assertFalse(self.flow.in_flight)
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:pi')
        self.arm(); self.publication(1)
        before=sum(method=='resource.invoke' for method,_ in ext.vqro.calls)
        from coordination_engine import Coordinator,NativeNotInvoked
        with self.assertRaises(NativeNotInvoked) as error:service.invoke('old','agent.send',{},1000)
        self.assertEqual(error.exception.data['outcome'],'rejected')
        outcome,native=Coordinator._rpc_outcome(error.exception)
        self.assertEqual(outcome['outcome'],'rejected'); self.assertIsNone(native)
        self.assertEqual(sum(method=='resource.invoke' for method,_ in ext.vqro.calls),before)

    def test_cleanup_uses_core_actual_connection_id_not_the_display_author(self):
        from unittest.mock import patch
        lease=self.enter(); call=self.ext.call
        def clients(method,args):
            if method=='client.list':return {'clients':[{'author':'arbitrary display name','actual_author':'client:coord'}]}
            return call(method,args)
        with patch.object(self.ext,'call',side_effect=clients),patch('agent_restart_admission.time.sleep',side_effect=RuntimeError('one cycle complete')):
            with self.assertRaisesRegex(RuntimeError,'one cycle complete'):self.flow.leases.monitor()
        self.assertEqual(self.flow.in_flight,{'old':1})
        self.assertFalse(self.flow.leases.unknown)
        self.assertTrue(self.flow.leases.leave(lease['lease'],'client:coord')['released'])

    def test_unknown_records_share_holder_capacity_and_are_never_dropped_to_admit_more(self):
        tokens=[]
        for _ in range(32):
            tokens.append(self.enter()['lease']); self.flow.leases.reap(now=float('inf'))
        self.assertEqual(len(self.flow.leases.unknown),32); self.assertFalse(self.flow.leases.rows)
        with self.assertRaisesRegex(VqroError,'unreported'):self.enter()
        self.assertEqual(set(self.flow.leases.unknown),set(tokens))
        self.assertTrue(self.flow.leases.leave(tokens[0],'client:coord')['released'])
        self.assertTrue(self.enter()['lease'])  # actual report frees capacity, no timer forgives uncertainty
        self.assertEqual(len(self.flow.leases.unknown),31)

    def test_unknown_records_also_share_global_capacity_without_silent_eviction(self):
        tokens=[]
        for holder in range(8):
            self.caller('client:'+str(holder))
            for _ in range(32):
                tokens.append(self.flow.admission({'action':'enter','resource':'old','lease_ms':1000})['lease'])
                self.flow.leases.reap(now=float('inf'))
        self.caller('client:extra')
        with self.assertRaisesRegex(VqroError,'unreported'):
            self.flow.admission({'action':'enter','resource':'old','lease_ms':1000})
        self.assertEqual(set(self.flow.leases.unknown),set(tokens)); self.assertFalse(self.flow.in_flight)
        self.publication(1)  # a new matching live settlement legitimately resolves these old sends
        self.assertFalse(self.flow.leases.unknown)
        self.assertTrue(self.flow.admission({'action':'enter','resource':'old','lease_ms':1000})['lease'])
        self.assertFalse(any(method=='resource.invoke' for method,_ in self.ext.calls))

    def test_lease_cannot_be_released_by_another_holder(self):
        lease=self.enter(); self.caller('client:other')
        with self.assertRaises(VqroError):self.flow.admission({'action':'leave','resource':'old','lease':lease['lease']})
        self.assertEqual(self.flow.in_flight,{'old':1})
        self.caller('client:coord'); self.flow.admission({'action':'leave','resource':'old','lease':lease['lease']})
        self.assertFalse(self.flow.in_flight)


if __name__=='__main__':unittest.main()
