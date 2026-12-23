"""Core::record_spawn birth publication order, never generic principal mutation."""
import copy
import unittest
from unittest import mock
import pi
from vqro_ext import VqroError
from test_pi_notice_repair import RepairCore
from test_pi_notice_repair_continuity import protected_policy,sdk_event
from coordination_launch_notices import RECEIPTS


class CoreBirthStamp(unittest.TestCase):
    def start(self,case='healthy',rid='r1'):
        core = RepairCore(); app = pi.Pi(core); call = core.call
        def publications(method,args):
            result = call(method,args)
            if method=='resource.spawn':
                final = copy.deepcopy(core.resources[rid]); initial = copy.deepcopy(final)
                initial['principal'] = None; initial['bridge'] = False
                stamped = copy.deepcopy(final); stamped['bridge'] = False
                if case=='wrong': stamped['principal'] = 'wrong-spawn-principal'
                if case=='identity': stamped['incarnation'] = 'other-terminal'
                if case=='generation': stamped['provider_generation'] = 99
                if case=='host': stamped['host'] = 'other-host'
                if case=='epoch': stamped.setdefault('data',{}).setdefault('agent',{})['epoch'] = 'other-epoch'
                if case=='unavailable': initial['available'] = False
                for row in (initial,stamped,final): sdk_event(core,'resource',row)
                if case=='repeat':
                    sdk_event(core,'resource',initial); sdk_event(core,'resource',final)
            return result
        core.call = publications
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
        if case=='late':
            final = copy.deepcopy(core.resources[rid]); initial = copy.deepcopy(final); initial['principal'] = None
            sdk_event(core,'resource',initial); sdk_event(core,'resource',final)
        try: core._agent_launches.finish({'host':launched['host']})
        except VqroError: pass
        return core,app,launched

    def test_core_birth_stamp_allows_healthy_owner_and_initiator(self):
        for owner in (False,True):
            with self.subTest(owner=owner):
                core,app,launched = self.start()
                service = protected_policy(core)
                if owner: core.caller_record = dict.fromkeys(('principal','initiator','actor'),core.owner())
                result = app.repair_launch_notices({'host':launched['host']})
                row = service.engine.launch_notices.get(result['receipt'])
                self.assertEqual(result['state'],'repaired')
                self.assertEqual(row['child']['incarnation'],'i-r2')
                self.assertEqual(row['launcher']['agent']['id'],'r3')
                self.assertFalse(service.engine.launch_notices.requested_pairs)

    def test_loss_before_the_actual_submission_guard_never_writes(self):
        core,app,launched = self.start(); service = protected_policy(core); invoke = core.invoke; fired = []
        def loss():
            if fired: return
            fired.append(True)
            original = copy.deepcopy(core.resources['r3'])
            sdk_event(core,'resource.removed',{'id':'r3'}); sdk_event(core,'resource',original)
        core.before_guard = loss
        def old_or_new_dispatch(name,args=None,**kwargs):
            if name=='coordination.notice.repair': loss()  # old unguarded path's same pre-submit seam
            return invoke(name,args,**kwargs)
        core.invoke = old_or_new_dispatch
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(fired,[True])
        self.assertFalse(core.guarded_writes)
        self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))

    def test_stamp_is_not_a_late_reverse_or_other_identity_exception(self):
        for case,rid in [(case,'r1') for case in ('wrong','identity','generation','host','epoch','unavailable','repeat','late')]+[('healthy','r13'),('healthy','r2')]:
            with self.subTest(case=case,rid=rid):
                core,app,launched = self.start(case,rid); service = protected_policy(core)
                with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
                self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
                self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))


if __name__=='__main__': unittest.main()
