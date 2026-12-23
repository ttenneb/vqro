"""Phase B capture uses the real shared launch flow, never ordinary saved hints."""
import copy
import unittest
from unittest import mock
import pi
from agent_launch_wait import Launches
from coordination_launch_notices import binding,pin
from test_agent_notices_launch import Core as LaunchCore
from test_coordination_launch_notices import endpoint
from vqro_ext import VqroError


class RepairCore(LaunchCore):
    def __init__(self):
        super().__init__()
        self.epoch = 'fixture-core'
        self.caller_record = dict.fromkeys(('principal','actor','initiator'),'p:parent')
        self.resources['r3'] = endpoint('r3','p:parent','r13')
        self.resources['r13'] = {'id':'r13','kind':'terminal','provider':'backend','instance':'backend',
            'incarnation':'host-r13','available':True,'state':'live','bridge':True,'principal':'p:parent'}
        self.repair_failure = None
        self.status_failure = False
    def call(self,method,params):
        result = super().call(method,params)
        if method=='resource.spawn':
            host = result['resource']['id']
            principal = (params.get('env') or {}).get('VQRO_PRINCIPAL','p:child')
            self.resources[host].update(provider='backend',instance='backend',incarnation='host-'+host,
                available=True,state='live',bridge=True,principal=principal)
            child = next(row for row in self.resources.values() if row.get('host')==host and row.get('kind')=='agent')
            child.update(endpoint(child['id'],principal,host))
            result['resource'] = copy.deepcopy(self.resources[host])
        return result
    def invoke(self,name,args=None,**kwargs):
        if name=='agent-notices.prepare':
            parent = binding(self.resources,'r3')
            return {'state':'ready','parent':parent,'pin':pin(self.resources,parent,self.epoch)}
        if name=='coordination.notice.list':
            self.calls.append((name,copy.deepcopy(args)))
            return {'receipts':[]}
        if name=='coordination.notice.repair':
            self.calls.append((name,copy.deepcopy(args)))
            if self.repair_failure: raise VqroError('owned repair uncertainty',self.repair_failure)
            return {'state':'recorded','receipt':'l:repaired','parent':{'id':'r3'}}
        if name=='agent-notices.status':
            if self.status_failure: raise VqroError('owned post-repair status failure','unavailable')
            self.calls.append((name,copy.deepcopy(args)))
            return {'agents':{args['agent']:{'state':'not set up'}}}
        return super().invoke(name,args)


class NoticeRepair(unittest.TestCase):
    def deferred(self):
        core = RepairCore(); app = pi.Pi(core)
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600):
            launched = app.new({'account':'normal','notify_parent':True})
        self.assertEqual(launched['state'],'starting')
        self.assertFalse(any(name=='coordination.notice.launch' for name,_ in core.calls))
        with self.assertRaises(VqroError) as error:
            core._agent_launches.finish({'host':launched['host']})
        self.assertEqual(error.exception.kind,'notice_incomplete')
        self.assertEqual(error.exception.data['result']['agent'],'r2')
        self.assertFalse(any(name=='coordination.notice.launch' for name,_ in core.calls))
        return core,app,launched

    def test_never_attempted_deferred_launch_can_repair_without_replaying_setup(self):
        core,app,launched = self.deferred()
        before = len(core.calls)
        result = app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(result['parent']['id'],'r3')
        self.assertEqual(result['notices']['state'],'armed')
        calls = core.calls[before:]
        self.assertEqual(sum(name=='coordination.notice.repair' for name,_ in calls),1)
        self.assertFalse(any(name in ('resource.spawn','resource.invoke','agents.request_route.initialize','pi.session.new') for name,_ in calls))

    def test_owner_repair_keeps_the_original_agent_parent(self):
        core,app,launched = self.deferred()
        core.caller_record = dict.fromkeys(('principal','actor','initiator'),core.owner())
        result = app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(result['parent']['id'],'r3')
        self.assertNotEqual(result.get('recipient'),'workspace')

    def test_foreign_and_public_origin_fields_refuse(self):
        core,app,launched = self.deferred()
        for extra in ({'parent':'r3'},{'effect':'forged'},{'origin':{}},{'initiator':'p:parent'}):
            with self.subTest(extra=extra), self.assertRaises(VqroError):
                app.repair_launch_notices(dict(host=launched['host'],**extra))
        core.caller_record = dict.fromkeys(('principal','actor','initiator'),'p:other')
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))

    def test_evicted_or_restarted_record_cannot_be_rebuilt_from_restore_rows(self):
        core,app,launched = self.deferred()
        core._agent_launches.completed.clear()
        core._agent_launches.records.clear()
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))

    def test_old_core_epoch_refuses(self):
        core,app,launched = self.deferred()
        core.epoch = 'new-core'
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))

    def test_unknown_repair_is_consumed_and_keeps_original_effect_evidence(self):
        core,app,launched = self.deferred()
        core.repair_failure = 'timeout'
        with self.assertRaises(VqroError) as error: app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(error.exception.data['result']['host'],launched['host'])
        self.assertEqual(error.exception.data['outcome'],'unknown')
        core.repair_failure = None
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(sum(name=='coordination.notice.repair' for name,_ in core.calls),1)

    def test_post_repair_status_failure_keeps_confirmed_relation(self):
        core,app,launched = self.deferred()
        core.status_failure = True
        with self.assertRaises(VqroError) as error: app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(error.exception.data['result']['receipt'],'l:repaired')
        self.assertEqual(error.exception.data['result']['parent']['id'],'r3')
        self.assertEqual(error.exception.data['outcome'],'observed')

    def test_original_unknown_write_is_not_a_never_attempted_repair(self):
        core = RepairCore(); core.failure = 'timeout'; app = pi.Pi(core)
        with self.assertRaises(VqroError) as error: app.new({'account':'normal','notify_parent':True})
        host = error.exception.data['result']['host']
        core.failure = None
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':host})
        self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))


if __name__=='__main__': unittest.main()
