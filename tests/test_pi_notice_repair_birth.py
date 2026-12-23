"""Core::record_spawn birth publication order, never generic principal mutation."""
import copy
import io
import json
from types import SimpleNamespace
import unittest
from unittest import mock
import pi
from vqro_ext import Vqro,VqroError
from test_pi_notice_repair import RepairCore
from test_pi_notice_repair_continuity import protected_policy,sdk_event
from coordination_launch_notices import RECEIPTS


class CoreBirthStamp(unittest.TestCase):
    def start(self,case='healthy',rid='r1'):
        core = RepairCore(); core.emit_spawn_marker = False; app = pi.Pi(core); call = core.call
        def publications(method,args):
            result = call(method,args)
            if method=='resource.spawn':
                final = copy.deepcopy(core.resources[rid]); initial = copy.deepcopy(final)
                initial['principal'] = None; initial['bridge'] = False
                stamped = copy.deepcopy(final); stamped['bridge'] = False
                if case=='wrong': stamped['principal'] = 'wrong-spawn-principal'
                if case=='identity': stamped['incarnation'] = 'other-terminal'
                if case=='generation': stamped['provider_generation'] = 99
                if case=='host': stamped['host'] = 'other-host'
                if case=='epoch': stamped.setdefault('data',{}).setdefault('agent',{})['epoch'] = 'other-epoch'
                if case=='unavailable': initial['available'] = False
                for row in (initial,stamped,final): sdk_event(core,'resource',row)
                if case=='repeat':
                    sdk_event(core,'resource',initial); sdk_event(core,'resource',final)
                core.publish_spawn_marker(result['effect'])  # actual Core order: stamps, then effect result
            return result
        core.call = publications
        with mock.patch('agent_launch_wait.SETUP_RESERVE',3600): launched = app.new({'account':'normal','notify_parent':True})
        if case=='late':
            final = copy.deepcopy(core.resources[rid]); initial = copy.deepcopy(final); initial['principal'] = None
            sdk_event(core,'resource',initial); sdk_event(core,'resource',final)
        try: core._agent_launches.finish({'host':launched['host']})
        except VqroError: pass
        return core,app,launched

    def test_core_birth_stamp_allows_healthy_owner_and_initiator(self):
        for owner in (False,True):
            with self.subTest(owner=owner):
                core,app,launched = self.start()
                service = protected_policy(core)
                if owner: core.caller_record = dict.fromkeys(('principal','initiator','actor'),core.owner())
                result = app.repair_launch_notices({'host':launched['host']})
                row = service.engine.launch_notices.get(result['receipt'])
                self.assertEqual(result['state'],'repaired')
                self.assertEqual(row['child']['incarnation'],'i-r2')
                self.assertEqual(row['launcher']['agent']['id'],'r3')
                self.assertFalse(service.engine.launch_notices.requested_pairs)

    def test_loss_before_the_actual_submission_guard_never_writes(self):
        core,app,launched = self.start(); service = protected_policy(core); invoke = core.invoke; fired = []
        def loss():
            if fired: return
            fired.append(True)
            original = copy.deepcopy(core.resources['r3'])
            sdk_event(core,'resource.removed',{'id':'r3'}); sdk_event(core,'resource',original)
        core.before_guard = loss
        def old_or_new_dispatch(name,args=None,**kwargs):
            if name=='coordination.notice.repair': loss()  # old unguarded path's same pre-submit seam
            return invoke(name,args,**kwargs)
        core.invoke = old_or_new_dispatch
        with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(fired,[True])
        self.assertFalse(core.guarded_writes)
        self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))

    def test_actual_sdk_writer_rechecks_after_suspension_before_guard(self):
        core,app,launched = self.start(); service = protected_policy(core); writes = []; fired = []
        class Socket:
            def makefile(self,*args,**kwargs): return io.BytesIO()
            def sendall(self,wire): writes.append(wire)
        with mock.patch('vqro_ext.connect_endpoint',return_value=Socket()),mock.patch('vqro_ext.threading.Thread.start'):
            client = Vqro('private-unused',None)
        send = client._send
        def suspended(message,**kwargs):
            fired.append(True); parent = copy.deepcopy(core.resources['r3'])
            sdk_event(core,'resource.removed',{'id':'r3'}); sdk_event(core,'resource',parent)
            return send(message,**kwargs)
        core.guarded_call = client.guarded_call
        try:
            with mock.patch.object(client,'_send',side_effect=suspended),self.assertRaises(VqroError) as error:
                app.repair_launch_notices({'host':launched['host']})
            self.assertIs(error.exception.data['sent'],False)
            self.assertEqual(error.exception.data['outcome'],'rejected')
            self.assertEqual(fired,[True]); self.assertFalse(writes); self.assertFalse(client.waiting)
            self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
        finally: client.file.close()

    def test_actual_sdk_guard_covers_write_but_not_receipt_wait(self):
        core,app,launched = self.start(); service = protected_policy(core); manager = core._agent_launches; writes = []
        class Socket:
            def makefile(self,*args,**kwargs): return io.BytesIO()
            def sendall(self,wire):
                self_test.assertTrue(manager.changed._is_owned())
                self_test.assertTrue(core.cache_lock._is_owned())
                writes.append(json.loads(wire))
        self_test = self
        with mock.patch('vqro_ext.connect_endpoint',return_value=Socket()),mock.patch('vqro_ext.threading.Thread.start'):
            client = Vqro('private-unused',None)
        core.guarded_call = client.guarded_call
        def reply(_timeout):
            self.assertFalse(manager.changed._is_owned()); self.assertFalse(core.cache_lock._is_owned())
            request = writes[-1]; args = request['params']
            self.assertIn(args['name'],('coordination.notice.repair','agent-notices.setup'))
            result = core.invoke(args['name'],args['args'])
            next(iter(client.waiting.values()))[1] = {'result':result}
            return True
        event = SimpleNamespace(is_set=lambda:False,wait=reply)
        try:
            with mock.patch('vqro_ext.threading.Event',return_value=event):
                result = app.repair_launch_notices({'host':launched['host']})
            self.assertEqual(result['state'],'repaired'); self.assertEqual(len(writes),2)
            self.assertEqual(service.engine.launch_notices.get(result['receipt'])['launcher']['agent']['id'],'r3')
        finally: client.file.close()

    def test_after_write_loss_reports_known_relation_without_baseline(self):
        core,app,launched = self.start(); service = protected_policy(core); invoke = core.invoke
        def receipt_after_loss(name,args=None,**kwargs):
            if name=='coordination.notice.repair':
                parent = copy.deepcopy(core.resources['r3'])
                sdk_event(core,'resource.removed',{'id':'r3'}); sdk_event(core,'resource',parent)
            return invoke(name,args,**kwargs)
        core.invoke = receipt_after_loss
        with self.assertRaises(VqroError) as error: app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(error.exception.data['outcome'],'observed')
        self.assertIn('observed receipt',str(error.exception))
        self.assertNotIn('rejected before',str(error.exception))
        self.assertEqual(len(core.guarded_writes),1)
        receipt = error.exception.data['result']['receipt']
        self.assertEqual(service.engine.launch_notices.get(receipt)['launcher']['agent']['id'],'r3')
        self.assertFalse(error.exception.data['result']['repair']['baseline_attempted'])

    def test_unknown_post_write_effect_never_becomes_rejected_before_effects(self):
        core,app,launched = self.start(); service = protected_policy(core); invoke = core.invoke
        def lost_ack(name,args=None,**kwargs):
            if name=='coordination.notice.repair':
                parent = copy.deepcopy(core.resources['r3'])
                sdk_event(core,'resource.removed',{'id':'r3'}); sdk_event(core,'resource',parent)
                invoke(name,args,**kwargs)  # receiver MAY commit; producer never observes its reply
                raise VqroError('owned unknown remote effect','timeout',data={'sent':True,'outcome':'indeterminate'})
            return invoke(name,args,**kwargs)
        core.invoke = lost_ack
        with self.assertRaises(VqroError) as error: app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(error.exception.data['outcome'],'unknown'); self.assertIs(error.exception.data['sent'],True)
        self.assertIsNone(error.exception.data['result']['receipt'])
        self.assertEqual(len(core.guarded_writes),1)
        self.assertTrue(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
        self.assertFalse(error.exception.data['result']['repair']['baseline_attempted'])

    def test_loss_at_baseline_submission_preserves_relation_and_writes_no_baseline(self):
        core,app,launched = self.start(); service = protected_policy(core); cuts = []
        def before_guard():
            cuts.append(True)
            if len(cuts)==2:
                parent = copy.deepcopy(core.resources['r3'])
                sdk_event(core,'resource.removed',{'id':'r3'}); sdk_event(core,'resource',parent)
        core.before_guard = before_guard
        with self.assertRaises(VqroError) as error: app.repair_launch_notices({'host':launched['host']})
        self.assertEqual(len(cuts),2); self.assertEqual(len(core.guarded_writes),1)
        self.assertEqual(error.exception.data['outcome'],'observed'); self.assertIs(error.exception.data['sent'],False)
        self.assertEqual(error.exception.data['request'],'baseline')
        self.assertIsNotNone(error.exception.data['result']['receipt'])
        self.assertTrue(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))

    def test_documented_authority_is_submission_not_continuous_commit(self):
        from pathlib import Path
        repo = Path(__file__).resolve().parents[1]
        for relative in ('docs/spec/core-protocol.md','extensions/agent-notices.md'):
            text = (repo/relative).read_text()
            self.assertIn("valid at submission + the coordinator's current-cut validation",text)
            self.assertIn('same-pin revival',text)
            self.assertIn('rejected-before-effects',text)
            self.assertTrue('not continuous through commit' in text or 'not continuity through commit' in text)

    def test_stamp_is_not_a_late_reverse_or_other_identity_exception(self):
        for case,rid in [(case,'r1') for case in ('wrong','identity','generation','host','epoch','unavailable','repeat','late')]+[('healthy','r13'),('healthy','r2')]:
            with self.subTest(case=case,rid=rid):
                core,app,launched = self.start(case,rid); service = protected_policy(core)
                with self.assertRaises(VqroError): app.repair_launch_notices({'host':launched['host']})
                self.assertFalse(any(key.startswith(RECEIPTS) for key in service.engine.store.view()))
                self.assertFalse(any(name=='coordination.notice.repair' for name,_ in core.calls))


if __name__=='__main__': unittest.main()
