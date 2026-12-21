"""Relay108: actual SDK nested layout envelope, protected service, sanitized r276 facts.

No native process or socket: the SDK encodes its real command frame to an in-memory
transport; core-stamped caller/connection facts come from the existing fixture.
"""
import copy
import io
import json
import unittest
from unittest.mock import patch

import test_pi_restart_continuity as pipeline
from vqro_ext import Vqro, VqroError
from agent_restore import account_observation


class RestartUIContext(unittest.TestCase):
    command = pipeline.PiContinuityPipelineTests.command
    prepare = pipeline.PiContinuityPipelineTests.prepare
    launch = pipeline.PiContinuityPipelineTests.launch
    execute = pipeline.PiContinuityPipelineTests.execute

    def setUp(self):
        pipeline.PiContinuityPipelineTests.setUp(self)
        # Public/synthetic selectors retain the real shape, not private refs/paths.
        current={'id':'gpt-6.2-sol','label':'GPT-6.2 Sol','effort':'high',
                 'native':{'provider':'openai-codex','api':'openai-codex-responses'}}
        saved={'id':'claude-opus-5-5','label':'Claude Opus 5.5','effort':'medium',
               'native':{'provider':'anthropic','api':'anthropic-messages'}}
        self.native['session']['model']=current
        self.native.update(queue=None,requests=[],state='idle')
        self.native['commands'].append({'name':'get_state'})
        self.record['session']['model']=copy.deepcopy(saved)
        self.record['model']=copy.deepcopy(saved)
        self.record['account_observation']=account_observation(self.source)
        self.wire=[]
        owner=self
        class Socket:
            def makefile(self,*_,**__):return io.BytesIO()
            def sendall(self,wire):
                message=json.loads(wire)
                owner.wire.append(copy.deepcopy(message))
                slot=owner.sdk.waiting[message['id']]
                p=message['params']
                try:
                    caller=owner.ext.caller()
                    result=owner.command(p['name'].removeprefix('coordination.'),p['args'],
                                         caller['principal'],caller['initiator'])
                    slot[1]={'result':result}
                except Exception as error:
                    slot[1]={'error':{'message':str(error),'data':dict(getattr(error,'data',{}) or {},
                                                 kind=getattr(error,'kind','unknown'))}}
                slot[0].set()
        with patch('vqro_ext.connect_endpoint',return_value=Socket()), patch('vqro_ext.threading.Thread.start'):
            self.sdk=Vqro('private-unused-endpoint',None)
        self.addCleanup(self.sdk.file.close)
        self.sdk._command_context.layout='fixture-workspace'
        invoke=self.ext.invoke
        def nested(name,args):
            if name.startswith('coordination.'):
                return self.sdk.call('command.invoke',{'name':name,'args':args})
            return invoke(name,args)
        self.ext.invoke=nested

    def test_r276_shaped_owner_confirmation_accepts_sdk_layout_not_as_semantics(self):
        ticket=self.prepare()['ticket']
        self.assertEqual(self.flow.tickets[ticket]['record']['model']['id'],'gpt-6.2-sol')
        self.assertEqual(self.flow.tickets[ticket]['record']['model']['effort'],'high')
        authorized=self.flow.continuity.authorize({'ticket':ticket})
        self.assertEqual(authorized['state'],'authorized')
        prepare=next(m for m in self.wire if m['params']['name']=='coordination.notice.restart.prepare')
        self.assertEqual(prepare['params']['args']['context'],{'layout':'fixture-workspace'})
        self.assertEqual(set(prepare['params']['args']),{'op','source','attempt','launcher','guard','context'})
        self.assertFalse(any(m=='resource.invoke' for m,_ in self.ext.calls))

    def test_r276_shaped_popup_then_confirm_uses_protected_sdk_path(self):
        from agent_fixture import FakeCore
        from agent_restart import AgentRestarts
        ui=FakeCore('agents')
        ui.epoch=self.ext.epoch
        ui.entries,ui.resources,ui.providers=self.ext.entries,self.ext.resources,self.ext.providers
        original=ui.invoke
        def invoke(name,args):
            if name.startswith('pi.restart'):
                return self.ext.handlers[name](dict(args,context={'layout':'fixture-workspace'}))
            return original(name,args)
        ui.invoke=invoke
        restarted=[]
        driver=AgentRestarts(ui,asynchronous=False,executor=lambda row: restarted.append(row) or {'state':'restarted'})
        reply=driver.prepare({'resource':'r1','view':'pane','context':{'layout':'fixture-workspace'}})
        panel=ui.live['agents-restart-confirm']
        self.assertIn('GPT-6.2 Sol',panel['items'][0]['text'])
        self.assertIn('high',panel['items'][0]['text'])
        button=next(row for row in panel['items'] if row.get('command')=='agents.restart.confirm')
        self.assertEqual(button['text'],'Restart with GPT-6.2 Sol')
        report=driver.confirm(button['args'])
        self.assertNotEqual(report['agents'][0]['state'],'skipped')
        self.assertIn('continuity_intent',self.flow.tickets[next(iter(self.flow.tickets))])
        self.assertFalse(restarted)  # null queue never becomes fabricated empty proof
        self.assertEqual(self.native['lifecycle'],'live')

    def test_bare_rpc_control_already_worked_and_does_not_gain_context(self):
        self.sdk._command_context.layout=None
        ticket=self.prepare()['ticket']
        self.assertEqual(self.flow.continuity.authorize({'ticket':ticket})['state'],'authorized')
        self.assertTrue(all('context' not in m['params']['args'] for m in self.wire))

    def test_ui_context_is_kept_for_all_later_protected_restart_commands(self):
        ticket=self.prepare()['ticket']
        self.flow.continuity.authorize({'ticket':ticket})
        plan=self.flow.tickets[ticket]
        reserved=self.flow.continuity.reserve(plan)
        reservation=reserved['reservation']
        self.assertIsInstance(reservation,str)
        get=self.flow.continuity.get(reservation=reservation)
        self.assertEqual(get['reservation'],reservation)
        self.flow.continuity.operation('cancel',{'reservation':reservation,'no_effect':True})
        names={m['params']['name'] for m in self.wire}
        self.assertTrue({'coordination.notice.restart.prepare','coordination.notice.restart.reserve',
                         'coordination.notice.restart.get','coordination.notice.restart.cancel'}<=names)
        self.assertTrue(all(m['params']['args'].get('context')=={'layout':'fixture-workspace'} for m in self.wire))
        self.assertEqual(self.native['lifecycle'],'live')

    def test_unknown_semantic_key_still_rejects_before_intent_or_native_effect(self):
        ticket=self.prepare()['ticket']
        plan=self.flow.tickets[ticket]
        with self.assertRaises(VqroError) as error:
            self.flow.continuity.operation('prepare',{'source':'r1','attempt':ticket,'launcher':'pi',
                'guard':self.flow.continuity.guard(plan),'extra_semantic':'forbidden'})
        self.assertEqual(error.exception.kind,'invalid')
        self.assertFalse(any(k.startswith('restart-intents/') for k in self.coordination.engine.store.view()))
        self.assertFalse(any(m=='resource.invoke' for m,_ in self.ext.calls))

    def test_malformed_context_is_not_silently_discarded(self):
        ticket=self.prepare()['ticket']
        plan=self.flow.tickets[ticket]
        for bad in (None,[], 'not-an-envelope'):
            with self.subTest(context=bad), self.assertRaises(VqroError) as error:
                self.flow.continuity.operation('prepare',{'source':'r1','attempt':ticket,'launcher':'pi',
                    'guard':self.flow.continuity.guard(plan),'context':bad})
            self.assertEqual(error.exception.kind,'invalid')
        self.assertFalse(any(k.startswith('restart-intents/') for k in self.coordination.engine.store.view()))

    def test_spoofed_context_never_becomes_owner_or_launcher_authority(self):
        ticket=self.prepare()['ticket'];plan=self.flow.tickets[ticket]
        self.ext.caller_record={'principal':'p:foreign','initiator':'p:foreign','actor':'extension:pi'}
        with self.assertRaises(VqroError) as error:
            self.flow.continuity.operation('prepare',{'source':'r1','attempt':ticket,'launcher':'pi',
                'guard':self.flow.continuity.guard(plan),
                'context':{'layout':'fixture-workspace','principal':'owner','actor':'extension:pi','initiator':'owner'}})
        self.assertEqual(error.exception.kind,'no_grant')
        self.assertFalse(any(k.startswith('restart-intents/') for k in self.coordination.engine.store.view()))


class NoticeUIContext(unittest.TestCase):
    """Same public coordination boundary, other protected exact notice schemas."""
    import test_coordination_launch_notices as fixture
    setUp=fixture.LaunchNoticeTests.setUp
    fresh=fixture.LaunchNoticeTests.fresh
    launch=fixture.LaunchNoticeTests.launch
    arm=fixture.LaunchNoticeTests.arm
    settled=fixture.LaunchNoticeTests.settled
    native=fixture.LaunchNoticeTests.native

    def command(self,name,args,principal='p:lead',author='client:boot:pi'):
        if getattr(self,'ui_context',True):args=dict(args,context={'layout':'fixture-workspace'})
        return self.fixture.LaunchNoticeTests.command(self,name,args,principal,author)

    def test_ui_launch_receipt_keeps_exact_semantics(self):
        self.assertIn('receipt',self.launch())

    def test_ui_list_keeps_exact_semantics(self):
        self.assertEqual(self.command('notice.list',{'children':['r2']})['receipts'],[])

    def test_ui_arm_keeps_exact_semantics(self):
        self.ui_context=False;receipt=self.launch()['receipt'];self.ui_context=True
        self.assertIn('arm',self.arm(receipt))

    def test_ui_settlement_keeps_exact_semantics(self):
        self.ui_context=False;receipt=self.launch()['receipt'];arm=self.arm(receipt)['arm'];self.native(1)
        self.ui_context=True
        self.assertIn('delivery',self.settled(receipt,arm,1))

    def test_unknown_notice_semantics_still_reject_with_ui_metadata(self):
        with self.assertRaises(self.fixture.fixture.PolicyError):self.launch(extra_semantic='not allowed')


class AccountsContinuationUIContext(unittest.TestCase):
    def test_context_does_not_block_or_authorize_continuation_claim(self):
        from accounts import Accounts
        from types import SimpleNamespace
        calls=[]
        owner=object.__new__(Accounts)
        owner.dispatch=SimpleNamespace(confirm_continuation=lambda claim: calls.append(claim) or {'state':'owner-check-delegated'})
        result=owner.confirm_continuation({'claim':'fixture-claim','context':{'layout':'fixture-workspace'}})
        self.assertEqual(result,{'state':'owner-check-delegated'})
        self.assertEqual(calls,['fixture-claim'])
        for invalid in ({'claim':'fixture-claim','extra_semantic':True,'context':{}},
                        {'claim':'fixture-claim','context':'not-an-envelope'}):
            with self.assertRaises(VqroError):owner.confirm_continuation(invalid)
        self.assertEqual(calls,['fixture-claim'])


if __name__=='__main__':unittest.main()
