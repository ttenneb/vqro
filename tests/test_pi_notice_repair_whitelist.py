"""Real-SDK sibling cuts: repair requires a complete positive continuity proof."""
import copy
import unittest
from unittest import mock
import pi
from vqro_ext import VqroError
from test_pi_notice_repair import RepairCore
from test_pi_notice_repair_continuity import SourceContinuity,protected_policy,sdk_event
from coordination_launch_notices import RECEIPTS


class WhitelistContinuity(unittest.TestCase):
    def finish(self,core,launched):
        try: core._agent_launches.finish({'host':launched['host']})
        except VqroError: pass
    def refuse(self,core,app,launched):
        service = protected_policy(core)
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
        self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))
    def starting(self,during=None):
        core = RepairCore(); app = pi.Pi(core)
        if during:
            call = core.call
            def invoke(method,args):
                result = call(method,args)
                if method=='resource.spawn': during(core)
                return result
            core.call = invoke
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
        return core,app,launched

    def test_parent_disappearance_never_revives_active_or_archived(self):
        for archived in (False,True):
            for rid in ('r3','r13'):
                with self.subTest(archived=archived,rid=rid):
                    core,app,launched = self.starting()
                    if archived: self.finish(core,launched)
                    original = copy.deepcopy(core.resources[rid])
                    sdk_event(core,'resource.removed',{'id':rid}); sdk_event(core,'resource',original)
                    if not archived: self.finish(core,launched)
                    self.refuse(core,app,launched)

    def test_pre_reply_host_or_child_unavailability_never_revives(self):
        for rid in ('r1','r2'):
            with self.subTest(rid=rid):
                def observations(core):
                    original = copy.deepcopy(core.resources[rid]); unavailable = copy.deepcopy(original)
                    unavailable['available'] = False
                    for row in (original,unavailable,original): sdk_event(core,'resource',row)
                core,app,launched = self.starting(observations)
                self.finish(core,launched); self.refuse(core,app,launched)

    def test_pre_reply_child_move_and_return_is_not_continuous(self):
        def observations(core):
            original = copy.deepcopy(core.resources['r2']); moved = copy.deepcopy(original)
            moved['host'] = 'foreign-host'
            for row in (original,moved,original): sdk_event(core,'resource',row)
        core,app,launched = self.starting(observations)
        self.finish(core,launched); self.refuse(core,app,launched)

    def test_removal_before_first_child_fact_is_not_empty_history(self):
        def observations(core):
            original = copy.deepcopy(core.resources['r2'])
            sdk_event(core,'resource.removed',{'id':'r2'}); sdk_event(core,'resource',original)
        core,app,launched = self.starting(observations)
        self.finish(core,launched); self.refuse(core,app,launched)


if __name__=='__main__': unittest.main()
