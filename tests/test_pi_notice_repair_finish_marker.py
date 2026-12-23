"""Deferred finish must not claim a callback before the queued Core marker."""
import copy
import io
import json
import threading
import time
import unittest
from unittest import mock
import pi
from vqro_ext import Extension,Vqro,VqroError
from test_pi_notice_repair import RepairCore
from test_pi_notice_repair_continuity import protected_policy


class FinishMarker(unittest.TestCase):
    def queued(self):
        core = RepairCore(); core.emit_spawn_marker = False; app = pi.Pi(core); call = core.call; holder = {}
        def spawn(method,args):
            result = call(method,args)
            if method=='resource.spawn':
                def handle(method,params):
                    with core.cache_lock: event = Extension._notification(core,method,params)
                    if event is not None: Extension._listen(core,core._agent_launches.event,event)
                class Socket:
                    def makefile(self,*args,**kwargs): return io.BytesIO()
                    def sendall(self,wire): raise AssertionError('queue-only source test')
                with mock.patch('vqro_ext.connect_endpoint',return_value=Socket()),mock.patch('vqro_ext.threading.Thread.start'):
                    client = Vqro('private-unused',handle)
                holder['client'] = client
                final = copy.deepcopy(core.resources.pop('r1')); child = copy.deepcopy(core.resources.pop('r2'))
                first = copy.deepcopy(final); first.update(principal=None,bridge=False)
                stamped = copy.deepcopy(final); stamped['bridge'] = False; core.seq = 0
                rows = [('resource',row) for row in (first,stamped,final,child)]
                rows.append(('effect',{'effect':result['effect'],'method':'resource.spawn','outcome':'observed'}))
                for seq,(kind,data) in enumerate(rows,1):
                    note = {'method':'event','params':{'epoch':core.epoch,'seq':seq,'type':kind,'data':data}}
                    self.assertTrue(client._line(note,len(json.dumps(note))))
                for _ in range(4): self.assertTrue(client._note(*client.notes.get_nowait()))
                ready = threading.Event(); client.waiting[900] = [ready,None,None]
                reply = {'id':900,'result':result}; self.assertTrue(client._line(reply,len(json.dumps(reply))))
                self.assertTrue(ready.is_set()); client.waiting.pop(900)
            return result
        core.call = spawn
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
        self.assertEqual(holder['client'].notes.qsize(),1)
        return core,app,launched,holder['client']

    def finish(self,manager,host):
        try: return manager.finish({'host':host})
        except VqroError as error:
            self.assertEqual(error.kind,'notice_incomplete'); return error

    def test_finish_waits_before_claim_then_repair_and_cached_finish_never_replay(self):
        core,app,launched,client = self.queued(); manager = core._agent_launches; record = manager.records[launched['host']]
        waiting,done = threading.Event(),threading.Event(); calls = []; errors = []; outcomes = []; complete = record['complete']; wait = manager.changed.wait
        def callback(*args,**kwargs):
            calls.append(core.seq); return complete(*args,**kwargs)
        record['complete'] = callback
        def observe_wait(timeout=None): waiting.set(); return wait(timeout)
        def consume():
            try:
                if not waiting.wait(2): raise AssertionError('finish never waited for marker')
                self.assertTrue(client._note(*client.notes.get_nowait()))
            except BaseException as error: errors.append(error)
        def finish():
            try: outcomes.append(self.finish(manager,launched['host']))
            except BaseException as error: errors.append(error)
            finally: done.set()
        consumer,worker = threading.Thread(target=consume),threading.Thread(target=finish)
        try:
            with mock.patch.object(manager.changed,'wait',side_effect=observe_wait):
                consumer.start(); worker.start(); worker.join(3); consumer.join(3)
            self.assertFalse(worker.is_alive()); self.assertFalse(consumer.is_alive()); self.assertFalse(errors,errors)
            self.assertTrue(waiting.is_set()); self.assertTrue(done.is_set()); self.assertEqual(calls,[5])
            protected_policy(core)
            self.assertEqual(app.repair_launch_notices({'host':launched['host']})['state'],'repaired')
            self.finish(manager,launched['host']); self.assertEqual(calls,[5])
        finally: client.file.close()

    def test_marker_timeout_is_not_a_partial_callback_and_remains_finishable(self):
        core,app,launched,client = self.queued(); manager = core._agent_launches; record = manager.records[launched['host']]
        calls = []; complete = record['complete']
        def callback(*args,**kwargs): calls.append(True); return complete(*args,**kwargs)
        record['complete'] = callback
        try:
            with mock.patch('agent_launch_wait.SETUP_RESERVE',0),mock.patch('agent_launch_wait.REPLY_MARGIN',0),mock.patch('agent_launch_wait.command_deadline',return_value=time.monotonic()+0.03):
                result = self.finish(manager,launched['host'])
            self.assertIsInstance(result,dict)
            self.assertEqual(result['state'],'starting'); self.assertEqual(record['stage'],'waiting')
            self.assertIn(launched['host'],manager.records); self.assertNotIn(launched['host'],manager.completed)
            self.assertFalse(calls); self.assertFalse(record['callback_active'])
            self.assertTrue(client._note(*client.notes.get_nowait()))
            self.finish(manager,launched['host']); self.assertEqual(calls,[True])
            protected_policy(core)
            self.assertEqual(app.repair_launch_notices({'host':launched['host']})['state'],'repaired')
        finally: client.file.close()


if __name__=='__main__': unittest.main()
