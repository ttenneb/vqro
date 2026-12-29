"""Arm consent and current delivery gates are independent, read-only observations."""
import copy
import json
import unittest
from unittest import mock

import test_coordination_launch_notices as protected
from test_agent_notices_auto import AutoExt
from agent_notices import AgentNotices
from agent_notices_setup import describe_notices, require_notice_result
from vqro_ext import VqroError


class DeliveryGateTests(unittest.TestCase):
    def test_protected_parent_and_receipt_report_current_gate_without_writes(self):
        f = protected.LaunchNoticeTests(); f.setUp()
        receipt = f.launch()['receipt']; f.arm(receipt)
        before = copy.deepcopy(f.ext.vqro.store.snapshot())
        parent = f.command('notice.parent', {})
        row = f.command('notice.list', {'children':['r2']})['receipts'][0]
        expected = {'state':'paused','reason':'default_closed','scope':'agent:r1'}
        self.assertEqual(parent['delivery_gate'],expected)
        self.assertEqual(row['delivery_gate'],expected)
        self.assertEqual(f.ext.vqro.store.snapshot(),before)
        self.assertNotIn('delivery_gate',f.service.engine.launch_notices.get(receipt))
        preview = f.service.engine.scope_preview('agent:r1')
        f.command('scope',f.fresh(action='resume',scope='agent:r1',expect=preview['expect']),'p:owner')
        before = copy.deepcopy(f.ext.vqro.store.snapshot())
        self.assertEqual(f.command('notice.parent', {})['delivery_gate']['state'],'open')
        self.assertEqual(f.command('notice.list',{'children':['r2']})['receipts'][0]['delivery_gate']['state'],'open')
        self.assertEqual(f.ext.vqro.store.snapshot(),before)

    def test_public_gate_projection_follows_original_initiator_owner_or_verified_notifier(self):
        f = protected.LaunchNoticeTests(); f.setUp(); f.launch()
        args = {'children':['r2']}
        for principal, author, visible in (
                ('p:lead','client:boot:pi',True), ('p:owner','client:boot:pi',True),
                ('p:other','client:boot:other',False), ('p:child','client:boot:child',False),
                ('extension:agent-notices','client:boot:notices',True)):
            with self.subTest(principal=principal):
                row = f.command('notice.list',args,principal,author)['receipts'][0]
                self.assertEqual('delivery_gate' in row,visible)

    def test_fenced_owner_is_unknown_and_current_owner_reads_persisted_gate(self):
        f = protected.LaunchNoticeTests(); f.setUp(); f.launch()
        preview = f.service.engine.scope_preview('agent:r1')
        f.command('scope',f.fresh(action='resume',scope='agent:r1',expect=preview['expect']),'p:owner')
        engine = f.service.engine
        self.assertEqual(f.command('notice.list',{'children':['r2']})['receipts'][0]['delivery_gate']['state'],'open')
        before = copy.deepcopy(f.ext.vqro.store.snapshot())
        engine.current = False
        self.assertEqual(f.command('notice.list',{'children':['r2']})['receipts'][0]['delivery_gate']['state'],'unknown')
        with self.assertRaises(protected.fixture.PolicyError): f.command('notice.parent',{})
        engine.current = True  # no volatile gate exists: the persisted open flag is the one truth
        self.assertEqual(f.command('notice.list',{'children':['r2']})['receipts'][0]['delivery_gate']['state'],'open')
        self.assertEqual(f.ext.vqro.store.snapshot(),before)
        preview = engine.scope_preview('agent:r1')
        f.command('scope',f.fresh(action='pause',scope='agent:r1',expect=preview['expect']),'p:owner')
        before = copy.deepcopy(f.ext.vqro.store.snapshot())
        self.assertEqual(f.command('notice.list',{'children':['r2']})['receipts'][0]['delivery_gate']['state'],'paused')
        self.assertEqual(f.ext.vqro.store.snapshot(),before)

    def test_cached_live_view_does_not_present_a_current_gate(self):
        ext = AutoExt(); service = AgentNotices(ext)
        ext.receipt_rows[0]['delivery_gate'] = {'state':'open','reason':'resume','scope':'agent:r2'}
        service.auto.reconcile('fixture',force=True,refresh=True)
        self.assertNotIn('delivery_gate',ext.live['agent-notices']['data']['agents']['r1'])
        ext.receipt_rows[0]['delivery_gate'] = {'state':'paused','reason':'pause','scope':'agent:r2'}
        service.on_event('operational',{'domain':'coord','changes':[{'key':'operational/coord/control','value':{}}]})
        self.assertNotIn('delivery_gate',ext.live['agent-notices']['data']['agents']['r1'])
        self.assertEqual(service.status({'agent':'r1'})['agents']['r1']['delivery_gate']['state'],'paused')

    def test_projection_does_not_open_or_bypass_the_paused_parent(self):
        f = protected.LaunchNoticeTests(); f.setUp()
        receipt = f.launch()['receipt']; arm = f.arm(receipt)
        f.command('notice.parent', {})
        f.command('notice.list', {'children':['r2']})
        f.native(1)
        offered = f.settled(receipt,arm['arm'],1)
        message = f.service.engine.get(offered['delivery'])
        self.assertEqual(message['state'],'held')
        self.assertEqual(message['reason'],'paused')
        self.assertIsNone(message['attempt'])
        self.assertFalse(f.service.engine.scope_preview('agent:r1')['gates']['r1']['open'])

    def test_owner_workspace_notice_is_not_subject_to_an_agent_gate(self):
        f = protected.LaunchNoticeTests(); f.setUp()
        f.command('notice.launch',f.fresh(child='r2',spawn='r10',effect='e:owner'),'p:owner')
        self.assertEqual(f.command('notice.list',{'children':['r2']},'p:owner')['receipts'][0]['delivery_gate']['state'],'workspace')

    def test_status_refreshes_gate_only_without_rearm_or_offer_loss(self):
        ext = AutoExt(); service = AgentNotices(ext)
        ext.receipt_rows[0]['delivery_gate'] = {'state':'paused','reason':'default_closed','scope':'agent:r2'}
        service.auto.reconcile('fixture',force=True,refresh=True)
        service.queue.append(('keep','offer'))
        before = copy.deepcopy((service.arms,service.queue))
        ext.calls.clear()
        status = service.status({'agent':'r1'})
        self.assertEqual(status['agents']['r1']['state'],'armed')
        self.assertEqual(status['agents']['r1']['delivery_gate']['state'],'paused')
        self.assertEqual(status['arms'][0]['delivery_gate']['state'],'paused')
        ext.receipt_rows[0]['delivery_gate'] = {'state':'open','reason':'resume','scope':'agent:r2'}
        self.assertEqual(service.status({'agent':'r1'})['agents']['r1']['delivery_gate']['state'],'open')
        service.auto.reconcile('diagnostic gate refresh')
        self.assertEqual((service.arms,service.queue),before)
        self.assertTrue(ext.calls)
        self.assertTrue(all(name=='coordination.notice.list' for name,_ in ext.calls))
        ext.receipt_rows[0]['delivery_gate'] = {'state':'unknown','reason':'coordinator owner fenced'}
        self.assertEqual(service.status({'agent':'r1'})['agents']['r1']['delivery_gate']['state'],'unknown')
        self.assertIsNone(service.auto.receipts_error)  # unknown is a valid successful read, not an exception fallback
        original = ext.invoke
        def unavailable(name,args):
            if name=='coordination.notice.list': raise VqroError('read unavailable','timeout')
            return original(name,args)
        ext.invoke = unavailable
        self.assertEqual(service.status({'agent':'r1'})['agents']['r1']['delivery_gate']['state'],'unknown')
        self.assertEqual((service.arms,service.queue),before)

    def test_paused_is_loud_but_required_still_means_arm_readiness(self):
        gate = {'state':'paused','reason':'default_closed','scope':'agent:r2'}
        old_next = {'text':'inspect partial placement','argv':['vqro','run','agents.show','{}']}
        answer = describe_notices({'agent':'r1','setup_confirmed':True,'next':old_next,
            'notices':{'state':'armed','parent':'r2','delivery_gate':gate}},required=True)
        self.assertEqual(answer['finish_notice']['state'],'armed')
        self.assertEqual(answer['finish_notice']['delivery_gate'],gate)
        self.assertIn('finish notice armed but delivery is paused',answer['notice'])
        self.assertIn('ask the owner to resume agent:r2',answer['notice'])
        self.assertEqual(answer['next']['argv'][:3],['vqro','run','coordination.scope'])
        self.assertEqual(json.loads(answer['next']['argv'][3]),{'action':'inspect','scope':'agent:r2'})
        self.assertEqual(answer['setup_next'],old_next)
        self.assertEqual(answer['notice'].count('next:'),1)
        self.assertIs(require_notice_result(mock.Mock(),answer),answer)

    def test_unknown_gate_is_not_reported_open_or_definitely_paused(self):
        answer = describe_notices({'agent':'r1','notices':{'state':'armed','parent':'r2',
            'delivery_gate':{'state':'unknown'}}})
        self.assertEqual(answer['finish_notice']['state'],'armed')
        self.assertEqual(answer['finish_notice']['delivery_gate']['state'],'unknown')
        self.assertIn('delivery gate unconfirmed',answer['notice'])
        self.assertNotIn('delivery is paused',answer['notice'])


if __name__ == '__main__': unittest.main()
