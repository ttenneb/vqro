"""Actual SDK reader/notes schedules; Core's existing effect marker ends birth."""
import copy
import io
import json
import threading
import unittest
from unittest import mock
import pi
from vqro_ext import Extension,Vqro,VqroError
from test_pi_notice_repair import RepairCore
from test_pi_notice_repair_continuity import protected_policy,sdk_event


class ProducerMarker(unittest.TestCase):
    def test_missing_or_uncorrelated_marker_is_bounded_and_never_writes(self):
        import time
        for case in ('absent','wrong_effect','wrong_method','wrong_outcome'):
            with self.subTest(case=case):
                core = RepairCore(); core.emit_spawn_marker = False; app = pi.Pi(core)
                with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
                marker = {'effect':'e:actual-spawn','method':'resource.spawn','outcome':'observed'}
                if case=='wrong_effect': marker['effect'] = 'unrelated-effect'
                if case=='wrong_method': marker['method'] = 'resource.invoke'
                if case=='wrong_outcome': marker['outcome'] = 'indeterminate'
                if case!='absent': sdk_event(core,'effect',marker)
                service = protected_policy(core)
                with mock.patch('agent_launch_wait.command_deadline',return_value=time.monotonic()+0.03),self.assertRaises(VqroError) as error:
                    app.repair_launch_notices({'host':launched['host']})
                self.assertIs(error.exception.data['sent'],False)
                self.assertFalse(core.guarded_writes)
                self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))
                self.assertFalse(service.engine.launch_notices.requested_pairs)

    def test_condition_wait_wakes_on_the_correlated_effect_without_polling(self):
        core = RepairCore(); core.emit_spawn_marker = False; app = pi.Pi(core)
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
        manager = core._agent_launches; record = manager.records[launched['host']]
        waiting,done = threading.Event(),threading.Event(); answers = []; wait = manager.changed.wait
        def observe_wait(timeout=None): waiting.set(); return wait(timeout)
        def await_marker():
            try: manager.await_notice_marker(record); answers.append('ready')
            except BaseException as error: answers.append(error)
            finally: done.set()
        with mock.patch.object(manager.changed,'wait',side_effect=observe_wait):
            thread = threading.Thread(target=await_marker); thread.start()
            self.assertTrue(waiting.wait(2)); self.assertFalse(done.is_set())
            core.publish_spawn_marker()
            self.assertTrue(done.wait(2)); thread.join(2)
        self.assertEqual(answers,['ready']); self.assertFalse(thread.is_alive())
        self.assertEqual(record['notice_origin']['birth_marker']['seq'],core.seq)

    def test_pre_reply_notes_processed_after_reply_remain_healthy(self):
        for owner in (False,True):
            for drained in (0,1,2,4,5):
                with self.subTest(owner=owner,drained=drained):
                    core = RepairCore(); core.emit_spawn_marker = False; app = pi.Pi(core); call = core.call; holder = {}
                    def spawn(method,args):
                        result = call(method,args)
                        if method=='resource.spawn':
                            manager = core._agent_launches
                            def handle(method,params):
                                with core.cache_lock: event = Extension._notification(core,method,params)
                                if event is not None: Extension._listen(core,manager.event,event)
                            class Socket:
                                def makefile(self,*args,**kwargs): return io.BytesIO()
                                def sendall(self,wire): raise AssertionError('source-only queue fixture')
                            with mock.patch('vqro_ext.connect_endpoint',return_value=Socket()),mock.patch('vqro_ext.threading.Thread.start'):
                                client = Vqro('private-unused',handle)
                            holder['client'] = client
                            final = copy.deepcopy(core.resources.pop('r1')); child = copy.deepcopy(core.resources.pop('r2'))
                            first = copy.deepcopy(final); first.update(principal=None,bridge=False)
                            stamped = copy.deepcopy(final); stamped['bridge'] = False
                            core.seq = 0
                            events = [('resource',row) for row in (first,stamped,final,child)]
                            events.append(('effect',{'effect':result['effect'],'method':'resource.spawn','outcome':'observed'}))
                            for seq,(kind,data) in enumerate(events,1):
                                message = {'method':'event','params':{'epoch':core.epoch,'seq':seq,'type':kind,'data':data}}
                                self.assertTrue(client._line(message,len(json.dumps(message))))
                            for _ in range(drained): self.assertTrue(client._note(*client.notes.get_nowait()))
                            ready = threading.Event(); client.waiting[900] = [ready,None,None]
                            response = {'id':900,'result':result}
                            self.assertTrue(client._line(response,len(json.dumps(response))))
                            self.assertTrue(ready.is_set()); self.assertEqual(client.notes.qsize(),5-drained)
                            client.waiting.pop(900)
                        return result
                    core.call = spawn
                    with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
                    client = holder['client']
                    try:
                        while not client.notes.empty(): self.assertTrue(client._note(*client.notes.get_nowait()))
                        try: core._agent_launches.finish({'host':launched['host']})
                        except VqroError: pass
                        service = protected_policy(core)
                        if owner: core.caller_record = dict.fromkeys(('principal','initiator','actor'),core.owner())
                        result = app.repair_launch_notices({'host':launched['host']})
                        self.assertEqual(result['state'],'repaired')
                        self.assertEqual(service.engine.launch_notices.get(result['receipt'])['launcher']['agent']['id'],'r3')
                    finally: client.file.close()


if __name__=='__main__': unittest.main()
