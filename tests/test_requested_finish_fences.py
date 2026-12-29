"""Explicit A2 identity/fence/FIFO cuts; no native processes or live state."""
import ast
import copy
from pathlib import Path
import unittest
from test_coordination_engine import open_gates
from coordination_engine import Working
import test_requested_finish_permission as fixture


class RequestedFinishFences(unittest.TestCase):
    def setUp(self):
        self.case = fixture.RequestedFinishPermission()
        self.case.setUp()
        self.engine = self.case.engine
        self.base = self.case.base

    def queued(self):
        registered = self.case.requested()
        sent = self.case.notice(registered)
        return registered,self.engine.get(sent['delivery'])

    def test_closed_gate_keeps_ordinary_owner_input_held(self):
        _,record = self.queued()
        args = self.base.fresh(to='r1',mode='start',content=[{'type':'text','text':'ordinary control'}])
        args['submission'] = args['op']
        sent = self.base.command('inbox.send',args,'p:owner','client:owner')
        ordinary = self.engine.get(sent['delivery'])
        self.assertEqual(self.engine._eligibility(ordinary,self.engine.policy()),'paused')
        self.assertIsNone(self.engine._eligibility(record,self.engine.policy()))
        self.engine.dispatch_one('r1')
        self.assertEqual(len(self.case.effects()),1)
        self.assertNotIn('ordinary control',str(self.case.effects()))
        self.assertIn(self.engine.get(sent['delivery'])['state'],('pending','held'))
        self.assertFalse(open_gates(self.engine))

    def test_wrong_envelopes_fail_all_rpc_gate_cuts(self):
        _,record = self.queued()
        variants = []
        for name,value in [('to',dict(record['to'],agent='r2')),('from',dict(record['from'],principal='p:other')),
                           ('content',[{'type':'text','text':'arbitrary'}]),('mode','boundary'),('strategy','interrupt_then_start')]:
            variants.append((name,dict(copy.deepcopy(record),**{name:value})))
        continuity = copy.deepcopy(record); continuity['launch_notice']['continuity'] = 'not-this-authority'
        variants.append(('continuity',continuity))
        for name,changed in variants:
            with self.subTest(name=name):
                self.assertFalse(self.engine._rpc_admitted(changed))
                self.assertIsNotNone(self.engine._eligibility(changed,self.engine.policy()))
        self.assertFalse(self.case.effects())

    def test_native_identity_and_endpoint_loss_revoke_irreversibly(self):
        mutations = [
            ('child incarnation',lambda r:r['r2'].update(incarnation='replacement')),
            ('parent incarnation',lambda r:r['r1'].update(incarnation='replacement')),
            ('parent provider',lambda r:r['r1'].update(provider='replacement')),
            ('parent instance',lambda r:r['r1'].update(instance='replacement')),
            ('parent generation',lambda r:r['r1'].update(provider_generation=2)),
            ('parent epoch',lambda r:r['r1']['data']['agent'].update(epoch='replacement')),
            ('parent session',lambda r:r['r1']['data']['agent'].update(session={'id':'replacement'})),
            ('child epoch',lambda r:r['r2']['data']['agent'].update(epoch='replacement')),
            ('child session',lambda r:r['r2']['data']['agent'].update(session={'id':'replacement'})),
            ('parent absent',lambda r:r['r1'].update(available=False)),
            ('host absent',lambda r:r['r11'].update(available=False)),
            ('child ended',lambda r:r['r2']['data']['agent'].update(lifecycle='ended')),
            ('parent disconnected',lambda r:r['r1']['data']['agent'].update(lifecycle='disconnected')),
            ('parent unknown',lambda r:r['r1']['data']['agent'].update(lifecycle='unknown')),
        ]
        for name,change in mutations:
            with self.subTest(name=name):
                self.setUp(); registered,record = self.queued()
                before = copy.deepcopy(self.base.ext.resources)
                change(self.base.ext.resources)
                self.assertFalse(self.engine._rpc_admitted(record))
                self.base.ext.resources = before
                self.assertFalse(self.engine._rpc_admitted(record))  # no revival on cache recovery
                self.assertNotIn(registered['receipt'],self.engine.launch_notices.requested_pairs)

    def test_epoch_and_owner_loss_cannot_revive_old_authority(self):
        for field,value in [('core_epoch','replacement'),('control_epoch','replacement'),('current',False)]:
            with self.subTest(field=field):
                self.setUp(); _,record = self.queued()
                prior = getattr(self.engine,field)
                setattr(self.engine,field,value)
                self.assertFalse(self.engine._rpc_admitted(record))
                setattr(self.engine,field,prior)
                self.assertFalse(self.engine._rpc_admitted(record))

    def test_off_and_rearm_do_not_recreate_pair_permission(self):
        registered,_ = self.queued()
        receipt = registered['receipt']
        self.base.command('notice.arm',self.base.fresh(receipt=receipt,off=True),'extension:agent-notices','client:boot:notices')
        arm = self.base.arm(receipt)['arm']
        with self.assertRaises(fixture.fixture.fixture.PolicyError): self.base.settled(receipt,arm,1)
        self.base.native(2)
        # The old pending observation is still fenced by its old arm; a fresh
        # native observation cannot reconstruct a permission removed by Off.
        self.assertNotIn(receipt,self.engine.launch_notices.requested_pairs)
        self.assertFalse(self.case.effects())

    def test_preference_roundtrip_does_not_recreate_permission(self):
        registered,record = self.queued()
        receipt = self.engine.launch_notices.effective(registered['receipt'])
        key = 'doc/agent-notices/config/'+receipt['preference']
        self.base.ext.entries[key] = {'version':1,'value':{'enabled':False}}
        self.assertFalse(self.engine._rpc_admitted(record))
        self.base.ext.entries[key] = {'version':2,'value':{'enabled':True}}
        self.assertFalse(self.engine._rpc_admitted(record))

    def test_missed_and_dependency_replacement_remain_closed_after_recovery(self):
        events = [('missed',{}),('command',{'name':'agents.restart.admission','available':False}),
                  ('extension',{'name':'agents','state':{'status':'failed'}}),
                  ('view.content',{'view':'agents.restart.admission','content':{'instance':'replacement','revision':1}})]
        for kind,data in events:
            with self.subTest(kind=kind):
                self.setUp(); _,record = self.queued()
                self.base.service.admission_signal = ('prior',0)
                self.base.service.on_event(kind,data)
                self.assertFalse(self.engine._rpc_admitted(record))
                self.base.service.on_event('view.content',{'view':'agents.restart.admission','content':{'instance':'replacement','revision':2}})
                self.assertFalse(self.engine._rpc_admitted(record))

    def test_same_lane_held_predecessor_blocks_pair_not_other_lanes(self):
        _,record = self.queued()
        earlier = copy.deepcopy(record)
        earlier.update(delivery='earlier',order=record['order']-1,state='held',reason='paused',content=[{'type':'text','text':'ordinary predecessor'}])
        earlier.pop('launch_notice')
        work = Working(self.engine); work.put('message/earlier',earlier); work.commit()
        self.assertFalse(self.engine._rpc_admitted(record))
        self.assertIsNotNone(self.engine._eligibility(record,self.engine.policy()))
        earlier['from']['principal'] = 'another-lane'
        work = Working(self.engine); work.put('message/earlier',earlier); work.commit()
        self.assertTrue(self.engine._rpc_admitted(record))

    def test_cached_registration_never_recreates_executable_permission(self):
        witness = self.base.command('notice.parent',{})
        args = self.base.fresh(child='r2',spawn='r10',effect='e:spawn',requested_finish={key:witness[key] for key in ('parent','pin')})
        registered = self.base.command('notice.launch',args)
        self.assertIn(registered['receipt'],self.engine.launch_notices.requested_pairs)
        self.engine._fence_notice_pairs(['r1'])
        self.base.command('notice.launch',args)  # cached successful write is observation, not activation
        self.assertNotIn(registered['receipt'],self.engine.launch_notices.requested_pairs)

    def test_manager_restart_does_not_reconstitute_from_request_audit(self):
        from test_coordination_service import CoordinationService
        registered,record = self.queued()
        self.assertIn(registered['receipt'],self.engine.launch_notices.requested_pairs)
        restarted = CoordinationService(self.base.ext)
        self.assertFalse(restarted.engine.launch_notices.requested_pairs)
        self.assertFalse(restarted.engine._rpc_admitted(record))
        # This fake does not publish a managed-owner replacement to the old
        # object's cached store. Model its explicit owner-loss cut separately.
        self.engine.fence()
        self.assertFalse(self.engine._rpc_admitted(record))

    def test_relation_retirement_does_not_adopt_old_consent(self):
        registered,record = self.queued()
        self.engine.launch_notices.departure('r2','closed')
        before = self.base.ext.resources.pop('r2')
        self.engine.launch_notices.sweep()
        self.assertNotIn(registered['receipt'],self.engine.launch_notices.requested_pairs)
        self.base.ext.resources['r2'] = before
        self.assertFalse(self.engine._rpc_admitted(record))

    def test_permission_details_are_not_projected_to_unrelated_callers(self):
        self.queued()
        for principal in ('p:owner','p:lead','p:other'):
            rows = self.base.command('notice.list',{'children':['r2']},principal,'client:other')['receipts']
            self.assertEqual(len(rows),1)
            self.assertNotIn('requested_finish',rows[0])
            self.assertEqual('notice_permission' in rows[0],principal!='p:other')

    def test_pull_cut_and_owner_resume_never_recreate_pair_authority(self):
        _,record = self.queued()
        self.assertEqual(self.engine._eligibility(record,self.engine.policy(),at='idle'),'paused')
        self.case.pause()
        preview = self.engine.scope_preview('agent:r1')
        self.base.command('scope',self.base.fresh(action='resume',scope='agent:r1',expect=preview['expect']),'p:owner')
        self.assertFalse(self.engine.launch_notices.requested_pairs)
        self.case.pause()
        self.assertFalse(self.engine._rpc_admitted(record))
        self.assertFalse(self.case.effects())

    def test_all_gate_writes_use_shared_mark_and_safety_closes_use_shared_close(self):
        path = Path(__file__).resolve().parents[1]/'extensions/coordination_engine.py'
        tree = ast.parse(path.read_text())
        mutations,close_sites = [],[]
        for method in next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='Coordinator').body:
            if not isinstance(method,ast.FunctionDef): continue
            for node in ast.walk(method):
                if isinstance(node,ast.Assign):
                    for target in node.targets:
                        if (isinstance(target,ast.Subscript) and isinstance(target.value,ast.Subscript)
                                and ast.unparse(target.value) == "control['gates']"):
                            mutations.append(method.name)
                if isinstance(node,ast.Attribute):
                    self.assertNotEqual(node.attr,'permits','no shadow gate or compatibility property')
                if isinstance(node,ast.Call) and ast.unparse(node.func)=='self._close_admission':
                    close_sites.append(method.name)
        self.assertEqual(set(mutations),{'_mark_gate'})
        self.assertEqual(len(close_sites),11)
        for name in ('fence','_remember_refusal','scope','claim_one','_finish_attempt','_external','control','handover','lifecycle_sweep','observe_resource_end'):
            self.assertIn(name,close_sites)
        # Execute the exact call expressions at all current revocation sites,
        # including positive end observation; static route coverage is not a claim
        # that every injected I/O failure handler was run end-to-end.
        calls = [node for node in ast.walk(tree) if isinstance(node,ast.Call) and ast.unparse(node.func)=='self._close_admission']
        for index,node in enumerate(calls):
            with self.subTest(close_site=index):
                self.setUp(); _,record = self.queued()
                frame = {'self':self.engine,'targets':['r1'],'gates':['r1'],'record':record,
                         'agent':'r1','source':{'agent':'r1'},'action':'pause'}
                eval(compile(ast.Expression(node),str(path),'eval'),frame)
                self.assertFalse(self.engine._rpc_admitted(record))
        for targets in (None,['r1'],['r2'],['r11']):
            with self.subTest(targets=targets):
                self.setUp(); _,record = self.queued()
                self.engine._close_admission(targets)
                self.assertFalse(self.engine._rpc_admitted(record))


if __name__=='__main__': unittest.main()
