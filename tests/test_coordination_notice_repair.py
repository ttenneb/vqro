"""Managed late-repair exception: original provenance, not current owner adoption."""
import copy
import unittest
from test_coordination_engine import open_gates
from coordination_launch_notices import binding,pin,RECEIPTS
from coordination_engine import Working,digest
from unittest import mock
import test_coordination_launch_notices as fixture


class ProtectedNoticeRepair(unittest.TestCase):
    def setUp(self):
        self.base = fixture.LaunchNoticeTests(); self.base.setUp()
        self.engine = self.base.service.engine
    def origin(self):
        resources = self.base.ext.resources
        parent,child = binding(resources,'r1'),binding(resources,'r2')
        return {'core_epoch':self.engine.core_epoch,'manager':'launch-manager:fixture',
            'original_principal':'p:lead','original_initiator':'p:lead',
            'spawn':{'outcome':'observed','effect':'e:spawn','host':{key:resources['r10'].get(key)
                for key in ('id','provider','instance','backend_ref','incarnation')}},
            'parent':parent,'parent_pin':pin(resources,parent,self.engine.core_epoch),
            'child':child,'child_pin':pin(resources,child,self.engine.core_epoch),
            'registration':{'state':'unattempted','op':None,'args':None,'disposition':None}}
    def repair(self,origin,caller='p:lead',author='client:boot:pi',actor='extension:pi'):
        args = self.base.fresh(origin=origin)
        return self.base.service.handle('command.invoke',{'name':'coordination.notice.repair','args':args,
            'principal':caller,'actor':actor,'initiator':caller,'author':author,'caller':author})
    def receipts(self):
        return [row['value'] for key,row in self.engine.store.view().items() if key.startswith(RECEIPTS)]

    def test_never_attempted_origin_creates_only_original_relation(self):
        origin = self.origin()
        result = self.repair(origin)
        row = self.engine.launch_notices.get(result['receipt'])
        self.assertEqual(row['launcher'],{'kind':'agent','agent':origin['parent']})
        self.assertEqual(row['initiator'],'p:lead')
        self.assertEqual(row['effect'],'e:spawn')
        self.assertEqual(len(self.receipts()),1)
        self.assertFalse(self.engine.launch_notices.requested_pairs)
        self.assertFalse(open_gates(self.engine))
        self.assertFalse(any(name=='resource.invoke' for name,_ in self.base.ext.vqro.calls))

    def test_owner_repair_is_not_an_owner_workspace_relation(self):
        result = self.repair(self.origin(),'p:owner')
        row = self.engine.launch_notices.get(result['receipt'])
        self.assertEqual(row['launcher']['kind'],'agent')
        self.assertEqual(row['launcher']['agent']['id'],'r1')
        self.assertEqual(row['repair']['by'],'p:owner')
        self.assertEqual(row['initiator'],'p:lead')

    def test_only_managed_pi_and_original_initiator_or_owner_may_repair(self):
        for caller,author,actor in [('p:child','client:boot:child','p:child'),('p:owner','client:owner','p:owner'),
                                    ('p:other','client:boot:pi','extension:pi')]:
            with self.subTest(caller=caller), self.assertRaises(fixture.fixture.PolicyError):
                self.repair(self.origin(),caller,author,actor)
        self.assertFalse(self.receipts())

    def test_exact_protected_clean_refusal_allows_new_repair_not_pair_consent(self):
        origin = self.origin()
        original = self.base.fresh(child='r2',spawn='r10',effect='e:spawn',
            requested_finish={'parent':origin['parent'],'pin':origin['parent_pin']})
        self.base.ext.resources['r10']['bridge'] = False
        with self.assertRaises(fixture.fixture.PolicyError): self.base.command('notice.launch',original)
        self.base.ext.resources['r10']['bridge'] = True
        origin['registration'] = {'state':'attempted','op':original['op'],'args':original,'disposition':'refused','kind':'no_grant'}
        result = self.repair(origin)
        self.assertEqual(self.engine.launch_notices.get(result['receipt'])['initiator'],'p:lead')
        self.assertFalse(self.engine.launch_notices.requested_pairs)

    def test_unknown_missing_mismatched_and_io_original_ops_fail_closed(self):
        for case in ('missing','wrong_fingerprint','wrong_principal','io','durability_unconfirmed'):
            with self.subTest(case=case):
                self.setUp(); origin = self.origin()
                original = self.base.fresh(child='r2',spawn='r10',effect='e:spawn')
                origin['registration'] = {'state':'attempted','op':original['op'],'args':original,'disposition':'refused','kind':'no_grant'}
                if case!='missing':
                    work = Working(self.engine)
                    self.engine._cache_operation(work,'coord.notice.launch','p:owner' if case=='wrong_principal' else 'p:lead',original['op'],
                        'wrong' if case=='wrong_fingerprint' else digest(['coord.notice.launch',original]),
                        {'refusal':'no_grant' if case in ('wrong_fingerprint','wrong_principal') else case},compact=False)
                    work.commit(control=True)
                with self.assertRaises(fixture.fixture.PolicyError): self.repair(origin,'p:owner' if case=='wrong_principal' else 'p:lead')
                self.assertFalse(self.receipts())

    def test_old_epoch_or_changed_parent_child_host_is_not_repaired(self):
        for field in ('core_epoch','parent_pin','child_pin','host'):
            with self.subTest(field=field):
                self.setUp(); origin = self.origin()
                if field=='core_epoch': origin[field] = 'old-core'
                elif field=='host': origin['spawn']['host']['incarnation'] = 'replacement'
                else: origin[field]['session'] = 'replacement'
                with self.assertRaises(fixture.fixture.PolicyError): self.repair(origin)
                self.assertFalse(self.receipts())

    def test_no_mixed_cut_adoption_when_child_changes_after_origin_validation(self):
        origin = self.origin(); validate = self.engine.launch_notices._repair_proof
        def replace_after_proof(*args,**kwargs):
            result = validate(*args,**kwargs)
            self.base.ext.resources['r2']['incarnation'] = 'new-child-incarnation'
            self.base.ext.resources['r10']['incarnation'] = 'new-host-incarnation'
            return result
        with mock.patch.object(self.engine.launch_notices,'_repair_proof',side_effect=replace_after_proof):
            self.repair(origin)
        self.assertTrue(all(row['child']==origin['child'] for row in self.receipts()),self.receipts())

    def test_existing_exact_receipt_is_read_not_recreated(self):
        origin = self.origin()
        original = self.base.fresh(child='r2',spawn='r10',effect='e:spawn')
        registered = self.base.command('notice.launch',original)
        origin['registration'] = {'state':'attempted','op':original['op'],'args':original,'disposition':'recorded','receipt':registered['receipt']}
        before = copy.deepcopy(self.receipts())
        result = self.repair(origin,'p:owner')
        self.assertEqual(result['state'],'existing')
        self.assertEqual(result['receipt'],registered['receipt'])
        self.assertEqual(self.receipts(),before)


if __name__=='__main__': unittest.main()
