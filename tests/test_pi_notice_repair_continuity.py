"""rev-db RED controls: actual SDK cuts and real protected coordinator, no effects."""
import copy
import unittest
import threading
from unittest import mock
import pi
from vqro_ext import Extension,VqroError
from test_pi_notice_repair import RepairCore
from test_coordination_service import FakeExtension,CoordinationService
from coordination_launch_notices import binding,pin,RECEIPTS
from agent_notice_repair import continuous


def protected_policy(core):
    ext = FakeExtension(); ext.epoch = core.epoch; ext.snapshot_header['epoch'] = core.epoch
    ext.resources,ext.entries,ext.providers = core.resources,core.entries,core.providers
    rpc = ext.vqro.call
    def call(method,args=None):
        if method=='client.list': return {'clients':[{'actual_author':'client:review:pi','actor':'extension:pi','author':'ext:pi'}]}
        return rpc(method,args)
    ext.vqro.call = call
    service = CoordinationService(ext); invoke = core.invoke
    def forwarded(name,args=None,**kwargs):
        if name.startswith('coordination.'):
            core.calls.append((name,copy.deepcopy(args))); caller = core.caller()
            return service.handle('command.invoke',{'name':name,'args':args or {},'principal':caller['principal'],
                'initiator':caller['initiator'],'actor':'extension:pi','author':'client:review:pi','caller':'client:review:pi'})
        return invoke(name,args,**kwargs)
    core.invoke = forwarded
    return service


def sdk_event(core,kind,data):
    core.seq = getattr(core,'seq',0)
    with core.cache_lock:
        event = Extension._notification(core,'event',{'epoch':core.epoch,'seq':core.seq+1,'type':kind,'data':copy.deepcopy(data)})
    if event is not None: Extension._listen(core,core._agent_launches.event,event)


class SourceContinuity(unittest.TestCase):
    def starting(self,empty=False):
        core = RepairCore(); app = pi.Pi(core)
        if empty:
            original_call = core.call
            def call(method,args):
                value = original_call(method,args)
                if method=='resource.spawn':
                    core._hidden_child = core.resources.pop('r2')
                return value
            core.vqro.call = call
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600):
            launched = app.new({'account':'normal','notify_parent':True})
        manager = core._agent_launches
        return core,app,launched,manager,manager.records[launched['host']]

    def reload(self,core,resources=None):
        with core.cache_lock:
            Extension._load(core,{'epoch':core.epoch,'seq':100,'entries':copy.deepcopy(core.entries),
                'resources':copy.deepcopy(list((resources or core.resources).values())),'providers':copy.deepcopy(core.providers)})

    def test_ready_but_deferred_seals_original_before_return(self):
        core,_,_,_,record = self.starting()
        self.assertEqual(record['notice_origin']['child'],binding(core.resources,'r2'))
        self.assertEqual(record['notice_origin']['child_pin'],pin(core.resources,record['notice_origin']['child'],core.epoch))

    def test_resource_observation_seals_before_a_later_finish(self):
        core,_,_,manager,record = self.starting(empty=True)
        core.resources['r2'] = core._hidden_child
        manager.event('resource',{'resource':copy.deepcopy(core.resources['r2'])})
        self.assertEqual(record['notice_origin']['child'],binding(core.resources,'r2'))

    def test_pre_ready_physical_predecessor_cannot_become_a_successor(self):
        core,app,launched,manager,record = self.starting(empty=True)
        core.resources['r2'] = core._hidden_child
        core.resources['r2']['available'] = False
        manager.event('resource',{'resource':copy.deepcopy(core.resources['r2'])})
        self.assertIsNone(record['notice_origin']['child'])
        self.assertEqual(record['notice_origin']['first_seen']['incarnation'],'i-r2')
        core.resources['r2']['available'] = True
        core.resources['r2']['incarnation'] = 'successor'
        manager.event('resource',{'resource':copy.deepcopy(core.resources['r2'])})
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertIsNone(record['notice_origin']['child'])
        self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))

    def test_snapshot_hook_never_takes_changed_while_holding_cache_lock(self):
        core,_,_,manager,_ = self.starting(); entered,release = threading.Event(),threading.Event()
        def hold_changed():
            with manager.changed:
                entered.set(); release.wait(3)
        thread = threading.Thread(target=hold_changed); thread.start()
        try:
            self.assertTrue(entered.wait(3))
            self.reload(core)  # synchronously returns despite another thread holding changed
            self.assertTrue(thread.is_alive())
        finally:
            release.set(); thread.join(3)
        self.assertFalse(thread.is_alive())

    def test_resource_replacement_before_spawn_reply_is_fenced(self):
        for wrapped in (False,True,'sdk'):
            with self.subTest(wrapped=wrapped):
                core = RepairCore(); app = pi.Pi(core); call = core.call
                def during_spawn(method,args):
                    result = call(method,args)
                    if method=='resource.spawn':
                        manager = core._agent_launches
                        original = copy.deepcopy(core.resources['r2'])
                        if wrapped=='sdk': sdk_event(core,'resource',original)
                        else: manager.event('resource',{'resource':original} if wrapped else original)
                        successor = copy.deepcopy(original)
                        successor['incarnation'] = 'before-reply-successor'
                        successor['data']['agent']['epoch'] = 'before-reply-epoch'
                        successor['data']['agent']['session']['id'] = 'before-reply-session'
                        core.resources['r2'] = successor
                        if wrapped=='sdk': sdk_event(core,'resource',successor)
                        else: manager.event('resource',{'resource':copy.deepcopy(successor)} if wrapped else copy.deepcopy(successor))
                    return result
                core.call = during_spawn
                with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
                try: core._agent_launches.finish({'host':launched['host']})
                except VqroError: pass
                service = protected_policy(core)
                with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
                self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
                self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))

    def test_reservation_journal_positive_and_unknown_prefix_bounds(self):
        from agent_launch_wait import JOURNAL_LIMIT
        from test_coordination_launch_notices import endpoint
        for case in ('healthy','unrelated','removed','overflow'):
            with self.subTest(case=case):
                core = RepairCore(); app = pi.Pi(core); call = core.call
                def during_spawn(method,args):
                    result = call(method,args)
                    if method=='resource.spawn':
                        manager = core._agent_launches
                        manager.event('resource',{'resource':copy.deepcopy(core.resources['r2'])})
                        if case=='unrelated':
                            other = endpoint('r99','p:other','foreign-host')
                            manager.event('resource',other)
                            other['incarnation'] = 'foreign-successor'
                            manager.event('resource',other)
                        elif case=='removed': manager.event('resource.removed',{'id':'r2'})
                        elif case=='overflow':
                            for ordinal in range(JOURNAL_LIMIT+1):
                                manager.event('resource',endpoint('r'+str(1000+ordinal),'p:other','foreign-host'))
                            self.assertLessEqual(len(manager.notice_observations),JOURNAL_LIMIT)
                    return result
                core.call = during_spawn
                with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
                try: core._agent_launches.finish({'host':launched['host']})
                except VqroError: pass
                service = protected_policy(core)
                if case in ('removed','overflow'):
                    with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
                    self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
                else:
                    result = app.repair_launch_notices({'host':launched['host']})
                    self.assertEqual(service.engine.launch_notices.get(result['receipt'])['child']['incarnation'],'i-r2')
                    self.assertFalse(service.engine.launch_notices.requested_pairs)

    def test_pre_ready_provider_generation_change_is_fenced(self):
        core,app,launched,manager,record = self.starting(empty=True)
        child = core._hidden_child; child['available'] = False
        sdk_event(core,'resource',child)
        self.assertIsNotNone(record['notice_origin']['first_seen'])
        self.assertIsNone(record['notice_origin']['child'])
        child['provider_generation'] += 1; child['available'] = True
        sdk_event(core,'resource',child)
        try: manager.finish({'host':launched['host']})
        except VqroError: pass
        service = protected_policy(core)
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))

    def test_archived_disappearance_cannot_revive_same_pin(self):
        core,app,launched,manager,record = self.starting()
        try: manager.finish({'host':launched['host']})
        except VqroError: pass
        self.assertIn(launched['host'],manager.completed)
        child = copy.deepcopy(core.resources['r2'])
        sdk_event(core,'resource.removed',{'id':'r2'})
        sdk_event(core,'resource',child)
        service = protected_policy(core)
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))

    def test_real_snapshot_reload_fences_even_without_missed_event(self):
        core,_,_,manager,record = self.starting()
        self.reload(core)
        self.assertFalse(continuous(manager,record,record['notice_origin']))

    def test_snapshot_between_spawn_reservation_and_origin_capture_is_fenced(self):
        core = RepairCore(); app = pi.Pi(core); original = core.call
        def call(method,args):
            value = original(method,args)
            if method=='resource.spawn': self.reload(core)
            return value
        core.vqro.call = call
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
        manager = core._agent_launches; record = manager.records[launched['host']]
        self.assertFalse(continuous(manager,record,record['notice_origin']))

    def test_real_ready_replacement_snapshot_and_degraded_never_write_relation(self):
        for case in ('resource','snapshot','degraded'):
            with self.subTest(case=case):
                core,app,launched,manager,record = self.starting()
                original = copy.deepcopy(core.resources['r2'])
                if case!='degraded':
                    replacement = copy.deepcopy(original)
                    replacement['incarnation'] = 'replacement-incarnation'
                    replacement['data']['agent']['epoch'] = 'replacement-epoch'
                    replacement['data']['agent']['session']['id'] = 'replacement-session'
                    core.resources['r2'] = replacement
                    if case=='resource': manager.event('resource',{'resource':copy.deepcopy(replacement)})
                    else: self.reload(core)
                try: manager.finish({'host':launched['host']})
                except VqroError: pass
                if case=='degraded': core._degraded = 'owned SDK event gap'
                service = protected_policy(core)
                with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
                self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
                self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))
                self.assertEqual(record['notice_origin']['child']['incarnation'],original['incarnation'])


if __name__=='__main__': unittest.main()
