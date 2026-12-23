"""Explicit A2 identity/fence/FIFO cuts; no native processes or live state."""
import ast
import copy
from pathlib import Path
import unittest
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
        self.assertFalse(self.engine.permits)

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

    def test_all_twelve_previous_permit_revocations_use_shared_close(self):
        path = Path(__file__).resolve().parents[1]/'extensions/coordination_engine.py'
        tree = ast.parse(path.read_text())
        mutations,close_sites = [],[]
        for method in next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='Coordinator').body:
            if not isinstance(method,ast.FunctionDef): continue
            for node in ast.walk(method):
                if not isinstance(node,ast.Call): continue
                text = ast.unparse(node.func)
                if text in ('self.permits.clear','self.permits.discard','self.permits.difference_update'):
                    mutations.append(method.name)
                if text=='self._close_admission': close_sites.append(method.name)
        self.assertEqual(set(mutations),{'_close_admission'})
        self.assertEqual(len(close_sites),12)
        for name in ('fence','_remember_refusal','scope','claim_one','_finish_attempt','_external','control','handover','lifecycle_sweep'):
            self.assertIn(name,close_sites)
        for targets in (None,['r1'],['r2'],['r11']):
            with self.subTest(targets=targets):
                self.setUp(); _,record = self.queued()
                self.engine._close_admission(targets)
                self.assertFalse(self.engine._rpc_admitted(record))


if __name__=='__main__': unittest.main()
