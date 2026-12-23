"""Real-SDK sibling cuts: repair requires a complete positive continuity proof."""
import copy
import unittest
from unittest import mock
import pi
from vqro_ext import VqroError
from test_pi_notice_repair import RepairCore
from test_pi_notice_repair_continuity import protected_policy,sdk_event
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

    def test_all_watched_lifetimes_use_the_same_whitelist_in_active_and_archive(self):
        fields = [(('available',),False),(('available',),None),(('state',),'unknown'),
                  (('incarnation',),'changed'),(('provider',),'changed'),(('instance',),'changed'),
                  (('provider_generation',),77),(('principal',),'changed')]
        native = [(('data','agent','epoch'),'changed'),(('data','agent','session','id'),'changed'),
                  (('data','agent','session','id'),None),(('data','agent','lifecycle'),'unknown'),(('host',),'changed')]
        for rid in ('r3','r13','r2','r1'):
            for archived in (False,True):
                for path,value in fields+(native if rid in ('r2','r3') else []):
                    with self.subTest(rid=rid,archived=archived,path=path,value=value):
                        core,app,launched = self.starting()
                        if archived: self.finish(core,launched)
                        original = copy.deepcopy(core.resources[rid]); changed = copy.deepcopy(original); node = changed
                        for key in path[:-1]: node = node[key]
                        node[path[-1]] = value
                        sdk_event(core,'resource',changed); sdk_event(core,'resource',original)
                        if not archived: self.finish(core,launched)
                        self.refuse(core,app,launched)

    def test_journal_prefix_loss_after_archive_cannot_be_reconstructed(self):
        from agent_launch_wait import JOURNAL_LIMIT
        core,app,launched = self.starting(); self.finish(core,launched)
        for ordinal in range(JOURNAL_LIMIT+1):
            row = copy.deepcopy(core.resources['r13']); row['id'] = 'foreign-'+str(ordinal)
            sdk_event(core,'resource',row)
        self.refuse(core,app,launched)

    def test_removal_before_first_child_fact_is_not_empty_history(self):
        def observations(core):
            original = copy.deepcopy(core.resources['r2'])
            sdk_event(core,'resource.removed',{'id':'r2'}); sdk_event(core,'resource',original)
        core,app,launched = self.starting(observations)
        self.finish(core,launched); self.refuse(core,app,launched)


if __name__=='__main__': unittest.main()
