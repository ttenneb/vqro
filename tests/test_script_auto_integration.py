"""Relay-137 Auto policy and relay-123 script refusal share the pre-admission boundary."""
import copy
import unittest

import test_agent_send_queue as queue_fixture
from vqro_ext import VqroError


class ScriptAutoIntegration(unittest.TestCase):
    setUp = queue_fixture.SendQueueTests.setUp
    feed = queue_fixture.SendQueueTests.feed
    args = queue_fixture.SendQueueTests.args
    queue = queue_fixture.SendQueueTests.queue

    def settle(self):
        self.resource['data']['agent']['caps']['agent.send']['modes']['settle'] = {
            'point':'would_stop','idle':'start','batch':'one'}

    def native(self):
        return [args for method,args in self.core.calls if method=='resource.invoke']

    def test_script_busy_auto_uses_declared_settle_for_send_and_compose(self):
        for command in ('send','compose'):
            with self.subTest(command=command):
                self.setUp()
                self.settle()
                self.resource['data']['agent']['state'] = 'running'
                self.core._command_context.interaction = 'script'
                reply = getattr(self.agents,command)(self.args())
                self.assertNotIn('popup',reply.get('client',{}))
                self.assertEqual(len(self.native()),1)
                self.assertEqual(self.native()[0]['args']['mode'],'settle')
                self.assertEqual(self.agents.send_queue.records[reply['delivery']]['mode'],'settle')

    def test_script_idle_auto_still_selects_start(self):
        self.settle()
        self.core._command_context.interaction = 'script'
        self.agents.send(self.args())
        self.assertEqual([row['args']['mode'] for row in self.native()],['start'])

    def test_script_auto_without_settle_or_known_caps_refuses_before_any_admission(self):
        for command in ('send','compose'):
            for unknown in (False,True):
                with self.subTest(command=command,unknown=unknown):
                    self.setUp()
                    self.resource['data']['agent']['state'] = 'running'
                    if unknown:
                        self.resource['data']['agent']['caps'] = {}
                    self.core._command_context.interaction = 'script'
                    if unknown:
                        stamp,_,_,epoch,_ = self.agents.invocation_inventory(self.resource)
                        args = {'resource':'r2','text':'unknown capabilities','mode':'auto',
                            'caps_rev':None,'inventory_rev':stamp,'inventory_epoch':epoch}
                    else:
                        args = self.args()
                    before = copy.deepcopy((self.agents.send_queue.records,self.core.live,self.core.transactions))
                    with self.assertRaises(VqroError) as caught:
                        getattr(self.agents,command)(args)
                    self.assertEqual(caught.exception.data['outcome'],'rejected')
                    self.assertIn('explicit mode',str(caught.exception))
                    self.assertIn('next',caught.exception.data)
                    self.assertEqual((self.agents.send_queue.records,self.core.live,self.core.transactions),before)
                    self.assertEqual(self.native(),[])

    def test_script_composer_explicit_choice_refuses_before_admitting_a_held_row(self):
        for mode in (None,'boundary'):
            with self.subTest(mode=mode):
                self.setUp()
                self.core._command_context.interaction = 'script'
                args = self.args()
                args.update(mode=mode,_choose=True)
                with self.assertRaises(VqroError) as caught:
                    self.agents.compose(args)
                self.assertEqual(caught.exception.data['outcome'],'rejected')
                self.assertIn('next',caught.exception.data)
                self.assertEqual(self.agents.send_queue.records,{})
                self.assertEqual(self.native(),[])

    def test_script_stale_caps_with_declared_settle_refuses_without_a_picker_or_send(self):
        self.settle()
        self.resource['data']['agent']['state'] = 'running'
        self.core._command_context.interaction = 'script'
        before = copy.deepcopy((self.agents.send_queue.records,self.core.live,self.core.transactions))
        with self.assertRaises(VqroError) as caught:
            self.agents.send(dict(self.args(),caps_rev=-1))
        self.assertEqual(caught.exception.data['outcome'],'rejected')
        self.assertIn('delivery modes changed',str(caught.exception))
        self.assertEqual((self.agents.send_queue.records,self.core.live,self.core.transactions),before)
        self.assertEqual(self.native(),[])

    def test_interactive_hold_can_still_be_chosen_explicitly_by_a_script(self):
        self.resource['data']['agent']['state'] = 'running'
        reply = self.agents.compose(self.args())
        record = self.agents.send_queue.records[reply['delivery']]
        self.assertEqual(record['stage'],'choosing')
        self.assertEqual(self.native(),[])
        self.core._command_context.interaction = 'script'
        result = self.agents.send_choose({'resource':'r2','delivery':record['delivery'],
            'mode':'boundary','caps_rev':record['choice_caps_rev']})
        self.assertNotIn('popup',result.get('client',{}))
        self.assertEqual([row['args']['mode'] for row in self.native()],['boundary'])


if __name__=='__main__':
    unittest.main()
