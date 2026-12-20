"""Actual notifier + protected coordinator pipeline; no real core/native process."""
import copy
import unittest
import test_coordination_restart_continuity as core_fixture
from test_agent_notices_auto import AutoExt
from agent_notices import AgentNotices


class NoticeRestartPipelineTests(unittest.TestCase):
    setUp = core_fixture.RestartContinuityTests.setUp
    command = core_fixture.RestartContinuityTests.command
    fresh = core_fixture.RestartContinuityTests.fresh
    launch = core_fixture.RestartContinuityTests.launch
    native = core_fixture.RestartContinuityTests.native
    reserve = core_fixture.RestartContinuityTests.reserve
    replace = core_fixture.RestartContinuityTests.replace
    witness = core_fixture.RestartContinuityTests.witness
    attest = core_fixture.RestartContinuityTests.attest

    def test_preexisting_fixed_notice_survives_both_activation_orders_and_notifier_continuation(self):
        for first in ('child','parent'):
            with self.subTest(first=first):
                self.setUp(); receipt=self.launch()['receipt']; ext=AutoExt()
                ext.resources,ext.providers,ext.entries=self.ext.resources,self.ext.providers,self.ext.entries
                ext.epoch=self.service.engine.core_epoch
                ext.invoke=lambda name,args:self.command(name.removeprefix('coordination.'),args,
                    'extension:agent-notices','client:boot:notices')
                notifier=AgentNotices(ext)
                notifier.auto.reconcile('initial baseline',force=True,refresh=True)
                self.native(1); notifier.on_event('resource',copy.deepcopy(self.ext.resources['r2'])); notifier.pump()
                before=copy.deepcopy(self.service.engine.records()[0]); delivery=before['delivery']
                parent,child=self.reserve('r1'),self.reserve('r2')
                self.replace('r1','r3','r13'); self.replace('r2','r4','r14')
                self.witness(parent,'r13'); self.witness(child,'r14')
                first_res,first_agent=(child,'r4') if first=='child' else (parent,'r3')
                last_res,last_agent=(parent,'r3') if first=='child' else (child,'r4')
                self.attest(first_res,first_agent)
                notifier.on_event('operational',{'domain':'coord','changes':[{'key':'operational/coord/launch-lineage/first'}]})
                self.assertIsNone(self.service.engine.get(delivery)['attempt'])
                self.attest(last_res,last_agent)
                notifier.on_event('operational',{'domain':'coord','changes':[{'key':'operational/coord/launch-lineage/last'}]})
                after=self.service.engine.get(delivery)
                self.assertEqual(after['to']['agent'],'r3')
                for key in ('delivery','from','content','expires_at_ms'): self.assertEqual(after.get(key),before.get(key))
                self.assertIsNone(after['attempt'])
                preview=self.service.engine.scope_preview('workspace')
                self.command('scope',self.fresh(action='resume',scope='workspace',expect=preview['expect']),'p:owner')
                self.service.engine.dispatch_one('r3')
                self.assertEqual(sum(name=='resource.invoke' for name,_ in self.ext.vqro.calls),1)
                notifier.pump(); self.service.engine.dispatch_one('r3')
                self.assertEqual(sum(name=='resource.invoke' for name,_ in self.ext.vqro.calls),1)

    def test_live_held_event_and_automatic_rebaseline_use_one_existing_fixed_intent(self):
        receipt = self.launch()['receipt']
        ext = AutoExt()
        ext.resources, ext.providers, ext.entries = self.ext.resources, self.ext.providers, self.ext.entries
        ext.epoch = self.service.engine.core_epoch
        def invoke(name,args):
            return self.command(name.removeprefix('coordination.'),args,'extension:agent-notices','client:boot:notices')
        ext.invoke = invoke
        notifier = AgentNotices(ext)
        notifier.auto.reconcile('initial baseline',force=True,refresh=True)
        self.assertEqual(notifier.auto.detail('r2')['state'],'armed')
        arm = notifier.arms['r2']['arm']
        reservation = self.reserve('r1')
        notifier.on_event('operational',{'domain':'coord','changes':[{'key':'operational/coord/restart-reservations/'+reservation}]})
        self.replace('r1','r3','r13')
        notifier.on_event('resource',copy.deepcopy(self.ext.resources['r1']))
        self.native(1)
        notifier.on_event('resource',copy.deepcopy(self.ext.resources['r2']))
        notifier.pump()
        records = self.service.engine.records()
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]['to']['agent'],'r1')
        self.assertIsNone(records[0]['attempt'])
        self.witness(reservation,'r13')
        self.attest(reservation,'r3')
        notifier.on_event('operational',{'domain':'coord','changes':[{'key':'operational/coord/launch-lineage/new'}]})
        self.assertEqual(notifier.arms['r2']['arm'],arm)
        self.assertEqual(notifier.arms['r2']['to']['agent'],'r3')
        preview = self.service.engine.scope_preview('workspace')
        self.command('scope',self.fresh(action='resume',scope='workspace',expect=preview['expect']),'p:owner')
        self.service.engine.dispatch_one('r3')
        self.assertEqual(sum(name=='resource.invoke' for name,_ in self.ext.vqro.calls),1)
        notifier.on_event('resource',copy.deepcopy(self.ext.resources['r2']))
        notifier.pump()
        self.assertEqual(len(self.service.engine.records()),1)
        self.assertEqual(sum(name=='resource.invoke' for name,_ in self.ext.vqro.calls),1)
        self.assertEqual(self.service.engine.launch_notices.get(receipt)['launcher']['agent']['id'],'r1')


if __name__ == '__main__': unittest.main()
